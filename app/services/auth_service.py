"""Authentication business logic: registration, login rate limiting, and token rotation."""

from datetime import datetime, timezone
import uuid

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    ConflictException,
    RateLimitExceededException,
    UnauthorizedException,
)
from app.core.logging import get_logger
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_token,
    refresh_token_expiry,
    verify_password,
)
from app.db.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from app.utils.validators import normalize_email

logger = get_logger(__name__)

# Atomic Redis script: increment counter and set TTL only on first failure.
_RECORD_FAILURE_LUA = """
local current = redis.call("INCR", KEYS[1])
if current == 1 then
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
end
local ttl = redis.call("TTL", KEYS[1])
return {current, ttl}
"""


class AuthService:
    """Service encapsulating user authentication, rate limiting, and token security."""

    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.user_repo = UserRepository(session)

    @staticmethod
    def _rate_limit_key(email: str) -> str:
        return f"auth:failed_login:{normalize_email(email)}"

    async def _check_login_rate_limit(self, email: str) -> None:
        key = self._rate_limit_key(email)
        try:
            raw_count = await self.redis.get(key)
            if raw_count is not None and int(raw_count) >= settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
                ttl = await self.redis.ttl(key)
                retry_after = ttl if ttl and ttl > 0 else settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS
                raise RateLimitExceededException(retry_after=retry_after)
        except RateLimitExceededException:
            raise
        except RedisError as exc:
            logger.warning("Redis unavailable during login rate-limit check: %s", exc)

    async def _record_failed_login(self, email: str) -> None:
        key = self._rate_limit_key(email)
        window = settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS
        try:
            result = await self.redis.eval(_RECORD_FAILURE_LUA, 1, key, window)
            attempts = int(result[0])
            ttl = int(result[1])
            if attempts > settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS:
                retry_after = ttl if ttl > 0 else window
                raise RateLimitExceededException(retry_after=retry_after)
        except RateLimitExceededException:
            raise
        except RedisError as exc:
            logger.warning("Redis unavailable while recording failed login: %s", exc)

    async def _clear_failed_logins(self, email: str) -> None:
        key = self._rate_limit_key(email)
        try:
            await self.redis.delete(key)
        except RedisError as exc:
            logger.warning("Redis unavailable while clearing failed login counter: %s", exc)

    async def register(self, payload: RegisterRequest) -> User:
        """Create a new user account with an Argon2-hashed password."""
        email = normalize_email(payload.email)
        password_hash = await hash_password(payload.password)

        try:
            user = await self.user_repo.create_user(
                email=email,
                password_hash=password_hash,
                base_currency=payload.base_currency,
            )
            await self.session.commit()
            return user
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictException(
                message="An account with this email already exists",
                code="EMAIL_ALREADY_EXISTS",
            ) from exc

    async def login(self, payload: LoginRequest) -> TokenResponse:
        """Authenticate a user, enforce Redis rate limit, and issue token pair."""
        email = normalize_email(payload.email)
        await self._check_login_rate_limit(email)

        user = await self.user_repo.get_by_email(email)
        password_valid = False
        if user is not None:
            password_valid = await verify_password(payload.password, user.password_hash)

        if user is None or not password_valid:
            await self._record_failed_login(email)
            raise UnauthorizedException(
                message="Invalid email or password",
                code="INVALID_CREDENTIALS",
            )

        await self._clear_failed_logins(email)

        raw_refresh = generate_refresh_token()
        await self.user_repo.create_refresh_token(
            user_id=user.id,
            token_hash=hash_token(raw_refresh),
            family_id=uuid.uuid4(),
            expires_at=refresh_token_expiry(),
        )
        await self.session.commit()

        access_token = create_access_token(user.id, user.email)
        return TokenResponse(
            access_token=access_token,
            refresh_token=raw_refresh,
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        )

    async def refresh(self, payload: RefreshRequest) -> TokenResponse:
        """Rotate refresh token and revoke all user tokens if reuse is detected."""
        now = datetime.now(timezone.utc)
        incoming_hash = hash_token(payload.refresh_token)

        stored_token = await self.user_repo.get_refresh_token_by_hash(
            incoming_hash,
            for_update=True,
        )
        if stored_token is None:
            raise UnauthorizedException(
                message="Invalid refresh token",
                code="INVALID_REFRESH_TOKEN",
            )

        if stored_token.is_revoked:
            # Token theft / replay detected: revoke every active refresh token for this user.
            revoked_count = await self.user_repo.revoke_all_user_refresh_tokens(
                user_id=stored_token.user_id,
                revoked_at=now,
            )
            await self.session.commit()
            logger.warning(
                "Refresh token reuse detected for user_id=%s; revoked %d active tokens",
                stored_token.user_id,
                revoked_count,
            )
            raise UnauthorizedException(
                message="Refresh token reuse detected; all sessions have been revoked",
                code="TOKEN_REUSE_DETECTED",
            )

        if stored_token.expires_at <= now:
            await self.user_repo.revoke_refresh_token(
                token_id=stored_token.id,
                revoked_at=now,
            )
            await self.session.commit()
            raise UnauthorizedException(
                message="Refresh token has expired",
                code="REFRESH_TOKEN_EXPIRED",
            )

        user = await self.user_repo.get_by_id(stored_token.user_id)
        if user is None:
            raise UnauthorizedException(
                message="User account no longer exists",
                code="INVALID_REFRESH_TOKEN",
            )

        new_raw_refresh = generate_refresh_token()
        new_token = await self.user_repo.create_refresh_token(
            user_id=user.id,
            token_hash=hash_token(new_raw_refresh),
            family_id=stored_token.family_id,
            expires_at=refresh_token_expiry(),
        )
        await self.user_repo.revoke_refresh_token(
            token_id=stored_token.id,
            revoked_at=now,
            replaced_by_id=new_token.id,
        )
        await self.session.commit()

        access_token = create_access_token(user.id, user.email)
        return TokenResponse(
            access_token=access_token,
            refresh_token=new_raw_refresh,
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        )

    async def logout(self, payload: LogoutRequest) -> None:
        """Revoke the supplied refresh token."""
        now = datetime.now(timezone.utc)
        incoming_hash = hash_token(payload.refresh_token)
        stored_token = await self.user_repo.get_refresh_token_by_hash(
            incoming_hash,
            for_update=True,
        )
        if stored_token is not None and not stored_token.is_revoked:
            await self.user_repo.revoke_refresh_token(
                token_id=stored_token.id,
                revoked_at=now,
            )
            await self.session.commit()
