"""Budget alert outbox emitter and idempotent threshold evaluator service."""

from datetime import date
from decimal import Decimal
import uuid

from sqlalchemy import desc, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.category import Category
from app.db.models.notification import Notification
from app.db.models.outbox import OutboxEvent
from app.db.models.user import User
from app.utils.currency import quantize_money

BUDGET_CHECK_EVENT = "BUDGET_CHECK"
OUTBOX_WAKEUP_CHANNEL = "outbox:wakeup"
THRESHOLDS: tuple[int, ...] = (80, 100)


def _year_month_bounds(year_month: str) -> tuple[date, date]:
    year_str, month_str = year_month.split("-", 1)
    year = int(year_str)
    month = int(month_str)
    month_start = date(year, month, 1)
    if month == 12:
        next_month_start = date(year + 1, 1, 1)
    else:
        next_month_start = date(year, month + 1, 1)
    return month_start, next_month_start


class BudgetService:
    """Handles transactional outbox emission and exactly-once budget notifications."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def enqueue_budget_check(
        self,
        *,
        user_id: uuid.UUID,
        category_id: uuid.UUID,
        spent_on: date,
    ) -> OutboxEvent:
        """Stage a BUDGET_CHECK outbox row in the caller's active transaction."""
        event = OutboxEvent(
            event_type=BUDGET_CHECK_EVENT,
            payload={
                "user_id": str(user_id),
                "category_id": str(category_id),
                "year_month": spent_on.strftime("%Y-%m"),
            },
        )
        self.session.add(event)
        return event

    async def get_category_month_spend(
        self,
        *,
        user_id: uuid.UUID,
        category_id: uuid.UUID,
        base_currency: str,
        year_month: str,
    ) -> Decimal:
        """Compute category spend for `year_month` converted to `base_currency`."""
        month_start, next_month_start = _year_month_bounds(year_month)
        query = text(
            """
            SELECT COALESCE(
                ROUND(
                    SUM(
                        CASE
                            WHEN e.currency = :base_currency THEN e.amount
                            ELSE e.amount
                                * COALESCE(
                                    exp_rate.rate_to_usd,
                                    CASE WHEN e.currency = 'USD' THEN 1.0 ELSE NULL END
                                )
                                / COALESCE(
                                    base_rate.rate_to_usd,
                                    CASE WHEN :base_currency = 'USD' THEN 1.0 ELSE NULL END
                                )
                        END
                    ),
                    2
                ),
                0.00
            ) AS total_spent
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
              AND e.category_id = :category_id
              AND e.spent_on >= :month_start
              AND e.spent_on < :next_month_start
            """
        )
        result = await self.session.execute(
            query,
            {
                "user_id": user_id,
                "category_id": category_id,
                "base_currency": base_currency.upper(),
                "month_start": month_start,
                "next_month_start": next_month_start,
            },
        )
        raw_total = result.scalar_one()
        return quantize_money(Decimal(raw_total))

    async def evaluate_and_notify(
        self,
        *,
        user_id: uuid.UUID,
        category_id: uuid.UUID,
        year_month: str,
    ) -> list[Notification]:
        """Evaluate category monthly spend against 80%/100% and insert alerts idempotently."""
        stmt = (
            select(Category, User.base_currency)
            .join(User, User.id == Category.user_id)
            .where(Category.id == category_id, Category.user_id == user_id)
        )
        row = (await self.session.execute(stmt)).first()
        if row is None:
            return []

        category, base_currency = row
        if category.monthly_budget is None or category.monthly_budget <= Decimal("0"):
            return []

        budget_amount = quantize_money(category.monthly_budget)
        spent_amount = await self.get_category_month_spend(
            user_id=user_id,
            category_id=category_id,
            base_currency=base_currency,
            year_month=year_month,
        )
        percent_used = (spent_amount / budget_amount) * Decimal("100")

        created_notifications: list[Notification] = []
        for level in THRESHOLDS:
            if percent_used < Decimal(level):
                continue

            message = (
                f"Category '{category.name}' reached {level}% of its {year_month} budget "
                f"({spent_amount} / {budget_amount} {base_currency})."
            )
            insert_stmt = (
                pg_insert(Notification)
                .values(
                    user_id=user_id,
                    category_id=category_id,
                    year_month=year_month,
                    threshold_level=level,
                    spent_amount=spent_amount,
                    budget_amount=budget_amount,
                    message=message,
                )
                .on_conflict_do_nothing(
                    index_elements=["user_id", "category_id", "year_month", "threshold_level"]
                )
                .returning(Notification)
            )
            result = await self.session.execute(insert_stmt)
            inserted = result.scalar_one_or_none()
            if inserted is not None:
                created_notifications.append(inserted)

        return created_notifications

    async def list_notifications(
        self,
        *,
        user_id: uuid.UUID,
        limit: int = 50,
    ) -> list[Notification]:
        """List notifications owned by `user_id`, newest first."""
        stmt = (
            select(Notification)
            .where(Notification.user_id == user_id)
            .order_by(desc(Notification.created_at))
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
