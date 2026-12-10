"""Pure Decimal currency conversion and rounding helpers (never uses float)."""

from decimal import ROUND_HALF_UP, Decimal

MONEY_QUANT = Decimal("0.01")


def quantize_money(amount: Decimal) -> Decimal:
    """Round a monetary Decimal to 2 decimal places using standard half-up rounding."""
    return amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def convert_amount(
    amount: Decimal,
    from_rate_to_usd: Decimal,
    to_rate_to_usd: Decimal,
) -> Decimal:
    """Convert `amount` between two currencies using their USD exchange rates."""
    if from_rate_to_usd <= Decimal("0") or to_rate_to_usd <= Decimal("0"):
        raise ValueError("Exchange rates must be strictly positive")

    if from_rate_to_usd == to_rate_to_usd:
        return quantize_money(amount)

    converted = (amount * from_rate_to_usd) / to_rate_to_usd
    return quantize_money(converted)
