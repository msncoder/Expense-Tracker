"""ExchangeRate ORM model."""

from datetime import date
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, Index, Numeric, String, desc
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ExchangeRate(Base):
    """Daily currency conversion rate to USD (one row per currency per day).

    rate_to_usd represents the USD value of 1 unit of `currency`
    (e.g., USD=1.00000000, EUR=1.08500000, AED=0.27229408, PKR=0.00359000).
    """

    __tablename__ = "exchange_rates"
    __table_args__ = (
        CheckConstraint("char_length(currency) = 3", name="currency_len_3"),
        CheckConstraint("rate_to_usd > 0", name="rate_to_usd_positive"),
        Index(
            "ix_exchange_rates_currency_valid_on_desc",
            "currency",
            desc("valid_on"),
        ),
    )

    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    valid_on: Mapped[date] = mapped_column(Date, primary_key=True)
    rate_to_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
