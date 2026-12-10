"""Authentication REST API endpoints."""

from fastapi import APIRouter, Response, status

from app.api.deps import DBSession, RedisClient
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.common import ErrorResponse
from app.schemas.user import UserResponse
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=UserResponse,
    summary="Register a new user",
    description="Creates a user account with an Argon2-hashed password and base currency.",
    responses={
        status.HTTP_201_CREATED: {"model": UserResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def register(
    payload: RegisterRequest,
    db: DBSession,
    redis: RedisClient,
) -> UserResponse:
    """Register a new user account."""
    service = AuthService(session=db, redis=redis)
    user = await service.register(payload)
    return UserResponse.model_validate(user)


@router.post(
    "/login",
    status_code=status.HTTP_200_OK,
    response_model=TokenResponse,
    summary="Authenticate user",
    description=(
        "Validates email and password, enforces 5 failed attempts per 15 minutes via Redis, "
        "and returns an access token (15m) and refresh token (7d)."
    ),
    responses={
        status.HTTP_200_OK: {"model": TokenResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    },
)
async def login(
    payload: LoginRequest,
    db: DBSession,
    redis: RedisClient,
) -> TokenResponse:
    """Authenticate user and issue JWT access + refresh token pair."""
    service = AuthService(session=db, redis=redis)
    return await service.login(payload)


@router.post(
    "/refresh",
    status_code=status.HTTP_200_OK,
    response_model=TokenResponse,
    summary="Rotate refresh token",
    description=(
        "Exchanges a valid refresh token for a new token pair and revokes the old token. "
        "Reusing an already-revoked token revokes all tokens for that user."
    ),
    responses={
        status.HTTP_200_OK: {"model": TokenResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def refresh(
    payload: RefreshRequest,
    db: DBSession,
    redis: RedisClient,
) -> TokenResponse:
    """Swap a refresh token for a fresh access + refresh pair."""
    service = AuthService(session=db, redis=redis)
    return await service.refresh(payload)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Logout and revoke refresh token",
    description="Revokes the provided refresh token so it cannot be reused.",
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "Refresh token revoked"},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def logout(
    payload: LogoutRequest,
    db: DBSession,
    redis: RedisClient,
) -> Response:
    """Revoke the current refresh token."""
    service = AuthService(session=db, redis=redis)
    await service.logout(payload)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
