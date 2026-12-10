"""API v1 root router."""

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from app.api.v1.endpoints import auth, categories, expenses, imports, notifications, reports
from app.core.redis import check_redis_health
from app.db.session import check_db_health
from app.schemas.common import ErrorResponse, HealthResponse

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(categories.router)
api_router.include_router(expenses.router)
api_router.include_router(imports.router)
api_router.include_router(reports.router)
api_router.include_router(notifications.router)


@api_router.get(
    "/health",
    tags=["Health"],
    summary="Check service readiness",
    description="Verifies connectivity to PostgreSQL and Redis dependencies.",
    response_model=HealthResponse,
    responses={
        status.HTTP_200_OK: {"model": HealthResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
async def health_check() -> HealthResponse | JSONResponse:
    """Return service health status for PostgreSQL and Redis."""
    db_ok = await check_db_health()
    redis_ok = await check_redis_health()

    overall_ok = db_ok and redis_ok
    payload = HealthResponse(
        status="ok" if overall_ok else "degraded",
        database="ok" if db_ok else "unavailable",
        redis="ok" if redis_ok else "unavailable",
    )

    if not overall_ok:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )
    return payload
