"""Seed 90 days of daily exchange rates for PKR, AED, USD, EUR, and GBP.

Revision ID: 0002_seed_exchange_rates
Revises: 0001_initial_schema
Create Date: 2026-12-10 00:05:00.000000
"""

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_seed_exchange_rates"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEED_DAYS = 90

BASE_RATES_TO_USD: dict[str, tuple[Decimal, Decimal]] = {
    "USD": (Decimal("1.00000000"), Decimal("0.00000000")),
    "AED": (Decimal("0.27229408"), Decimal("0.00000000")),
    "EUR": (Decimal("1.08500000"), Decimal("0.00150000")),
    "GBP": (Decimal("1.27000000"), Decimal("0.00180000")),
    "PKR": (Decimal("0.00359000"), Decimal("0.00000500")),
}


def _build_seed_rows() -> list[dict[str, object]]:
    today = datetime.now(timezone.utc).date()
    rows: list[dict[str, object]] = []

    for day_offset in range(SEED_DAYS):
        valid_on = today - timedelta(days=day_offset)
        wave = Decimal((day_offset % 7) - 3)
        for currency, (base_rate, step) in BASE_RATES_TO_USD.items():
            rate = (base_rate + (wave * step)).quantize(Decimal("0.00000001"))
            rows.append(
                {
                    "currency": currency,
                    "valid_on": valid_on,
                    "rate_to_usd": rate,
                }
            )
    return rows


def upgrade() -> None:
    exchange_rates_table = sa.table(
        "exchange_rates",
        sa.column("currency", sa.String(length=3)),
        sa.column("valid_on", sa.Date()),
        sa.column("rate_to_usd", sa.Numeric(precision=18, scale=8)),
    )
    rows = _build_seed_rows()
    stmt = (
        postgresql.insert(exchange_rates_table)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["currency", "valid_on"])
    )
    op.execute(stmt)


def downgrade() -> None:
    today = datetime.now(timezone.utc).date()
    oldest_date = today - timedelta(days=SEED_DAYS - 1)
    op.execute(
        sa.text(
            "DELETE FROM exchange_rates "
            "WHERE currency IN ('USD', 'AED', 'EUR', 'GBP', 'PKR') "
            "AND valid_on >= :oldest_date AND valid_on <= :today"
        ).bindparams(oldest_date=oldest_date, today=today)
    )
