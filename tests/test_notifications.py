"""Budget alert threshold (80% / 100%) outbox worker and notification tests."""

from decimal import Decimal
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.outbox import OutboxEvent
from app.workers.outbox_worker import process_outbox_batch


@pytest.mark.asyncio
async def test_budget_alerts_80_and_100_via_outbox_worker(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Mandatory Test #8: Crossing 80% and 100% budgets creates exactly one alert per threshold."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Travel", "monthly_budget": "1000.00"},
        )
    ).json()

    # 50% spend -> no alert
    exp1 = await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat["id"],
            "amount": "500.00",
            "currency": "USD",
            "description": "Flight deposit",
            "spent_on": "2026-10-05",
        },
    )
    assert exp1.status_code == 201
    processed = await process_outbox_batch(db_session)
    assert processed == 1

    notif_0 = await client.get("/api/v1/notifications", headers=user["headers"])
    assert notif_0.status_code == 200
    assert notif_0.json() == []

    # Cross 80% (total = 850.00)
    exp2 = await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat["id"],
            "amount": "350.00",
            "currency": "USD",
            "description": "Hotel",
            "spent_on": "2026-10-06",
        },
    )
    assert exp2.status_code == 201
    assert await process_outbox_batch(db_session) == 1

    # Another expense keeping spend between 80% and 100% (total = 900.00) must NOT duplicate 80% alert
    exp3 = await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat["id"],
            "amount": "50.00",
            "currency": "USD",
            "description": "Airport taxi",
            "spent_on": "2026-10-07",
        },
    )
    assert exp3.status_code == 201
    assert await process_outbox_batch(db_session) == 1

    notif_80 = (await client.get("/api/v1/notifications", headers=user["headers"])).json()
    assert len(notif_80) == 1
    assert notif_80[0]["threshold_level"] == 80
    assert notif_80[0]["year_month"] == "2026-10"
    assert Decimal(notif_80[0]["spent_amount"]) == Decimal("850.00")

    # Cross 100% (total = 1050.00)
    exp4 = await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat["id"],
            "amount": "150.00",
            "currency": "USD",
            "description": "Return shuttle",
            "spent_on": "2026-10-08",
        },
    )
    assert exp4.status_code == 201
    assert await process_outbox_batch(db_session) == 1

    notif_all = (await client.get("/api/v1/notifications", headers=user["headers"])).json()
    levels = {item["threshold_level"] for item in notif_all}
    assert len(notif_all) == 2
    assert levels == {80, 100}


@pytest.mark.asyncio
async def test_expense_patch_enqueues_budget_check(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Updating an expense amount past 80% emits a BUDGET_CHECK outbox event in the same tx."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Office", "monthly_budget": "100.00"},
        )
    ).json()

    created = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "50.00",
                "currency": "USD",
                "description": "Supplies",
                "spent_on": "2026-10-10",
            },
        )
    ).json()
    await process_outbox_batch(db_session)

    patched = await client.patch(
        f"/api/v1/expenses/{created['id']}",
        headers={**user["headers"], "If-Match": '"1"'},
        json={"amount": "85.00"},
    )
    assert patched.status_code == 200
    assert await process_outbox_batch(db_session) == 1

    notifs = (await client.get("/api/v1/notifications", headers=user["headers"])).json()
    assert len(notifs) == 1
    assert notifs[0]["threshold_level"] == 80


@pytest.mark.asyncio
async def test_outbox_worker_marks_malformed_events_failed(
    db_session: AsyncSession,
) -> None:
    """Malformed or unknown outbox rows transition to FAILED without crashing valid batch processing."""
    bad_type = OutboxEvent(
        event_type="UNKNOWN_EVENT",
        payload={"foo": "bar"},
    )
    bad_payload = OutboxEvent(
        event_type="BUDGET_CHECK",
        payload={"user_id": str(uuid.uuid4()), "category_id": "not-a-uuid", "year_month": "2026-99"},
    )
    db_session.add_all([bad_type, bad_payload])
    await db_session.commit()

    processed = await process_outbox_batch(db_session)
    assert processed == 2

    rows = list((await db_session.execute(select(OutboxEvent))).scalars().all())
    assert all(row.status == "FAILED" for row in rows)
    assert all(row.attempts == 1 and row.last_error for row in rows)


@pytest.mark.asyncio
async def test_outbox_coalescing_and_backoff_schedule(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Multiple rapid expenses in the same category-month coalesce cleanly into one notification."""
    from app.workers.outbox_worker import compute_backoff_seconds

    assert compute_backoff_seconds(1) == 2
    assert compute_backoff_seconds(2) == 4
    assert compute_backoff_seconds(10) <= 300

    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Marketing", "monthly_budget": "100.00"},
        )
    ).json()

    for idx in range(3):
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "35.00",
                "currency": "USD",
                "description": f"Ad {idx}",
                "spent_on": "2026-10-12",
            },
        )

    assert await process_outbox_batch(db_session) == 3
    notifs = (await client.get("/api/v1/notifications", headers=user["headers"])).json()
    assert len(notifs) == 2
    assert {n["threshold_level"] for n in notifs} == {80, 100}

