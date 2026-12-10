"""Monthly multi-currency report service backed by a single SQL query."""

from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import UnprocessableEntityException
from app.db.models.user import User
from app.schemas.report import MonthlyCategoryReportItem, MonthlyReportResponse
from app.utils.currency import quantize_money


def _month_window_bounds(year: int, month: int) -> tuple[date, date, date]:
    """Return `(prev_month_start, target_month_start, target_month_end)`."""
    target_start = date(year, month, 1)
    if month == 1:
        prev_start = date(year - 1, 12, 1)
    else:
        prev_start = date(year, month - 1, 1)

    if month == 12:
        target_end = date(year + 1, 1, 1)
    else:
        target_end = date(year, month + 1, 1)

    return prev_start, target_start, target_end


class ReportService:
    """Generates monthly spending reports using one PostgreSQL query."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_monthly_report(
        self,
        *,
        user: User,
        year: int,
        month: int,
    ) -> MonthlyReportResponse:
        """Compute category totals, budgets, % used, and MoM change in one SQL query."""
        prev_start, target_start, target_end = _month_window_bounds(year, month)
        base_currency = user.base_currency.upper()

        sql = text(
            """
            WITH months(month_start) AS (
                VALUES (CAST(:prev_start AS DATE)), (CAST(:target_start AS DATE))
            ),
            converted_expenses AS (
                SELECT
                    e.category_id,
                    CAST(date_trunc('month', e.spent_on) AS DATE) AS month_start,
                    CASE
                        WHEN e.currency = :base_currency THEN e.amount
                        WHEN (
                            (e.currency <> 'USD' AND exp_rate.rate_to_usd IS NULL)
                            OR (:base_currency <> 'USD' AND base_rate.rate_to_usd IS NULL)
                        ) THEN NULL
                        ELSE e.amount
                            * COALESCE(
                                exp_rate.rate_to_usd,
                                CASE WHEN e.currency = 'USD' THEN 1.0 ELSE NULL END
                            )
                            / COALESCE(
                                base_rate.rate_to_usd,
                                CASE WHEN :base_currency = 'USD' THEN 1.0 ELSE NULL END
                            )
                    END AS converted_amount,
                    (
                        e.currency <> :base_currency
                        AND (
                            (e.currency <> 'USD' AND exp_rate.rate_to_usd IS NULL)
                            OR (:base_currency <> 'USD' AND base_rate.rate_to_usd IS NULL)
                        )
                    ) AS missing_rate
                FROM expenses e
                LEFT JOIN LATERAL (
                    SELECT er.rate_to_usd
                    FROM exchange_rates er
                    WHERE er.currency = e.currency
                      AND er.valid_on <= e.spent_on
                    ORDER BY er.valid_on DESC
                    LIMIT 1
                ) exp_rate ON e.currency <> :base_currency
                LEFT JOIN LATERAL (
                    SELECT br.rate_to_usd
                    FROM exchange_rates br
                    WHERE br.currency = :base_currency
                      AND br.valid_on <= e.spent_on
                    ORDER BY br.valid_on DESC
                    LIMIT 1
                ) base_rate ON e.currency <> :base_currency
                WHERE e.user_id = :user_id
                  AND e.spent_on >= :prev_start
                  AND e.spent_on < :target_end
            ),
            monthly_totals AS (
                SELECT
                    c.id AS category_id,
                    c.name AS category_name,
                    c.monthly_budget,
                    m.month_start,
                    COALESCE(ROUND(SUM(ce.converted_amount), 2), 0.00) AS total_spent,
                    COALESCE(BOOL_OR(ce.missing_rate), FALSE) AS has_missing_rate
                FROM categories c
                CROSS JOIN months m
                LEFT JOIN converted_expenses ce
                    ON ce.category_id = c.id
                   AND ce.month_start = m.month_start
                WHERE c.user_id = :user_id
                GROUP BY c.id, c.name, c.monthly_budget, m.month_start
            ),
            with_lag AS (
                SELECT
                    category_id,
                    category_name,
                    monthly_budget,
                    month_start,
                    total_spent,
                    has_missing_rate,
                    LAG(total_spent, 1, 0.00) OVER (
                        PARTITION BY category_id
                        ORDER BY month_start ASC
                    ) AS previous_month_total,
                    BOOL_OR(has_missing_rate) OVER (
                        PARTITION BY category_id
                    ) AS any_missing_rate
                FROM monthly_totals
            )
            SELECT
                category_id,
                category_name,
                total_spent,
                monthly_budget AS budget,
                CASE
                    WHEN monthly_budget IS NULL OR monthly_budget = 0 THEN NULL
                    ELSE ROUND((total_spent / monthly_budget) * 100.0, 2)
                END AS percent_used,
                previous_month_total,
                ROUND(total_spent - previous_month_total, 2) AS change_from_last_month,
                any_missing_rate
            FROM with_lag
            WHERE month_start = :target_start
            ORDER BY category_name ASC
            """
        )

        result = await self.session.execute(
            sql,
            {
                "user_id": user.id,
                "base_currency": base_currency,
                "prev_start": prev_start,
                "target_start": target_start,
                "target_end": target_end,
            },
        )
        rows = result.mappings().all()

        if any(row["any_missing_rate"] for row in rows):
            raise UnprocessableEntityException(
                message="Missing historical exchange rate for one or more expenses in this period",
                code="MISSING_EXCHANGE_RATE",
            )

        items = [
            MonthlyCategoryReportItem(
                category_id=row["category_id"],
                category_name=row["category_name"],
                total_spent=quantize_money(Decimal(row["total_spent"])),
                budget=(
                    quantize_money(Decimal(row["budget"]))
                    if row["budget"] is not None
                    else None
                ),
                percent_used=(
                    quantize_money(Decimal(row["percent_used"]))
                    if row["percent_used"] is not None
                    else None
                ),
                previous_month_total=quantize_money(Decimal(row["previous_month_total"])),
                change_from_last_month=quantize_money(
                    Decimal(row["change_from_last_month"])
                ),
            )
            for row in rows
        ]

        grand_total = quantize_money(
            sum((item.total_spent for item in items), Decimal("0.00"))
        )
        return MonthlyReportResponse(
            year=year,
            month=month,
            base_currency=base_currency,
            total_spent=grand_total,
            categories=items,
        )
