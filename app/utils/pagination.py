"""Keyset cursor encoding and decoding helpers for expense pagination."""

import base64
from datetime import date
import json
import uuid

from app.core.exceptions import BadRequestException


def encode_expense_cursor(spent_on: date, expense_id: uuid.UUID) -> str:
    """Encode `(spent_on, id)` into an opaque URL-safe Base64 cursor string."""
    payload = json.dumps(
        {"d": spent_on.isoformat(), "i": str(expense_id)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def decode_expense_cursor(cursor: str) -> tuple[date, uuid.UUID]:
    """Decode and validate an expense keyset cursor, raising 400 on invalid input."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or "d" not in data or "i" not in data:
            raise ValueError("Missing cursor keys")
        spent_on = date.fromisoformat(str(data["d"]))
        expense_id = uuid.UUID(str(data["i"]))
        return spent_on, expense_id
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BadRequestException(
            message="Invalid pagination cursor",
            code="INVALID_CURSOR",
        ) from exc
