"""Expense CRUD and cursor-paginated listing REST API endpoints."""

from typing import Annotated
import uuid

from fastapi import APIRouter, Body, File, Header, Query, Response, UploadFile, status

from app.api.deps import CurrentUser, DBSession, ReceiptStorageDep, RedisClient
from app.schemas.common import CursorPage, ErrorResponse
from app.schemas.expense import (
    ExpenseCreate,
    ExpenseFilterParams,
    ExpenseResponse,
    ExpenseUpdate,
)
from app.schemas.import_job import ImportJobAcceptedResponse
from app.schemas.receipt import (
    ReceiptConfirmRequest,
    ReceiptDownloadResponse,
    ReceiptUploadRequest,
    ReceiptUploadResponse,
)
from app.services.expense_service import ExpenseService
from app.services.import_service import ImportService
from app.services.receipt_service import ReceiptService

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
    description="Deletes an expense owned by the authenticated user and cleans up any attached S3 receipt.",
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
    receipt_storage: ReceiptStorageDep,
) -> Response:
    """Delete a user-owned expense and its attached receipt if present."""
    service = ExpenseService(db)
    await service.delete_expense(
        current_user,
        expense_id,
        receipt_storage=receipt_storage,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{expense_id}/receipt",
    tags=["Receipts"],
    status_code=status.HTTP_200_OK,
    response_model=ReceiptUploadResponse,
    summary="Request a pre-signed S3 receipt upload URL",
    description=(
        "Generates a pre-signed upload URL scoped to receipts/{user_id}/{expense_id}/{uuid}.{ext} "
        "for JPG, PNG, or PDF files up to 5 MB."
    ),
    responses={
        status.HTTP_200_OK: {"model": ReceiptUploadResponse},
        status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def request_receipt_upload_url(
    expense_id: uuid.UUID,
    current_user: CurrentUser,
    db: DBSession,
    receipt_storage: ReceiptStorageDep,
    payload: ReceiptUploadRequest | None = Body(default=None),
) -> ReceiptUploadResponse:
    """Return a pre-signed upload URL and target receipt_key for an owned expense."""
    service = ReceiptService(db, storage=receipt_storage)
    request_payload = payload or ReceiptUploadRequest()
    return await service.request_upload_url(
        user=current_user,
        expense_id=expense_id,
        payload=request_payload,
    )


@router.post(
    "/{expense_id}/receipt/confirm",
    tags=["Receipts"],
    status_code=status.HTTP_200_OK,
    response_model=ExpenseResponse,
    summary="Confirm uploaded S3 receipt",
    description=(
        "Verifies that the uploaded object exists in storage, is at most 5 MB, and has valid "
        "JPG, PNG, or PDF magic bytes before attaching receipt_key to the expense."
    ),
    responses={
        status.HTTP_200_OK: {"model": ExpenseResponse},
        status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"model": ErrorResponse},
    },
)
async def confirm_receipt_upload(
    expense_id: uuid.UUID,
    payload: ReceiptConfirmRequest,
    response: Response,
    current_user: CurrentUser,
    db: DBSession,
    receipt_storage: ReceiptStorageDep,
) -> ExpenseResponse:
    """Validate uploaded receipt magic bytes and attach receipt_key to the expense."""
    service = ReceiptService(db, storage=receipt_storage)
    expense = await service.confirm_receipt(
        user=current_user,
        expense_id=expense_id,
        payload=payload,
    )
    response.headers["ETag"] = f'"{expense.version}"'
    return ExpenseResponse.model_validate(expense)


@router.get(
    "/{expense_id}/receipt",
    tags=["Receipts"],
    status_code=status.HTTP_200_OK,
    response_model=ReceiptDownloadResponse,
    summary="Get a 15-minute pre-signed receipt download link",
    description="Returns a time-limited (15-minute) pre-signed S3 URL to download the expense receipt.",
    responses={
        status.HTTP_200_OK: {"model": ReceiptDownloadResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def get_receipt_download_url(
    expense_id: uuid.UUID,
    current_user: CurrentUser,
    db: DBSession,
    receipt_storage: ReceiptStorageDep,
) -> ReceiptDownloadResponse:
    """Return a 15-minute pre-signed download link for an expense's receipt."""
    service = ReceiptService(db, storage=receipt_storage)
    return await service.get_download_url(
        user=current_user,
        expense_id=expense_id,
    )
