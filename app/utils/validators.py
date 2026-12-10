"""Shared input normalization and financial/currency validation helpers."""

from decimal import Decimal
import re

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def normalize_email(email: str) -> str:
    """Normalize an email address to trimmed lowercase."""
    return email.strip().lower()


def normalize_currency(currency: str) -> str:
    """Normalize and validate an ISO-4217 3-letter uppercase currency code."""
    cleaned = currency.strip().upper()
    if not _CURRENCY_RE.match(cleaned):
        raise ValueError("Currency must be a 3-letter uppercase ISO code (e.g. PKR, AED, USD)")
    return cleaned


def validate_password_strength(password: str) -> str:
    """Validate password length bounds suitable for Argon2 hashing."""
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long")
    if len(password) > 128:
        raise ValueError("Password must not exceed 128 characters")
    return password


def validate_positive_money(value: Decimal, max_decimal_places: int = 2) -> Decimal:
    """Validate that a monetary Decimal is finite, strictly positive, and <= 2 decimal places."""
    if not value.is_finite():
        raise ValueError("Amount must be a finite decimal number")
    if value <= Decimal("0"):
        raise ValueError("Amount must be greater than 0")

    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -max_decimal_places:
        raise ValueError(f"Amount must have at most {max_decimal_places} decimal places")
    return value
