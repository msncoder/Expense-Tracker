"""FastAPI application entrypoint, lifespan hooks, and middleware."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import uuid

from fastapi import FastAPI, Request, Response

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger, request_id_ctx
from app.core.redis import close_redis, init_redis
from app.db.session import engine

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown of async infrastructure connections."""
    configure_logging(settings.LOG_LEVEL)
    logger.info("Starting %s in %s mode", settings.APP_NAME, settings.APP_ENV)
    await init_redis()
    try:
        yield
    finally:
        await close_redis()
        await engine.dispose()
        logger.info("Shutdown complete for %s", settings.APP_NAME)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    application = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        description=(
            "Multi-currency Expense Tracker REST API with async SQLAlchemy 2.0, "
            "PostgreSQL, Redis, optimistic locking, transactional outbox alerts, "
            "streaming CSV import, and S3 receipt management."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def request_id_middleware(request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        try:
            response: Response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_ctx.reset(token)

    register_exception_handlers(application)
    application.include_router(api_router, prefix=settings.API_V1_PREFIX)
    return application


app = create_app()
