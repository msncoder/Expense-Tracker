"""Shared Pydantic v2 schemas for error responses, pagination, and health checks."""

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class ErrorBody(BaseModel):
    """Unified inner error payload matching the API error contract."""

    code: str
    message: str
    details: list[dict[str, Any]] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    """Top-level unified error envelope returned across all API endpoints."""

    error: ErrorBody


class CursorPage(BaseModel, Generic[T]):
    """Keyset cursor pagination response envelope."""

    items: list[T]
    next_cursor: str | None = None


class HealthResponse(BaseModel):
    """Readiness status for API dependencies."""

    status: str
    database: str
    redis: str
