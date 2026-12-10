"""Async repository for Expense CRUD, filtering, and keyset cursor pagination."""

from typing import Any
import uuid

from sqlalchemy import delete, desc, func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.expense import Expense
from app.schemas.expense import ExpenseFilterParams
from app.utils.pagination import decode_expense_cursor, encode_expense_cursor


def _escape_like(term: str) -> str:
    """Escape LIKE/ILIKE wildcard characters so user input is treated literally."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ExpenseRepository:
    """Data access layer for user-owned expenses."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_expense(
        self,
        *,
        user_id: uuid.UUID,
        category_id: uuid.UUID,
        amount: Any,
        currency: str,
        description: str,
        spent_on: Any,
    ) -> Expense:
        expense = Expense(
            user_id=user_id,
            category_id=category_id,
            amount=amount,
            currency=currency,
            description=description,
            spent_on=spent_on,
        )
        self.session.add(expense)
        await self.session.flush()
        await self.session.refresh(expense)
        return expense

    async def get_by_id_for_user(
        self,
        expense_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> Expense | None:
        stmt = select(Expense).where(
            Expense.id == expense_id,
            Expense.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def exists_for_user(
        self,
        expense_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> bool:
        stmt = select(Expense.id).where(
            Expense.id == expense_id,
            Expense.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def list_with_cursor(
        self,
        *,
        user_id: uuid.UUID,
        filters: ExpenseFilterParams,
    ) -> tuple[list[Expense], str | None]:
        """Return filtered expenses sorted by `(spent_on DESC, id DESC)` using keyset pagination."""
        stmt = select(Expense).where(Expense.user_id == user_id)

        if filters.category_id is not None:
            stmt = stmt.where(Expense.category_id == filters.category_id)
        if filters.date_from is not None:
            stmt = stmt.where(Expense.spent_on >= filters.date_from)
        if filters.date_to is not None:
            stmt = stmt.where(Expense.spent_on <= filters.date_to)
        if filters.min_amount is not None:
            stmt = stmt.where(Expense.amount >= filters.min_amount)
        if filters.max_amount is not None:
            stmt = stmt.where(Expense.amount <= filters.max_amount)
        if filters.currency is not None:
            stmt = stmt.where(Expense.currency == filters.currency)
        if filters.q is not None:
            escaped = _escape_like(filters.q)
            stmt = stmt.where(Expense.description.ilike(f"%{escaped}%", escape="\\"))

        if filters.cursor is not None:
            cursor_date, cursor_id = decode_expense_cursor(filters.cursor)
            stmt = stmt.where(
                tuple_(Expense.spent_on, Expense.id) < (cursor_date, cursor_id)
            )

        stmt = (
            stmt.order_by(desc(Expense.spent_on), desc(Expense.id))
            .limit(filters.limit + 1)
        )

        result = await self.session.execute(stmt)
        rows = list(result.scalars().all())

        has_more = len(rows) > filters.limit
        items = rows[: filters.limit]
        next_cursor = (
            encode_expense_cursor(items[-1].spent_on, items[-1].id)
            if has_more and items
            else None
        )
        return items, next_cursor

    async def update_for_user(
        self,
        *,
        expense_id: uuid.UUID,
        user_id: uuid.UUID,
        values: dict[str, Any],
        expected_version: int | None = None,
    ) -> Expense | None:
        """Atomically update an expense in a single SQL statement, incrementing version."""
        stmt = update(Expense).where(
            Expense.id == expense_id,
            Expense.user_id == user_id,
        )
        if expected_version is not None:
            stmt = stmt.where(Expense.version == expected_version)

        stmt = (
            stmt.values(
                **values,
                version=Expense.version + 1,
                updated_at=func.now(),
            )
            .returning(Expense)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_for_user(
        self,
        *,
        expense_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> Expense | None:
        """Delete a user-owned expense in one query and return the deleted row."""
        stmt = (
            delete(Expense)
            .where(
                Expense.id == expense_id,
                Expense.user_id == user_id,
            )
            .returning(Expense)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
