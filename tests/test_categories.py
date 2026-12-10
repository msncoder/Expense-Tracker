"""Category creation, per-user uniqueness, validation, and monthly spend summary tests."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from httpx import AsyncClient
import pytest


@pytest.mark.asyncio
async def test_create_category_and_duplicate_conflict(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Same user cannot duplicate category names (409), while another user can reuse the name."""
    user_a = await create_auth_user(base_currency="PKR")
    user_b = await create_auth_user(base_currency="USD")

    resp_a = await client.post(
        "/api/v1/categories",
        headers=user_a["headers"],
        json={"name": "Groceries", "monthly_budget": "25000.00"},
    )
    assert resp_a.status_code == 201, resp_a.text
    assert Decimal(resp_a.json()["monthly_budget"]) == Decimal("25000.00")

    dup_a = await client.post(
        "/api/v1/categories",
        headers=user_a["headers"],
        json={"name": "Groceries", "monthly_budget": "10000.00"},
    )
    assert dup_a.status_code == 409
    assert dup_a.json()["error"]["code"] == "CATEGORY_ALREADY_EXISTS"

    # Different user creating the same category name succeeds cleanly
    resp_b = await client.post(
        "/api/v1/categories",
        headers=user_b["headers"],
        json={"name": "Groceries"},
    )
    assert resp_b.status_code == 201


@pytest.mark.asyncio
async def test_list_categories_with_current_month_spend(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """GET /categories returns current month spend converted to base currency vs budget."""
    user = await create_auth_user(base_currency="USD")
    cat_food = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Food", "monthly_budget": "1000.00"},
        )
    ).json()
    cat_misc = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Misc"},
        )
    ).json()

    today = datetime.now(timezone.utc).date()
    first_of_this_month = today.replace(day=1)
    last_month_day = first_of_this_month - timedelta(days=1)

    # Current month expenses in USD and AED (AED has seeded rate ~0.27229408 USD)
    await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat_food["id"],
            "amount": "200.00",
            "currency": "USD",
            "description": "Lunch",
            "spent_on": today.isoformat(),
        },
    )
    await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat_food["id"],
            "amount": "100.00",
            "currency": "AED",
            "description": "Dubai dinner",
            "spent_on": today.isoformat(),
        },
    )
    # Previous month expense must NOT count toward this month's category spend
    await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat_food["id"],
            "amount": "500.00",
            "currency": "USD",
            "description": "Last month",
            "spent_on": last_month_day.isoformat(),
        },
    )

    resp = await client.get("/api/v1/categories", headers=user["headers"])
    assert resp.status_code == 200, resp.text
    items = {item["name"]: item for item in resp.json()}

    assert set(items.keys()) == {"Food", "Misc"}
    # 200.00 USD + 100.00 * 0.27229408 USD = 227.23 USD
    assert Decimal(items["Food"]["spent_this_month"]) == Decimal("227.23")
    assert Decimal(items["Food"]["remaining_budget"]) == Decimal("772.77")
    assert Decimal(items["Food"]["percent_used"]) == Decimal("22.72")

    assert Decimal(items["Misc"]["spent_this_month"]) == Decimal("0.00")
    assert items["Misc"]["monthly_budget"] is None
    assert items["Misc"]["remaining_budget"] is None
    assert items["Misc"]["percent_used"] is None
    assert cat_misc["id"] == items["Misc"]["id"]


@pytest.mark.asyncio
async def test_category_budget_decimal_validation(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Zero, negative, or >2-decimal budgets return unified 422 VALIDATION_ERROR."""
    user = await create_auth_user()
    for bad_budget in ("0", "-10.00", "12.345"):
        resp = await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": f"Bad-{bad_budget}", "monthly_budget": bad_budget},
        )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
