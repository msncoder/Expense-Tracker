"""Pydantic v2 schemas for monthly multi-currency expense reports."""

from decimal import Decimal
import uuid

from pydantic import BaseModel, Field


class MonthlyCategoryReportItem(BaseModel):
    """Category-level monthly spending breakdown in the user's base currency."""

    category_id: uuid.UUID
    category_name: str
    total_spent: Decimal = Field(..., description="Total spend for the requested month")
    budget: Decimal | None = Field(default=None, description="Configured monthly budget")
    percent_used: Decimal | None = Field(
        default=None,
        description="Percentage of monthly budget used (null if no budget set)",
    )
    previous_month_total: Decimal = Field(
        ...,
        description="Total spend in the immediately preceding month",
    )
    change_from_last_month: Decimal = Field(
        ...,
        description="Signed difference compared to last month (current - previous)",
    )


class MonthlyReportResponse(BaseModel):
    """Monthly expense report returned in the user's base currency."""

    year: int
    month: int
    base_currency: str
    total_spent: Decimal
    categories: list[MonthlyCategoryReportItem]
