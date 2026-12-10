"""Pydantic v2 schemas for expense creation, updates, filtering, and responses."""

from datetime import date, datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.utils.validators import normalize_currency, validate_positive_money


class ExpenseCreate(BaseModel):
    """Payload to create a new expense."""

    category_id: uuid.UUID
    amount: Decimal = Field(..., examples=["1500.50"])
    currency: str = Field(..., min_length=3, max_length=3, examples=["PKR"])
    description: str = Field(default="", max_length=1000, examples=["Weekly groceries"])
    spent_on: date = Field(..., examples=["2026-10-15"])

    @field_validator("amount")
    @classmethod
    def _check_amount(cls, value: Decimal) -> Decimal:
        return validate_positive_money(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _clean_currency(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("currency must be a 3-letter string")
        return normalize_currency(value)

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str) -> str:
        return value.strip()


class ExpenseUpdate(BaseModel):
    """Payload for partial expense update (optimistic lock checked via If-Match)."""

    category_id: uuid.UUID | None = None
    amount: Decimal | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    description: str | None = Field(default=None, max_length=1000)
    spent_on: date | None = None

    @field_validator("amount")
    @classmethod
    def _check_amount(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        return validate_positive_money(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _clean_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("currency must be a 3-letter string")
        return normalize_currency(value)

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> "ExpenseUpdate":
        if not any(
            getattr(self, field) is not None
            for field in ("category_id", "amount", "currency", "description", "spent_on")
        ):
            raise ValueError("At least one field must be provided for update")
        return self


class ExpenseResponse(BaseModel):
    """Serialized expense resource."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category_id: uuid.UUID
    amount: Decimal
    currency: str
    description: str
    spent_on: date
    receipt_key: str | None
    version: int
    created_at: datetime
    updated_at: datetime


class ExpenseFilterParams(BaseModel):
    """Query filters and cursor pagination parameters for GET /expenses."""

    category_id: uuid.UUID | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    max_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    q: str | None = Field(default=None, max_length=200)
    cursor: str | None = None
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("currency", mode="before")
    @classmethod
    def _clean_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("currency must be a 3-letter string")
        return normalize_currency(value)

    @field_validator("q")
    @classmethod
    def _clean_q(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _validate_ranges(self) -> "ExpenseFilterParams":
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must be less than or equal to date_to")
        if (
            self.min_amount is not None
            and self.max_amount is not None
            and self.min_amount > self.max_amount
        ):
            raise ValueError("min_amount must be less than or equal to max_amount")
        return self
