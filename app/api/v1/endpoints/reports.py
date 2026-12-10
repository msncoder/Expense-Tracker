"""Monthly spending report REST API endpoint."""

from fastapi import APIRouter, Query, status

from app.api.deps import CurrentUser, DBSession
from app.schemas.common import ErrorResponse
from app.schemas.report import MonthlyReportResponse
from app.services.report_service import ReportService

router = APIRouter(prefix="/reports", tags=["Reports"])


@router.get(
    "/monthly",
    status_code=status.HTTP_200_OK,
    response_model=MonthlyReportResponse,
    summary="Get monthly spending report",
    description=(
        "Returns per-category spending totals converted to the user's base currency, "
        "monthly budget, percent used, and month-over-month change in a single SQL query."
    ),
    responses={
        status.HTTP_200_OK: {"model": MonthlyReportResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def get_monthly_report(
    current_user: CurrentUser,
    db: DBSession,
    year: int = Query(..., ge=1970, le=2100, examples=[2026]),
    month: int = Query(..., ge=1, le=12, examples=[10]),
) -> MonthlyReportResponse:
    """Return the user's monthly multi-currency expense report."""
    service = ReportService(db)
    return await service.get_monthly_report(user=current_user, year=year, month=month)
