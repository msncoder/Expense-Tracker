"""Pydantic v2 schemas for budget threshold alert notifications."""

from datetime import datetime
from decimal import Decimal
import uuid

from pydantic import BaseModel, ConfigDict


class NotificationResponse(BaseModel):
    """Budget alert notification returned to the authenticated user."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category_id: uuid.UUID
    year_month: str
    threshold_level: int
    spent_amount: Decimal
    budget_amount: Decimal
    message: str
    is_read: bool
    created_at: datetime
