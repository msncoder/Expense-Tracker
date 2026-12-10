"""Custom application exceptions and unified FastAPI exception handlers."""

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger
from app.schemas.common import ErrorBody, ErrorResponse

logger = get_logger(__name__)


class AppException(Exception):
    """Base application exception rendered in the unified API error envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []
        self.headers = headers


class BadRequestException(AppException):
    def __init__(
        self,
        message: str = "Bad request",
        code: str = "BAD_REQUEST",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(status.HTTP_400_BAD_REQUEST, code, message, details)


class UnauthorizedException(AppException):
    def __init__(
        self,
        message: str = "Could not validate credentials",
        code: str = "UNAUTHORIZED",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(
            status.HTTP_401_UNAUTHORIZED,
            code,
            message,
            details,
            headers={"WWW-Authenticate": "Bearer"},
        )


class NotFoundException(AppException):
    def __init__(
        self,
        message: str = "Resource not found",
        code: str = "NOT_FOUND",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(status.HTTP_404_NOT_FOUND, code, message, details)


class ConflictException(AppException):
    def __init__(
        self,
        message: str = "Resource already exists",
        code: str = "CONFLICT",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(status.HTTP_409_CONFLICT, code, message, details)


class PreconditionFailedException(AppException):
    def __init__(
        self,
        message: str = "Resource version mismatch",
        code: str = "PRECONDITION_FAILED",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(status.HTTP_412_PRECONDITION_FAILED, code, message, details)


class UnprocessableEntityException(AppException):
    def __init__(
        self,
        message: str = "Unprocessable entity",
        code: str = "UNPROCESSABLE_ENTITY",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(status.HTTP_422_UNPROCESSABLE_ENTITY, code, message, details)


class PreconditionRequiredException(AppException):
    def __init__(
        self,
        message: str = "If-Match header is required",
        code: str = "PRECONDITION_REQUIRED",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(status.HTTP_428_PRECONDITION_REQUIRED, code, message, details)


class RateLimitExceededException(AppException):
    def __init__(
        self,
        retry_after: int,
        message: str = "Too many failed login attempts. Please try again later.",
        code: str = "RATE_LIMIT_EXCEEDED",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(
            status.HTTP_429_TOO_MANY_REQUESTS,
            code,
            message,
            details,
            headers={"Retry-After": str(max(1, retry_after))},
        )


def _build_error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    payload = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            details=details or [],
        )
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(),
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach unified error handlers to the FastAPI instance."""

    @app.exception_handler(AppException)
    async def handle_app_exception(_request: Request, exc: AppException) -> JSONResponse:
        return _build_error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_exception(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        details: list[dict[str, Any]] = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", []))
            details.append(
                {
                    "field": loc,
                    "message": err.get("msg", "Invalid value"),
                    "type": err.get("type", "validation_error"),
                }
            )
        return _build_error_response(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="VALIDATION_ERROR",
            message="Request validation failed",
            details=details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        code_map = {
            status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
            status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
            status.HTTP_403_FORBIDDEN: "FORBIDDEN",
            status.HTTP_404_NOT_FOUND: "NOT_FOUND",
            status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
            status.HTTP_409_CONFLICT: "CONFLICT",
            status.HTTP_412_PRECONDITION_FAILED: "PRECONDITION_FAILED",
            status.HTTP_422_UNPROCESSABLE_ENTITY: "UNPROCESSABLE_ENTITY",
            status.HTTP_428_PRECONDITION_REQUIRED: "PRECONDITION_REQUIRED",
            status.HTTP_429_TOO_MANY_REQUESTS: "RATE_LIMIT_EXCEEDED",
        }
        code = code_map.get(exc.status_code, f"HTTP_{exc.status_code}")
        message = exc.detail if isinstance(exc.detail, str) else "HTTP error"
        return _build_error_response(
            status_code=exc.status_code,
            code=code,
            message=message,
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server exception: %s", exc)
        return _build_error_response(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="INTERNAL_SERVER_ERROR",
            message="An unexpected internal server error occurred",
        )
