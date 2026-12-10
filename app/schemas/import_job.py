"""Pydantic v2 schemas for asynchronous bulk CSV expense imports."""

from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


class ImportRowError(BaseModel):
    """Per-row validation failure recorded during CSV import processing."""

    row: int = Field(ge=1)
    error: str


class ImportJobAcceptedResponse(BaseModel):
    """Response returned immediately (HTTP 202) after streaming CSV upload."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    job_id: uuid.UUID = Field(validation_alias="id")
    status: str
    file_name: str
    created_at: datetime


class ImportJobStatusResponse(BaseModel):
    """Progress, counts, and row-level validation errors for an import job."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    job_id: uuid.UUID = Field(validation_alias="id")
    status: str
    file_name: str
    rows_done: int = Field(ge=0)
    rows_failed: int = Field(ge=0)
    errors: list[ImportRowError] = Field(default_factory=list)
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
