"""Expense CRUD and cursor-paginated listing REST API endpoints."""

from typing import Annotated
import uuid

from fastapi import APIRouter, File, Header, Query, Response, UploadFile, status

from app.api.deps import CurrentUser, DBSession, RedisClient
from app.schemas.common import CursorPage, ErrorResponse
from app.schemas.expense import (
    ExpenseCreate,
    ExpenseFilterParams,
    ExpenseResponse,
    ExpenseUpdate,
)
from app.schemas.import_job import ImportJobAcceptedResponse
from app.services.expense_service import ExpenseService
from app.services.import_service import ImportService

router = APIRouter(prefix="/expenses", tags=["Expenses"])


@router.post(
    "/import",
    tags=["Imports"],
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ImportJobAcceptedResponse,
    summary="Import expenses from a CSV file",
    description=(
        "Streams a CSV file (up to 100,000 rows) to temporary storage, checks SHA-256 "
        "deduplication per user, and queues an asynchronous bulk import job."
    ),
    responses={
        status.HTTP_202_ACCEPTED: {"model": ImportJobAcceptedResponse},
        status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def import_expenses_csv(
    current_user: CurrentUser,
    db: DBSession,
    redis: RedisClient,
    file: UploadFile = File(..., description="CSV file containing expense rows"),
) -> ImportJobAcceptedResponse:
    """Queue an asynchronous bulk CSV expense import job."""
    service = ImportService(db, redis=redis)
    job = await service.enqueue_csv_import(user=current_user, file=file)
    return ImportJobAcceptedResponse.model_validate(job)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ExpenseResponse,
    summary="Create an expense",
    description=(
        "Creates a new expense in an owned category with strict Decimal money validation. "
        "Supports safe retries via the optional Idempotency-Key header (24-hour TTL)."
    ),
    responses={
        status.HTTP_201_CREATED: {"model": ExpenseResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def create_expense(
    payload: ExpenseCreate,
    response: Response,
    current_user: CurrentUser,
    db: DBSession,
    redis: RedisClient,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ExpenseResponse:
    """Create an expense owned by the authenticated user."""
    service = ExpenseService(db, redis=redis)
    expense_resp, status_code = await service.create_expense(
        current_user,
        payload,
        idempotency_key=idempotency_key,
    )
    response.status_code = status_code
    response.headers["ETag"] = f'"{expense_resp.version}"'
    return expense_resp


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=CursorPage[ExpenseResponse],
    summary="List expenses with filters and cursor pagination",
    description=(
        "Lists the authenticated user's expenses sorted by spent_on DESC, id DESC "
        "using keyset cursor pagination and optional filters."
    ),
    responses={
        status.HTTP_200_OK: {"model": CursorPage[ExpenseResponse]},
        status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def list_expenses(
    filters: Annotated[ExpenseFilterParams, Query()],
    current_user: CurrentUser,
    db: DBSession,
) -> CursorPage[ExpenseResponse]:
    """List expenses with filtering and keyset pagination."""
    service = ExpenseService(db)
    return await service.list_expenses(current_user, filters)


@router.get(
    "/{expense_id}",
    status_code=status.HTTP_200_OK,
    response_model=ExpenseResponse,
    summary="Get a single expense",
    description="Fetches one user-owned expense and sets an ETag header based on its version.",
    responses={
        status.HTTP_200_OK: {"model": ExpenseResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def get_expense(
    expense_id: uuid.UUID,
    response: Response,
    current_user: CurrentUser,
    db: DBSession,
) -> ExpenseResponse:
    """Get a single expense owned by the authenticated user."""
    service = ExpenseService(db)
    expense = await service.get_expense(current_user, expense_id)
    response.headers["ETag"] = f'"{expense.version}"'
    return ExpenseResponse.model_validate(expense)


@router.patch(
    "/{expense_id}",
    status_code=status.HTTP_200_OK,
    response_model=ExpenseResponse,
    summary="Update an expense",
    description=(
        "Partially updates an owned expense using optimistic locking. "
        "Requires an If-Match header matching the expense ETag version; returns 428 if missing "
        "or 412 if another update occurred."
    ),
    responses={
        status.HTTP_200_OK: {"model": ExpenseResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_412_PRECONDITION_FAILED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
        status.HTTP_428_PRECONDITION_REQUIRED: {"model": ErrorResponse},
    },
)
async def update_expense(
    expense_id: uuid.UUID,
    payload: ExpenseUpdate,
    response: Response,
    current_user: CurrentUser,
    db: DBSession,
    redis: RedisClient,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> ExpenseResponse:
    """Update a user-owned expense with single-SQL optimistic locking."""
    service = ExpenseService(db, redis=redis)
    updated = await service.update_expense(
        current_user,
        expense_id,
        payload,
        if_match=if_match,
    )
    response.headers["ETag"] = f'"{updated.version}"'
    return ExpenseResponse.model_validate(updated)


@router.delete(
    "/{expense_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an expense",
    description="Deletes an expense owned by the authenticated user.",
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "Expense deleted"},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def delete_expense(
    expense_id: uuid.UUID,
    current_user: CurrentUser,
    db: DBSession,
) -> Response:
    """Delete a user-owned expense."""
    service = ExpenseService(db)
    await service.delete_expense(current_user, expense_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
