"""Monthly multi-currency report, prior-date rate fallback, and currency precision tests."""

from datetime import date
from decimal import Decimal

from httpx import AsyncClient
import pytest
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnprocessableEntityException
from app.db.models.exchange_rate import ExchangeRate
from app.services.currency_service import CurrencyService
from app.utils.currency import convert_amount


@pytest.mark.asyncio
async def test_monthly_report_multi_currency_and_mom_change(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Mandatory Test #5: Single-SQL report converts currencies, falls back to prior rates, and computes MoM."""
    user = await create_auth_user(base_currency="PKR")
    cat_food = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Food", "monthly_budget": "50000.00"},
        )
    ).json()
    cat_travel = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Travel"},
        )
    ).json()

    # Deterministic rates for May/June 2025 (date gap on June 15 tests prior-date fallback to June 10)
    custom_rates = [
        {"currency": "USD", "valid_on": date(2025, 5, 1), "rate_to_usd": Decimal("1.00000000")},
        {"currency": "PKR", "valid_on": date(2025, 5, 1), "rate_to_usd": Decimal("0.00400000")},
        {"currency": "EUR", "valid_on": date(2025, 5, 1), "rate_to_usd": Decimal("1.10000000")},
        {"currency": "USD", "valid_on": date(2025, 6, 10), "rate_to_usd": Decimal("1.00000000")},
        {"currency": "PKR", "valid_on": date(2025, 6, 10), "rate_to_usd": Decimal("0.00400000")},
        {"currency": "EUR", "valid_on": date(2025, 6, 10), "rate_to_usd": Decimal("1.08000000")},
    ]
    await db_session.execute(
        pg_insert(ExchangeRate)
        .values(custom_rates)
        .on_conflict_do_nothing(index_elements=["currency", "valid_on"])
    )
    await db_session.commit()

    try:
        # May 2025: 100.00 USD in Food => 100 * 1.0 / 0.004 = 25000.00 PKR
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat_food["id"],
                "amount": "100.00",
                "currency": "USD",
                "description": "May groceries",
                "spent_on": "2025-05-12",
            },
        )
        # June 2025 (on 2025-06-15, falls back to 2025-06-10):
        # 100.00 EUR => 100 * 1.08 / 0.004 = 27000.00 PKR + 3000.00 PKR = 30000.00 PKR
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat_food["id"],
                "amount": "100.00",
                "currency": "EUR",
                "description": "June imported food",
                "spent_on": "2025-06-15",
            },
        )
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat_food["id"],
                "amount": "3000.00",
                "currency": "PKR",
                "description": "June local food",
                "spent_on": "2025-06-16",
            },
        )

        resp = await client.get(
            "/api/v1/reports/monthly",
            headers=user["headers"],
            params={"year": 2025, "month": 6},
        )
        assert resp.status_code == 200, resp.text
        report = resp.json()

        assert report["year"] == 2025
        assert report["month"] == 6
        assert report["base_currency"] == "PKR"
        assert Decimal(report["total_spent"]) == Decimal("30000.00")

        by_name = {item["category_name"]: item for item in report["categories"]}
        food = by_name["Food"]
        assert Decimal(food["total_spent"]) == Decimal("30000.00")
        assert Decimal(food["budget"]) == Decimal("50000.00")
        assert Decimal(food["percent_used"]) == Decimal("60.00")
        assert Decimal(food["previous_month_total"]) == Decimal("25000.00")
        assert Decimal(food["change_from_last_month"]) == Decimal("5000.00")

        travel = by_name["Travel"]
        assert travel["category_id"] == cat_travel["id"]
        assert Decimal(travel["total_spent"]) == Decimal("0.00")
        assert travel["budget"] is None
        assert travel["percent_used"] is None
        assert Decimal(travel["previous_month_total"]) == Decimal("0.00")
        assert Decimal(travel["change_from_last_month"]) == Decimal("0.00")
    finally:
        await db_session.execute(
            delete(ExchangeRate).where(ExchangeRate.valid_on <= date(2025, 12, 31))
        )
        await db_session.commit()


@pytest.mark.asyncio
async def test_monthly_report_missing_rate_returns_422(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Expenses without any exchange rate on or before spent_on return 422 MISSING_EXCHANGE_RATE."""
    user = await create_auth_user(base_currency="PKR")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Legacy"})
    ).json()

    await client.post(
        "/api/v1/expenses",
        headers=user["headers"],
        json={
            "category_id": cat["id"],
            "amount": "50.00",
            "currency": "EUR",
            "description": "Before seeded rates",
            "spent_on": "1995-01-15",
        },
    )

    resp = await client.get(
        "/api/v1/reports/monthly",
        headers=user["headers"],
        params={"year": 1995, "month": 1},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "MISSING_EXCHANGE_RATE"


@pytest.mark.asyncio
async def test_currency_service_decimal_conversion_and_missing_error(
    db_session: AsyncSession,
) -> None:
    """CurrencyService converts exact Decimal amounts using seeded rates and fails cleanly on missing rate."""
    converted_exact = convert_amount(
        Decimal("100.00"),
        from_rate_to_usd=Decimal("1.08500000"),
        to_rate_to_usd=Decimal("0.00359000"),
    )
    assert converted_exact == Decimal("30222.84")

    svc = CurrencyService(db_session)
    same_curr = await svc.convert(
        Decimal("42.50"),
        from_currency="USD",
        to_currency="USD",
        spent_on=date(1990, 1, 1),
    )
    assert same_curr == Decimal("42.50")

    with pytest.raises(UnprocessableEntityException):
        await svc.convert(
            Decimal("10.00"),
            from_currency="XYZ",
            to_currency="USD",
            spent_on=date(1990, 1, 1),
        )


@pytest.mark.asyncio
async def test_health_endpoint_ok_and_degraded(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/v1/health returns 200 when dependencies pass and 503 when degraded."""
    monkeypatch.setattr("app.api.v1.router.check_db_health", lambda: _async_bool(True))
    monkeypatch.setattr("app.api.v1.router.check_redis_health", lambda: _async_bool(True))
    ok_resp = await client.get("/api/v1/health")
    assert ok_resp.status_code == 200
    assert ok_resp.json()["status"] == "ok"

    monkeypatch.setattr("app.api.v1.router.check_redis_health", lambda: _async_bool(False))
    deg_resp = await client.get("/api/v1/health")
    assert deg_resp.status_code == 503
    assert deg_resp.json()["status"] == "degraded"
    assert deg_resp.json()["redis"] == "unavailable"


async def _async_bool(val: bool) -> bool:
    return val
