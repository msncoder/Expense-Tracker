"""Pydantic v2 schemas for categories and monthly spend summaries."""

from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.utils.validators import validate_positive_money


class CategoryCreate(BaseModel):
    """Payload to create a user-owned expense category."""

    name: str = Field(..., min_length=1, max_length=100, examples=["Groceries"])
    monthly_budget: Decimal | None = Field(
        default=None,
        description="Optional monthly budget in the user's base currency",
        examples=["25000.00"],
    )

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Category name cannot be blank")
        return cleaned

    @field_validator("monthly_budget")
    @classmethod
    def _check_budget(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        return validate_positive_money(value)


class CategoryResponse(BaseModel):
    """Category representation returned after creation."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    monthly_budget: Decimal | None
    created_at: datetime


class CategorySummaryResponse(BaseModel):
    """Category with current month's spend (in base currency) vs budget."""

    id: uuid.UUID
    name: str
    monthly_budget: Decimal | None
    spent_this_month: Decimal
    remaining_budget: Decimal | None
    percent_used: Decimal | None
    created_at: datetime
