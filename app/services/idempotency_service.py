"""Idempotency service ensuring safe, race-free retries for POST /expenses."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from typing import Any
import uuid

from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import ConflictException, UnprocessableEntityException
from app.core.logging import get_logger
from app.db.models.idempotency import IdempotencyKey
from app.utils.currency import quantize_money

logger = get_logger(__name__)

_RELEASE_LOCK_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""


@dataclass(slots=True)
class IdempotencyClaim:
    """Result of claiming or replaying an Idempotency-Key."""

    is_owner: bool
    record_id: uuid.UUID | None = None
    cached_status: int | None = None
    cached_body: dict[str, Any] | None = None


def _canonicalize_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(quantize_money(value))
    if isinstance(value, dict):
        return {str(k): _canonicalize_value(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_canonicalize_value(item) for item in value]
    return value


def compute_request_hash(payload: BaseModel) -> str:
    """Compute a deterministic SHA-256 hash of a validated Pydantic request body."""
    raw_dict = payload.model_dump(mode="json")
    canonical = _canonicalize_value(raw_dict)
    serialized = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class IdempotencyService:
    """Coordinates Redis short locks and PostgreSQL unique constraints for idempotent POSTs."""

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis

    @staticmethod
    def _lock_key(user_id: uuid.UUID, idempotency_key: str) -> str:
        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        return f"idempotency:lock:{user_id}:{key_digest}"

    async def acquire_redis_lock(
        self,
        user_id: uuid.UUID,
        idempotency_key: str,
        *,
        ttl_seconds: int = 15,
        wait_timeout_seconds: float = 5.0,
    ) -> str | None:
        """Acquire a best-effort distributed Redis lock to serialize concurrent bursts."""
        if self.redis is None:
            return None

        lock_key = self._lock_key(user_id, idempotency_key)
        lock_token = str(uuid.uuid4())
        deadline = asyncio.get_running_loop().time() + wait_timeout_seconds

        try:
            while True:
                acquired = await self.redis.set(lock_key, lock_token, nx=True, ex=ttl_seconds)
                if acquired:
                    return lock_token
                if asyncio.get_running_loop().time() >= deadline:
                    return None
                await asyncio.sleep(0.03)
        except RedisError as exc:
            logger.warning("Redis lock unavailable for idempotency fallback to DB: %s", exc)
            return None

    async def release_redis_lock(
        self,
        user_id: uuid.UUID,
        idempotency_key: str,
        lock_token: str | None,
    ) -> None:
        """Release the Redis lock only if still owned by this request."""
        if self.redis is None or lock_token is None:
            return
        try:
            await self.redis.eval(
                _RELEASE_LOCK_LUA,
                1,
                self._lock_key(user_id, idempotency_key),
                lock_token,
            )
        except RedisError as exc:
            logger.warning("Failed to release Redis idempotency lock: %s", exc)

    async def claim_or_replay(
        self,
        *,
        user_id: uuid.UUID,
        idempotency_key: str,
        request_hash: str,
    ) -> IdempotencyClaim:
        """Claim ownership of an Idempotency-Key or replay/validate an existing record."""
        cleaned_key = idempotency_key.strip()
        if not cleaned_key or len(cleaned_key) > 255:
            raise UnprocessableEntityException(
                message="Idempotency-Key must be between 1 and 255 characters",
                code="INVALID_IDEMPOTENCY_KEY",
            )

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=settings.IDEMPOTENCY_TTL_HOURS)

        # Clean up any expired key for this user+key before claiming.
        await self.session.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id,
                IdempotencyKey.idempotency_key == cleaned_key,
                IdempotencyKey.expires_at <= now,
            )
        )

        # Atomic DB claim: ON CONFLICT DO NOTHING blocks parallel tx until winner commits/rolls back.
        claim_stmt = (
            pg_insert(IdempotencyKey)
            .values(
                user_id=user_id,
                idempotency_key=cleaned_key,
                request_hash=request_hash,
                status="IN_PROGRESS",
                expires_at=expires_at,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "idempotency_key"])
            .returning(IdempotencyKey.id)
        )
        claim_result = await self.session.execute(claim_stmt)
        claimed_id = claim_result.scalar_one_or_none()
        if claimed_id is not None:
            return IdempotencyClaim(is_owner=True, record_id=claimed_id)

        # Existing active record found; fetch and validate payload hash.
        existing = await self._fetch_existing(user_id, cleaned_key)
        if existing is None:
            # Extremely rare race where previous owner rolled back right after conflict check.
            retry_res = await self.session.execute(claim_stmt)
            retry_id = retry_res.scalar_one_or_none()
            if retry_id is not None:
                return IdempotencyClaim(is_owner=True, record_id=retry_id)
            raise ConflictException(
                message="Concurrent request with this Idempotency-Key is in progress",
                code="IDEMPOTENCY_CONFLICT",
            )

        if existing.request_hash != request_hash:
            raise UnprocessableEntityException(
                message="Idempotency-Key was already used with a different request body",
                code="IDEMPOTENCY_KEY_MISMATCH",
            )

        if existing.status != "COMPLETED" or existing.response_body is None:
            raise ConflictException(
                message="Request with this Idempotency-Key is still in progress",
                code="IDEMPOTENCY_IN_PROGRESS",
            )

        return IdempotencyClaim(
            is_owner=False,
            record_id=existing.id,
            cached_status=existing.response_status or 201,
            cached_body=existing.response_body,
        )

    async def _fetch_existing(
        self,
        user_id: uuid.UUID,
        idempotency_key: str,
    ) -> IdempotencyKey | None:
        stmt = select(IdempotencyKey).where(
            IdempotencyKey.user_id == user_id,
            IdempotencyKey.idempotency_key == idempotency_key,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def complete(
        self,
        *,
        record_id: uuid.UUID,
        response_status: int,
        response_body: dict[str, Any],
    ) -> None:
        """Persist the final response inside the same transaction as the created expense."""
        stmt = (
            update(IdempotencyKey)
            .where(IdempotencyKey.id == record_id)
            .values(
                status="COMPLETED",
                response_status=response_status,
                response_body=response_body,
            )
        )
        await self.session.execute(stmt)
