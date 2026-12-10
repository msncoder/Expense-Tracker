"""Pydantic v2 schemas for user resources."""

from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, EmailStr


class UserResponse(BaseModel):
    """Public user representation (never exposes password hashes)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    base_currency: str
    created_at: datetime
