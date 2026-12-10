"""Pydantic v2 schemas for pre-signed S3 receipt uploads, confirmation, and downloads."""

from typing import Literal
import uuid

from pydantic import BaseModel, Field, field_validator

from app.core.config import settings

ReceiptMimeType = Literal["image/jpeg", "image/png", "application/pdf"]


class ReceiptUploadRequest(BaseModel):
    """Parameters to request a pre-signed receipt upload URL."""

    content_type: ReceiptMimeType = Field(
        default="image/jpeg",
        examples=["image/png"],
        description="Allowed receipt MIME types: image/jpeg, image/png, application/pdf",
    )
    file_size: int | None = Field(
        default=None,
        ge=1,
        le=settings.RECEIPT_MAX_SIZE_BYTES,
        examples=[102400],
        description="Optional declared file size in bytes (max 5 MB)",
    )

    @field_validator("content_type", mode="before")
    @classmethod
    def _normalize_content_type(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("content_type must be a MIME type string")
        cleaned = value.split(";", 1)[0].strip().lower()
        if cleaned == "image/jpg":
            return "image/jpeg"
        return cleaned


class ReceiptUploadResponse(BaseModel):
    """Pre-signed upload instructions returned by POST /expenses/{id}/receipt."""

    upload_url: str
    receipt_key: str
    method: Literal["PUT"] = "PUT"
    headers: dict[str, str]
    expires_in: int
    max_size_bytes: int


class ReceiptConfirmRequest(BaseModel):
    """Payload confirming that the receipt has been uploaded to S3."""

    receipt_key: str = Field(
        ...,
        min_length=10,
        max_length=512,
        examples=["receipts/00000000-0000-0000-0000-000000000000/00000000-0000-0000-0000-000000000000/file.png"],
    )

    @field_validator("receipt_key")
    @classmethod
    def _strip_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("receipt_key cannot be blank")
        return cleaned


class ReceiptDownloadResponse(BaseModel):
    """Time-limited pre-signed download link returned by GET /expenses/{id}/receipt."""

    expense_id: uuid.UUID
    receipt_key: str
    download_url: str
    expires_in: int
