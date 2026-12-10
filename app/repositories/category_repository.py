"""Async repository for Category persistence and current-month spend aggregation."""

from datetime import date
from decimal import Decimal
from typing import Any
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.category import Category


class CategoryRepository:
    """Data access layer for user-owned categories."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id_for_user(
        self,
        category_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> Category | None:
        stmt = select(Category).where(
            Category.id == category_id,
            Category.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_name_for_user(
        self,
        name: str,
        user_id: uuid.UUID,
    ) -> Category | None:
        stmt = select(Category).where(
            Category.user_id == user_id,
            Category.name == name,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_all_for_user(self, user_id: uuid.UUID) -> list[Category]:
        stmt = select(Category).where(Category.user_id == user_id).order_by(Category.name.asc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create_category(
        self,
        *,
        user_id: uuid.UUID,
        name: str,
        monthly_budget: Decimal | None,
    ) -> Category:
        category = Category(
            user_id=user_id,
            name=name,
            monthly_budget=monthly_budget,
        )
        self.session.add(category)
        await self.session.flush()
        await self.session.refresh(category)
        return category

    async def list_with_month_spend(
        self,
        *,
        user_id: uuid.UUID,
        base_currency: str,
        month_start: date,
        next_month_start: date,
    ) -> list[dict[str, Any]]:
        """Fetch all user categories with current month spend converted to base_currency in 1 query."""
        query = text(
            """
            SELECT
                c.id,
                c.name,
                c.monthly_budget,
                c.created_at,
                COALESCE(
                    ROUND(
                        SUM(
                            CASE
                                WHEN e.id IS NULL THEN 0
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
                ) AS spent_this_month
            FROM categories c
            LEFT JOIN expenses e
                ON e.category_id = c.id
                AND e.user_id = :user_id
                AND e.spent_on >= :month_start
                AND e.spent_on < :next_month_start
            LEFT JOIN LATERAL (
                SELECT er.rate_to_usd
                FROM exchange_rates er
                WHERE er.currency = e.currency
                  AND er.valid_on <= e.spent_on
                ORDER BY er.valid_on DESC
                LIMIT 1
            ) exp_rate ON e.id IS NOT NULL AND e.currency <> :base_currency
            LEFT JOIN LATERAL (
                SELECT br.rate_to_usd
                FROM exchange_rates br
                WHERE br.currency = :base_currency
                  AND br.valid_on <= e.spent_on
                ORDER BY br.valid_on DESC
                LIMIT 1
            ) base_rate ON e.id IS NOT NULL AND e.currency <> :base_currency
            WHERE c.user_id = :user_id
            GROUP BY c.id, c.name, c.monthly_budget, c.created_at
            ORDER BY c.name ASC
            """
        )
        result = await self.session.execute(
            query,
            {
                "user_id": user_id,
                "base_currency": base_currency.upper(),
                "month_start": month_start,
                "next_month_start": next_month_start,
            },
        )
        return [dict(row) for row in result.mappings().all()]
