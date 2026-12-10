"""Expense CRUD, Decimal validation, cursor pagination, filtering, and user isolation tests."""

from decimal import Decimal
import uuid

from httpx import AsyncClient
import pytest


@pytest.mark.asyncio
async def test_create_get_delete_expense_and_decimal_validation(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Create, fetch (with ETag), validate Decimal money rules, and delete an expense."""
    user = await create_auth_user(base_currency="PKR")
    cat = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Utilities"},
        )
    ).json()

    # Invalid amounts rejected
    for bad_amount in ("0.00", "-50.00", "10.123"):
        bad_resp = await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": bad_amount,
                "currency": "PKR",
                "description": "Invalid",
                "spent_on": "2026-10-05",
            },
        )
        assert bad_resp.status_code == 422

    # Valid creation returns 201 and ETag
    created_resp = await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat["id"],
            "amount": "1250.50",
            "currency": "pkr",
            "description": "Electricity bill",
            "spent_on": "2026-10-05",
        },
    )
    assert created_resp.status_code == 201, created_resp.text
    assert created_resp.headers["ETag"] == '"1"'
    created = created_resp.json()
    assert Decimal(created["amount"]) == Decimal("1250.50")
    assert created["currency"] == "PKR"

    # Fetch single expense
    get_resp = await client.get(f"/api/v1/expenses/{created['id']}", headers=user["headers"])
    assert get_resp.status_code == 200
    assert get_resp.headers["ETag"] == '"1"'

    # Delete returns 204 and subsequent GET returns 404
    del_resp = await client.delete(f"/api/v1/expenses/{created['id']}", headers=user["headers"])
    assert del_resp.status_code == 204

    after_del = await client.get(f"/api/v1/expenses/{created['id']}", headers=user["headers"])
    assert after_del.status_code == 404


@pytest.mark.asyncio
async def test_cursor_pagination_and_filters(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Mandatory Test #3: Keyset cursor pagination has no duplicates/skips and filters work."""
    user = await create_auth_user(base_currency="USD")
    cat_a = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Dining"})
    ).json()
    cat_b = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Travel"})
    ).json()

    seeds = [
        (cat_a["id"], "15.00", "USD", "Coffee 100% arabica", "2026-10-01"),
        (cat_a["id"], "25.00", "USD", "Lunch_special", "2026-10-02"),
        (cat_a["id"], "35.00", "EUR", "Dinner in Paris", "2026-10-02"),
        (cat_b["id"], "120.00", "USD", "Train ticket", "2026-10-03"),
        (cat_a["id"], "45.00", "USD", "Breakfast", "2026-10-04"),
    ]
    created_ids: list[str] = []
    for cid, amt, cur, desc, spent in seeds:
        resp = await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cid,
                "amount": amt,
                "currency": cur,
                "description": desc,
                "spent_on": spent,
            },
        )
        assert resp.status_code == 201
        created_ids.append(resp.json()["id"])

    # Walk cursor pages with limit=2
    collected_ids: list[str] = []
    collected_dates: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, object] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page_resp = await client.get("/api/v1/expenses", headers=user["headers"], params=params)
        assert page_resp.status_code == 200, page_resp.text
        body = page_resp.json()
        pages += 1
        for item in body["items"]:
            collected_ids.append(item["id"])
            collected_dates.append(item["spent_on"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert pages == 3
    assert len(collected_ids) == 5
    assert set(collected_ids) == set(created_ids)
    assert collected_dates == sorted(collected_dates, reverse=True)

    # Filter by category_id + currency + amount range + escaped % search
    search_resp = await client.get(
        "/api/v1/expenses",
        headers=user["headers"],
        params={"q": "100%"},
    )
    assert search_resp.status_code == 200
    assert len(search_resp.json()["items"]) == 1
    assert search_resp.json()["items"][0]["description"] == "Coffee 100% arabica"

    range_resp = await client.get(
        "/api/v1/expenses",
        headers=user["headers"],
        params={
            "category_id": cat_a["id"],
            "currency": "USD",
            "min_amount": "20.00",
            "max_amount": "50.00",
            "date_from": "2026-10-02",
            "date_to": "2026-10-04",
        },
    )
    assert range_resp.status_code == 200
    assert {item["description"] for item in range_resp.json()["items"]} == {
        "Lunch_special",
        "Breakfast",
    }

    # Tampered cursor returns 400
    bad_cursor = await client.get(
        "/api/v1/expenses",
        headers=user["headers"],
        params={"cursor": "!!!invalid-base64!!!"},
    )
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "INVALID_CURSOR"


@pytest.mark.asyncio
async def test_user_isolation_across_endpoints(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Mandatory Test #4: User B cannot view, modify, delete, or reference User A's resources."""
    user_a = await create_auth_user(email="owner-a@example.com")
    user_b = await create_auth_user(email="other-b@example.com")

    cat_a = (
        await client.post(
            "/api/v1/categories",
            headers=user_a["headers"],
            json={"name": "Private Cat"},
        )
    ).json()

    exp_a = (
        await client.post(
            "/api/v1/expenses",
            headers=user_a["headers"],
            json={
                "category_id": cat_a["id"],
                "amount": "99.00",
                "currency": "USD",
                "description": "Secret expense",
                "spent_on": "2026-10-10",
            },
        )
    ).json()

    # User B cannot see User A's expense in list or single GET
    list_b = await client.get("/api/v1/expenses", headers=user_b["headers"])
    assert list_b.status_code == 200
    assert list_b.json()["items"] == []

    get_b = await client.get(f"/api/v1/expenses/{exp_a['id']}", headers=user_b["headers"])
    assert get_b.status_code == 404

    # User B cannot update or delete User A's expense
    patch_b = await client.patch(
        f"/api/v1/expenses/{exp_a['id']}",
        headers={**user_b["headers"], "If-Match": '"1"'},
        json={"description": "Hacked"},
    )
    assert patch_b.status_code == 404

    del_b = await client.delete(f"/api/v1/expenses/{exp_a['id']}", headers=user_b["headers"])
    assert del_b.status_code == 404

    # User B cannot create an expense inside User A's category
    foreign_cat = await client.post(
        "/api/v1/expenses",
        headers=user_b["headers"],
        json={
            "category_id": cat_a["id"],
            "amount": "10.00",
            "currency": "USD",
            "description": "Cross-user",
            "spent_on": "2026-10-10",
        },
    )
    assert foreign_cat.status_code == 404
    assert foreign_cat.json()["error"]["code"] == "CATEGORY_NOT_FOUND"

    # Non-existent expense returns 404
    missing_resp = await client.get(f"/api/v1/expenses/{uuid.uuid4()}", headers=user_a["headers"])
    assert missing_resp.status_code == 404


@pytest.mark.asyncio
async def test_expense_filter_range_validation_and_update_errors(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Invalid date/amount filter ranges return 422; updating missing/empty expense fails cleanly."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Misc"})
    ).json()

    bad_dates = await client.get(
        "/api/v1/expenses",
        headers=user["headers"],
        params={"date_from": "2026-10-15", "date_to": "2026-10-01"},
    )
    assert bad_dates.status_code == 422

    bad_amounts = await client.get(
        "/api/v1/expenses",
        headers=user["headers"],
        params={"min_amount": "100.00", "max_amount": "10.00"},
    )
    assert bad_amounts.status_code == 422

    missing_patch = await client.patch(
        f"/api/v1/expenses/{uuid.uuid4()}",
        headers={**user["headers"], "If-Match": '"1"'},
        json={"description": "Does not exist"},
    )
    assert missing_patch.status_code == 404

    created = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "10.00",
                "currency": "USD",
                "description": "Item",
                "spent_on": "2026-10-01",
            },
        )
    ).json()

    empty_patch = await client.patch(
        f"/api/v1/expenses/{created['id']}",
        headers={**user["headers"], "If-Match": '"1"'},
        json={},
    )
    assert empty_patch.status_code == 422

