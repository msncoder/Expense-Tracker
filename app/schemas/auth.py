"""Pydantic v2 request and response schemas for authentication."""

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.utils.validators import (
    normalize_currency,
    normalize_email,
    validate_password_strength,
)


class RegisterRequest(BaseModel):
    """Payload to register a new user account."""

    email: EmailStr = Field(..., examples=["user@example.com"])
    password: str = Field(..., min_length=8, max_length=128, examples=["StrongPass123!"])
    base_currency: str = Field(default="USD", min_length=3, max_length=3, examples=["PKR"])

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, value: str) -> str:
        return normalize_email(value) if isinstance(value, str) else value

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        return validate_password_strength(value)

    @field_validator("base_currency", mode="before")
    @classmethod
    def _clean_currency(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("base_currency must be a 3-letter currency string")
        return normalize_currency(value)


class LoginRequest(BaseModel):
    """Payload to authenticate with email and password."""

    email: EmailStr = Field(..., examples=["user@example.com"])
    password: str = Field(..., min_length=1, max_length=128, examples=["StrongPass123!"])

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, value: str) -> str:
        return normalize_email(value) if isinstance(value, str) else value


class RefreshRequest(BaseModel):
    """Payload to exchange a refresh token for a fresh token pair."""

    refresh_token: str = Field(..., min_length=1)


class LogoutRequest(BaseModel):
    """Payload to revoke the current refresh token."""

    refresh_token: str = Field(..., min_length=1)


class TokenResponse(BaseModel):
    """Access and refresh token pair returned on login and token refresh."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(..., description="Access token lifetime in seconds")
