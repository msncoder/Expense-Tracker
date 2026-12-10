"""Category REST API endpoints."""

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, DBSession
from app.schemas.category import (
    CategoryCreate,
    CategoryResponse,
    CategorySummaryResponse,
)
from app.schemas.common import ErrorResponse
from app.services.category_service import CategoryService

router = APIRouter(prefix="/categories", tags=["Categories"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=CategoryResponse,
    summary="Create a category",
    description="Creates a new expense category with an optional monthly budget in the user's base currency.",
    responses={
        status.HTTP_201_CREATED: {"model": CategoryResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def create_category(
    payload: CategoryCreate,
    current_user: CurrentUser,
    db: DBSession,
) -> CategoryResponse:
    """Create a category for the authenticated user."""
    service = CategoryService(db)
    category = await service.create_category(current_user, payload)
    return CategoryResponse.model_validate(category)


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=list[CategorySummaryResponse],
    summary="List categories with monthly spend",
    description="Lists the authenticated user's categories along with this month's total spend vs budget in base currency.",
    responses={
        status.HTTP_200_OK: {"model": list[CategorySummaryResponse]},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    },
)
async def list_categories(
    current_user: CurrentUser,
    db: DBSession,
) -> list[CategorySummaryResponse]:
    """List user categories with current month spend vs budget."""
    service = CategoryService(db)
    return await service.list_categories(current_user)
