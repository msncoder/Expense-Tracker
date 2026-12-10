"""Optimistic locking (ETag / If-Match) and concurrent PATCH tests."""

import asyncio
from decimal import Decimal

from httpx import AsyncClient
import pytest


@pytest.mark.asyncio
async def test_optimistic_locking_concurrent_patches_one_wins(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Mandatory Test #7: Two concurrent PATCHes with the same If-Match produce one 200 and one 412."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Tech"})
    ).json()

    created = await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat["id"],
            "amount": "100.00",
            "currency": "USD",
            "description": "Keyboard",
            "spent_on": "2026-10-08",
        },
    )
    assert created.status_code == 201
    expense_id = created.json()["id"]
    etag_v1 = created.headers["ETag"]
    assert etag_v1 == '"1"'

    resp_a, resp_b = await asyncio.gather(
        client.patch(
            f"/api/v1/expenses/{expense_id}",
            headers={**user["headers"], "If-Match": etag_v1},
            json={"amount": "110.00"},
        ),
        client.patch(
            f"/api/v1/expenses/{expense_id}",
            headers={**user["headers"], "If-Match": etag_v1},
            json={"amount": "120.00"},
        ),
    )

    statuses = sorted([resp_a.status_code, resp_b.status_code])
    assert statuses == [200, 412], f"Expected [200, 412], got {statuses}"

    winner = resp_a if resp_a.status_code == 200 else resp_b
    loser = resp_b if resp_a.status_code == 200 else resp_a

    assert winner.headers["ETag"] == '"2"'
    assert winner.json()["version"] == 2
    assert loser.json()["error"]["code"] == "VERSION_CONFLICT"

    # Subsequent update with new ETag succeeds
    follow_up = await client.patch(
        f"/api/v1/expenses/{expense_id}",
        headers={**user["headers"], "If-Match": winner.headers["ETag"]},
        json={"description": "Mechanical keyboard"},
    )
    assert follow_up.status_code == 200
    assert follow_up.headers["ETag"] == '"3"'
    assert Decimal(follow_up.json()["amount"]) in {Decimal("110.00"), Decimal("120.00")}


@pytest.mark.asyncio
async def test_patch_if_match_header_validation(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Missing If-Match returns 428; malformed version returns 412; weak ETag W/\"1\" works."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Books"})
    ).json()

    created = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "20.00",
                "currency": "USD",
                "description": "Design patterns",
                "spent_on": "2026-10-09",
            },
        )
    ).json()

    missing = await client.patch(
        f"/api/v1/expenses/{created['id']}",
        headers=user["headers"],
        json={"description": "No header"},
    )
    assert missing.status_code == 428
    assert missing.json()["error"]["code"] == "IF_MATCH_REQUIRED"

    bad_etag = await client.patch(
        f"/api/v1/expenses/{created['id']}",
        headers={**user["headers"], "If-Match": '"not-a-number"'},
        json={"description": "Bad etag"},
    )
    assert bad_etag.status_code == 412
    assert bad_etag.json()["error"]["code"] == "VERSION_CONFLICT"

    weak_etag = await client.patch(
        f"/api/v1/expenses/{created['id']}",
        headers={**user["headers"], "If-Match": 'W/"1"'},
        json={"description": "Weak etag accepted"},
    )
    assert weak_etag.status_code == 200
    assert weak_etag.json()["version"] == 2
