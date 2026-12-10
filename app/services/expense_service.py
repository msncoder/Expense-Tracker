"""Expense business logic with strict per-user ownership isolation."""

import uuid

from fastapi import status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    NotFoundException,
    PreconditionFailedException,
    PreconditionRequiredException,
)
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
from app.services.idempotency_service import IdempotencyService, compute_request_hash


class ExpenseService:
    """Service layer for creating, listing, updating, and deleting user expenses."""

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis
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

    async def create_expense(
        self,
        user: User,
        payload: ExpenseCreate,
        *,
        idempotency_key: str | None = None,
    ) -> tuple[ExpenseResponse, int]:
        """Create an expense, enforcing Idempotency-Key semantics when header is supplied."""
        if idempotency_key is None:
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
            return ExpenseResponse.model_validate(expense), status.HTTP_201_CREATED

        idemp = IdempotencyService(self.session, self.redis)
        lock_token = await idemp.acquire_redis_lock(user.id, idempotency_key)
        try:
            request_hash = compute_request_hash(payload)
            claim = await idemp.claim_or_replay(
                user_id=user.id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            if not claim.is_owner:
                cached = ExpenseResponse.model_validate(claim.cached_body)
                return cached, claim.cached_status or status.HTTP_201_CREATED

            try:
                await self._ensure_category_owned(payload.category_id, user.id)
                expense = await self.repo.create_expense(
                    user_id=user.id,
                    category_id=payload.category_id,
                    amount=payload.amount,
                    currency=payload.currency,
                    description=payload.description,
                    spent_on=payload.spent_on,
                )
                response_model = ExpenseResponse.model_validate(expense)
                await idemp.complete(
                    record_id=claim.record_id,  # type: ignore[arg-type]
                    response_status=status.HTTP_201_CREATED,
                    response_body=response_model.model_dump(mode="json"),
                )
                await self.session.commit()
                return response_model, status.HTTP_201_CREATED
            except Exception:
                await self.session.rollback()
                raise
        finally:
            await idemp.release_redis_lock(user.id, idempotency_key, lock_token)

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

    @staticmethod
    def parse_etag_version(if_match: str | None) -> int:
        """Parse version integer from an If-Match ETag header (428 if missing, 412 if invalid)."""
        if if_match is None or not if_match.strip():
            raise PreconditionRequiredException(
                message="If-Match header is required for updating an expense",
                code="IF_MATCH_REQUIRED",
            )
        cleaned = if_match.strip()
        if cleaned.startswith("W/"):
            cleaned = cleaned[2:].strip()
        cleaned = cleaned.strip('"').strip()
        try:
            version = int(cleaned)
        except ValueError as exc:
            raise PreconditionFailedException(
                message="Invalid If-Match ETag version",
                code="VERSION_CONFLICT",
            ) from exc
        if version < 1:
            raise PreconditionFailedException(
                message="Invalid If-Match ETag version",
                code="VERSION_CONFLICT",
            )
        return version

    async def update_expense(
        self,
        user: User,
        expense_id: uuid.UUID,
        payload: ExpenseUpdate,
        *,
        if_match: str | None,
    ) -> Expense:
        """Atomically verify version and update an expense in a single SQL statement."""
        expected_version = self.parse_etag_version(if_match)
        update_values = payload.model_dump(exclude_unset=True, exclude_none=True)
        if "category_id" in update_values:
            await self._ensure_category_owned(update_values["category_id"], user.id)

        updated = await self.repo.update_for_user(
            expense_id=expense_id,
            user_id=user.id,
            values=update_values,
            expected_version=expected_version,
        )
        if updated is None:
            exists = await self.repo.exists_for_user(expense_id, user.id)
            if not exists:
                raise NotFoundException(
                    message="Expense not found",
                    code="EXPENSE_NOT_FOUND",
                )
            raise PreconditionFailedException(
                message="Expense has been modified by another request",
                code="VERSION_CONFLICT",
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
