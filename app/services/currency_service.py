"""Currency conversion service backed by ExchangeRateRepository."""

from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnprocessableEntityException
from app.repositories.exchange_rate_repository import ExchangeRateRepository
from app.utils.currency import convert_amount, quantize_money


class CurrencyService:
    """Resolves historical exchange rates and converts monetary amounts cleanly."""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = ExchangeRateRepository(session)

    async def get_rate_to_usd(self, currency: str, on_date: date) -> Decimal:
        """Return USD rate for `currency` on `on_date`, falling back to latest prior rate."""
        code = currency.upper()
        if code == "USD":
            return Decimal("1.00000000")

        rate_row = await self.repo.get_rate_on_or_before(code, on_date)
        if rate_row is None:
            raise UnprocessableEntityException(
                message=f"No exchange rate found for {code} on or before {on_date.isoformat()}",
                code="MISSING_EXCHANGE_RATE",
            )
        return rate_row.rate_to_usd

    async def convert(
        self,
        *,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        on_date: date,
    ) -> Decimal:
        """Convert `amount` from `from_currency` to `to_currency` for `on_date`."""
        src = from_currency.upper()
        dst = to_currency.upper()
        if src == dst:
            return quantize_money(amount)

        src_rate = await self.get_rate_to_usd(src, on_date)
        dst_rate = await self.get_rate_to_usd(dst, on_date)
        return convert_amount(amount, src_rate, dst_rate)
