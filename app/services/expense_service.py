"""Expense business logic with strict per-user ownership isolation."""

import logging
import uuid

from fastapi import status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    NotFoundException,
    PreconditionFailedException,
    PreconditionRequiredException,
)
from app.db.models.category import Category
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
from app.services.budget_service import OUTBOX_WAKEUP_CHANNEL, BudgetService
from app.services.idempotency_service import IdempotencyService, compute_request_hash
from app.services.receipt_service import ReceiptService, ReceiptStorageBackend

logger = logging.getLogger(__name__)
_BUDGET_RELEVANT_UPDATE_FIELDS = frozenset({"amount", "currency", "spent_on", "category_id"})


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
    ) -> Category:
        category = await self.category_repo.get_by_id_for_user(category_id, user_id)
        if category is None:
            raise NotFoundException(
                message="Category not found",
                code="CATEGORY_NOT_FOUND",
            )
        return category

    async def _notify_outbox_wakeup(self) -> None:
        """Send a best-effort non-blocking Redis signal so workers wake up immediately."""
        if self.redis is None:
            return
        try:
            await self.redis.publish(OUTBOX_WAKEUP_CHANNEL, "1")
        except RedisError as exc:
            logger.warning("Failed to publish outbox wakeup signal: %s", exc)

    @staticmethod
    def _has_active_budget(category: Category | None) -> bool:
        return (
            category is not None
            and category.monthly_budget is not None
            and category.monthly_budget > 0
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
            category = await self._ensure_category_owned(payload.category_id, user.id)
            expense = await self.repo.create_expense(
                user_id=user.id,
                category_id=payload.category_id,
                amount=payload.amount,
                currency=payload.currency,
                description=payload.description,
                spent_on=payload.spent_on,
            )
            should_notify = self._has_active_budget(category)
            if should_notify:
                BudgetService(self.session).enqueue_budget_check(
                    user_id=user.id,
                    category_id=expense.category_id,
                    spent_on=expense.spent_on,
                )
            await self.session.commit()
            if should_notify:
                await self._notify_outbox_wakeup()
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
                category = await self._ensure_category_owned(payload.category_id, user.id)
                expense = await self.repo.create_expense(
                    user_id=user.id,
                    category_id=payload.category_id,
                    amount=payload.amount,
                    currency=payload.currency,
                    description=payload.description,
                    spent_on=payload.spent_on,
                )
                should_notify = self._has_active_budget(category)
                if should_notify:
                    BudgetService(self.session).enqueue_budget_check(
                        user_id=user.id,
                        category_id=expense.category_id,
                        spent_on=expense.spent_on,
                    )
                response_model = ExpenseResponse.model_validate(expense)
                await idemp.complete(
                    record_id=claim.record_id,  # type: ignore[arg-type]
                    response_status=status.HTTP_201_CREATED,
                    response_body=response_model.model_dump(mode="json"),
                )
                await self.session.commit()
            except Exception:
                await self.session.rollback()
                raise
        finally:
            await idemp.release_redis_lock(user.id, idempotency_key, lock_token)

        if should_notify:
            await self._notify_outbox_wakeup()
        return response_model, status.HTTP_201_CREATED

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
        target_category: Category | None = None
        if "category_id" in update_values:
            target_category = await self._ensure_category_owned(update_values["category_id"], user.id)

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

        should_notify = False
        if any(field in update_values for field in _BUDGET_RELEVANT_UPDATE_FIELDS):
            if target_category is None:
                target_category = await self.category_repo.get_by_id_for_user(
                    updated.category_id,
                    user.id,
                )
            should_notify = self._has_active_budget(target_category)
            if should_notify:
                BudgetService(self.session).enqueue_budget_check(
                    user_id=user.id,
                    category_id=updated.category_id,
                    spent_on=updated.spent_on,
                )

        await self.session.commit()
        if should_notify:
            await self._notify_outbox_wakeup()
        return updated

    async def delete_expense(
        self,
        user: User,
        expense_id: uuid.UUID,
        *,
        receipt_storage: ReceiptStorageBackend | None = None,
    ) -> None:
        """Delete a user-owned expense and clean up any attached S3 receipt."""
        deleted = await self.repo.delete_for_user(
            expense_id=expense_id,
            user_id=user.id,
        )
        if deleted is None:
            raise NotFoundException(
                message="Expense not found",
                code="EXPENSE_NOT_FOUND",
            )
        receipt_key = deleted.receipt_key
        await self.session.commit()

        if receipt_key:
            receipt_service = ReceiptService(self.session, storage=receipt_storage)
            await receipt_service.cleanup_deleted_receipt(receipt_key)
