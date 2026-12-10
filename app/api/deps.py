"""Shared FastAPI dependency injection aliases."""

from typing import Annotated
import uuid

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnauthorizedException
from app.core.redis import get_redis
from app.core.security import decode_access_token
from app.db.models.user import User
from app.db.session import get_db
from app.repositories.user_repository import UserRepository
from app.services.receipt_service import ReceiptStorageBackend, S3ReceiptStorage

bearer_scheme = HTTPBearer(auto_error=False)

DBSession = Annotated[AsyncSession, Depends(get_db)]
RedisClient = Annotated[Redis, Depends(get_redis)]


def get_receipt_storage() -> ReceiptStorageBackend:
    """Provide the configured S3/MinIO receipt storage backend."""
    return S3ReceiptStorage()


ReceiptStorageDep = Annotated[ReceiptStorageBackend, Depends(get_receipt_storage)]


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: DBSession,
) -> User:
    """Authenticate caller from Bearer JWT and return the active User record."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedException(
            message="Missing or invalid Authorization header",
            code="UNAUTHORIZED",
        )

    payload = decode_access_token(credentials.credentials)
    user_id = uuid.UUID(str(payload["sub"]))

    user = await UserRepository(db).get_by_id(user_id)
    if user is None:
        raise UnauthorizedException(
            message="User account not found",
            code="UNAUTHORIZED",
        )
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
