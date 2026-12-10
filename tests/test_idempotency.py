"""Idempotency-Key replay, mismatch validation, concurrency, and expiry tests."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from httpx import AsyncClient
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.expense import Expense
from app.db.models.idempotency import IdempotencyKey


@pytest.mark.asyncio
async def test_idempotency_key_replay_and_body_mismatch(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Mandatory Test #6: Same Idempotency-Key replays cached expense without duplicating DB rows."""
    user = await create_auth_user(base_currency="PKR")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Groceries"})
    ).json()

    payload = {
        "category_id": cat["id"],
        "amount": "450.00",
        "currency": "PKR",
        "description": "Idempotent order",
        "spent_on": "2026-10-12",
    }
    headers = {**user["headers"], "Idempotency-Key": "idem-key-001"}

    first = await client.post("/api/v1/expenses", headers=headers, json=payload)
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]

    # Replay with identical payload returns the exact same expense
    replay = await client.post("/api/v1/expenses", headers=headers, json=payload)
    assert replay.status_code == 201
    assert replay.json()["id"] == first_id
    assert Decimal(replay.json()["amount"]) == Decimal("450.00")

    count = (
        await db_session.execute(select(func.count()).select_from(Expense))
    ).scalar_one()
    assert count == 1

    # Same key with a modified body must fail with 422
    different_payload = {**payload, "amount": "500.00"}
    mismatch = await client.post("/api/v1/expenses", headers=headers, json=different_payload)
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "IDEMPOTENCY_KEY_MISMATCH"


@pytest.mark.asyncio
async def test_concurrent_idempotent_posts_create_single_expense(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Parallel requests with the same Idempotency-Key create exactly one expense row."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "SaaS"})
    ).json()

    payload = {
        "category_id": cat["id"],
        "amount": "29.99",
        "currency": "USD",
        "description": "Cloud subscription",
        "spent_on": "2026-10-14",
    }
    headers = {**user["headers"], "Idempotency-Key": "idem-burst-99"}

    responses = await asyncio.gather(
        *[client.post("/api/v1/expenses", headers=headers, json=payload) for _ in range(5)]
    )
    created_ids = {resp.json()["id"] for resp in responses if resp.status_code == 201}
    assert all(resp.status_code == 201 for resp in responses), [r.text for r in responses]
    assert len(created_ids) == 1

    total = (
        await db_session.execute(select(func.count()).select_from(Expense))
    ).scalar_one()
    assert total == 1


@pytest.mark.asyncio
async def test_expired_idempotency_key_allows_new_expense(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Expired Idempotency-Key records are purged so the key can be cleanly reused after TTL."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Meals"})
    ).json()

    payload = {
        "category_id": cat["id"],
        "amount": "15.00",
        "currency": "USD",
        "description": "Lunch",
        "spent_on": "2026-10-15",
    }
    headers = {**user["headers"], "Idempotency-Key": "idem-expiring-key"}

    first = await client.post("/api/v1/expenses", headers=headers, json=payload)
    assert first.status_code == 201

    # Simulate 24h TTL expiration
    await db_session.execute(
        update(IdempotencyKey)
        .where(IdempotencyKey.idempotency_key == "idem-expiring-key")
        .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    )
    await db_session.commit()

    second = await client.post("/api/v1/expenses", headers=headers, json=payload)
    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]
