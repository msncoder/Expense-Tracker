"""Expense business logic with strict per-user ownership isolation."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundException
from app.db.models.expense import Expense
from app.db.models.user import User
from app.repositories.category_repository import CategoryRepository
from app.repositories.expense_repository import ExpenseRepository
from app.schemas.common import CursorPage
from app.schemas.expense import (
    ExpenseCreate,
    ExpenseFilterParams,
    ExpenseResponse,
    ExpenseUpdate,
)


class ExpenseService:
    """Service layer for creating, listing, updating, and deleting user expenses."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = ExpenseRepository(session)
        self.category_repo = CategoryRepository(session)

    async def _ensure_category_owned(
        self,
        category_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> None:
        category = await self.category_repo.get_by_id_for_user(category_id, user_id)
        if category is None:
            raise NotFoundException(
                message="Category not found",
                code="CATEGORY_NOT_FOUND",
            )

    async def create_expense(self, user: User, payload: ExpenseCreate) -> Expense:
        """Create an expense after verifying category ownership (404 on mismatch)."""
        await self._ensure_category_owned(payload.category_id, user.id)
        expense = await self.repo.create_expense(
            user_id=user.id,
            category_id=payload.category_id,
            amount=payload.amount,
            currency=payload.currency,
            description=payload.description,
            spent_on=payload.spent_on,
        )
        await self.session.commit()
        return expense

    async def list_expenses(
        self,
        user: User,
        filters: ExpenseFilterParams,
    ) -> CursorPage[ExpenseResponse]:
        """List filtered user expenses with keyset cursor pagination."""
        items, next_cursor = await self.repo.list_with_cursor(
            user_id=user.id,
            filters=filters,
        )
        return CursorPage(
            items=[ExpenseResponse.model_validate(item) for item in items],
            next_cursor=next_cursor,
        )

    async def get_expense(self, user: User, expense_id: uuid.UUID) -> Expense:
        """Return a single expense owned by `user`, or raise 404."""
        expense = await self.repo.get_by_id_for_user(expense_id, user.id)
        if expense is None:
            raise NotFoundException(
                message="Expense not found",
                code="EXPENSE_NOT_FOUND",
            )
        return expense

    async def update_expense(
        self,
        user: User,
        expense_id: uuid.UUID,
        payload: ExpenseUpdate,
    ) -> Expense:
        """Update fields on a user-owned expense in a single SQL statement."""
        update_values = payload.model_dump(exclude_unset=True, exclude_none=True)
        if "category_id" in update_values:
            await self._ensure_category_owned(update_values["category_id"], user.id)

        updated = await self.repo.update_for_user(
            expense_id=expense_id,
            user_id=user.id,
            values=update_values,
        )
        if updated is None:
            raise NotFoundException(
                message="Expense not found",
                code="EXPENSE_NOT_FOUND",
            )
        await self.session.commit()
        return updated

    async def delete_expense(self, user: User, expense_id: uuid.UUID) -> None:
        """Delete a user-owned expense, raising 404 if missing or owned by someone else."""
        deleted = await self.repo.delete_for_user(
            expense_id=expense_id,
            user_id=user.id,
        )
        if deleted is None:
            raise NotFoundException(
                message="Expense not found",
                code="EXPENSE_NOT_FOUND",
            )
        await self.session.commit()
