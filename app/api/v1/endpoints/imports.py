"""Bulk CSV import status endpoint."""

import uuid

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, DBSession
from app.schemas.common import ErrorResponse
from app.schemas.import_job import ImportJobStatusResponse
from app.services.import_service import ImportService

router = APIRouter(prefix="/imports", tags=["Imports"])


@router.get(
    "/{job_id}",
    status_code=status.HTTP_200_OK,
    response_model=ImportJobStatusResponse,
    summary="Get bulk CSV import job status",
    description="Returns processing status, row counts, and per-row validation errors for a user-owned import job.",
    responses={
        status.HTTP_200_OK: {"model": ImportJobStatusResponse},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def get_import_job_status(
    job_id: uuid.UUID,
    current_user: CurrentUser,
    db: DBSession,
) -> ImportJobStatusResponse:
    """Return progress and validation error details for an import job."""
    service = ImportService(db)
    job = await service.get_job_status(user=current_user, job_id=job_id)
    return ImportJobStatusResponse.model_validate(job)
