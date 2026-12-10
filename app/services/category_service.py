"""Category business logic."""

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException
from app.db.models.category import Category
from app.db.models.user import User
from app.repositories.category_repository import CategoryRepository
from app.schemas.category import CategoryCreate, CategorySummaryResponse
from app.utils.currency import quantize_money


def _current_month_bounds() -> tuple[date, date]:
    today = datetime.now(timezone.utc).date()
    month_start = today.replace(day=1)
    if month_start.month == 12:
        next_month_start = date(month_start.year + 1, 1, 1)
    else:
        next_month_start = date(month_start.year, month_start.month + 1, 1)
    return month_start, next_month_start


class CategoryService:
    """Service for creating categories and summarizing monthly spend vs budget."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = CategoryRepository(session)

    async def create_category(self, user: User, payload: CategoryCreate) -> Category:
        """Create a new category owned by `user`, rejecting duplicates with 409."""
        try:
            category = await self.repo.create_category(
                user_id=user.id,
                name=payload.name,
                monthly_budget=payload.monthly_budget,
            )
            await self.session.commit()
            return category
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictException(
                message="A category with this name already exists",
                code="CATEGORY_ALREADY_EXISTS",
            ) from exc

    async def list_categories(self, user: User) -> list[CategorySummaryResponse]:
        """List user categories with this month's spend vs budget in base currency."""
        month_start, next_month_start = _current_month_bounds()
        rows = await self.repo.list_with_month_spend(
            user_id=user.id,
            base_currency=user.base_currency,
            month_start=month_start,
            next_month_start=next_month_start,
        )

        summaries: list[CategorySummaryResponse] = []
        for row in rows:
            spent = quantize_money(Decimal(row["spent_this_month"]))
            budget: Decimal | None = row["monthly_budget"]

            remaining: Decimal | None = None
            percent_used: Decimal | None = None
            if budget is not None:
                remaining = quantize_money(budget - spent)
                percent_used = quantize_money((spent / budget) * Decimal("100"))

            summaries.append(
                CategorySummaryResponse(
                    id=row["id"],
                    name=row["name"],
                    monthly_budget=budget,
                    spent_this_month=spent,
                    remaining_budget=remaining,
                    percent_used=percent_used,
                    created_at=row["created_at"],
                )
            )
        return summaries
