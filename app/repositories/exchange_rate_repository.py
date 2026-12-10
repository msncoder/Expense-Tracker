"""Async repository for ExchangeRate lookups with prior-date fallback."""

from datetime import date
from decimal import Decimal

from sqlalchemy import desc, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.exchange_rate import ExchangeRate


class ExchangeRateRepository:
    """Data access layer for daily currency exchange rates."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_rate_on_or_before(
        self,
        currency: str,
        on_date: date,
    ) -> ExchangeRate | None:
        """Return rate for `on_date`, or the latest available rate before `on_date`."""
        stmt = (
            select(ExchangeRate)
            .where(
                ExchangeRate.currency == currency.upper(),
                ExchangeRate.valid_on <= on_date,
            )
            .order_by(desc(ExchangeRate.valid_on))
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_latest_rate(self, currency: str) -> ExchangeRate | None:
        """Return the most recent stored exchange rate for `currency`."""
        stmt = (
            select(ExchangeRate)
            .where(ExchangeRate.currency == currency.upper())
            .order_by(desc(ExchangeRate.valid_on))
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def upsert_rate(
        self,
        *,
        currency: str,
        valid_on: date,
        rate_to_usd: Decimal,
    ) -> None:
        """Insert or update a daily exchange rate (used in tests and seeding)."""
        stmt = (
            pg_insert(ExchangeRate)
            .values(
                currency=currency.upper(),
                valid_on=valid_on,
                rate_to_usd=rate_to_usd,
            )
            .on_conflict_do_update(
                index_elements=["currency", "valid_on"],
                set_={"rate_to_usd": rate_to_usd},
            )
        )
        await self.session.execute(stmt)
