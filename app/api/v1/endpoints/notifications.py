"""Budget alert notifications REST API endpoint."""

from fastapi import APIRouter, Query, status

from app.api.deps import CurrentUser, DBSession
from app.schemas.common import ErrorResponse
from app.schemas.notification import NotificationResponse
from app.services.budget_service import BudgetService

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=list[NotificationResponse],
    summary="List budget alert notifications",
    description=(
        "Returns budget threshold alert notifications (80% and 100%) generated for "
        "the authenticated user, ordered newest first."
    ),
    responses={
        status.HTTP_200_OK: {"model": list[NotificationResponse]},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def list_notifications(
    current_user: CurrentUser,
    db: DBSession,
    limit: int = Query(default=50, ge=1, le=200, description="Maximum notifications to return"),
) -> list[NotificationResponse]:
    """Return budget notifications owned by the authenticated user."""
    service = BudgetService(db)
    notifications = await service.list_notifications(user_id=current_user.id, limit=limit)
    return [NotificationResponse.model_validate(item) for item in notifications]
