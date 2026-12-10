"""Single storage & business-logic module for S3/MinIO receipts and cleanup retries.

All object storage (aioboto3/S3/MinIO) interactions live exclusively in this module
so switching between MinIO/LocalStack and AWS S3 requires only environment variables.
"""

from dataclasses import dataclass
import logging
import re
from typing import Protocol
import uuid

import aioboto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    BadRequestException,
    NotFoundException,
    UnprocessableEntityException,
)
from app.db.models.expense import Expense
from app.db.models.receipt_cleanup import ReceiptCleanup
from app.db.models.user import User
from app.repositories.expense_repository import ExpenseRepository
from app.schemas.receipt import (
    ReceiptConfirmRequest,
    ReceiptDownloadResponse,
    ReceiptUploadRequest,
    ReceiptUploadResponse,
)

logger = logging.getLogger(__name__)

UPLOAD_URL_EXPIRY_SECONDS = 900
ALLOWED_RECEIPT_MIME_TYPES: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "application/pdf": "pdf",
}
EXTENSION_TO_MIME: dict[str, str] = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "pdf": "application/pdf",
}
_RECEIPT_FILENAME_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(jpg|png|pdf)$"
)


def detect_receipt_mime_from_magic_bytes(header: bytes) -> str | None:
    """Identify JPEG, PNG, or PDF solely from file magic bytes."""
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"%PDF-"):
        return "application/pdf"
    return None


@dataclass(frozen=True)
class StoredObjectHead:
    """Metadata and leading magic bytes fetched from object storage."""

    content_length: int
    header_bytes: bytes


class ReceiptStorageBackend(Protocol):
    """Protocol implemented by S3ReceiptStorage (and test fakes when needed)."""

    async def generate_presigned_upload_url(
        self,
        *,
        receipt_key: str,
        content_type: str,
        expires_in: int = UPLOAD_URL_EXPIRY_SECONDS,
    ) -> str: ...

    async def head_and_read_magic_bytes(
        self,
        *,
        receipt_key: str,
        num_bytes: int = 16,
    ) -> StoredObjectHead | None: ...

    async def generate_presigned_download_url(
        self,
        *,
        receipt_key: str,
        expires_in: int = settings.RECEIPT_DOWNLOAD_EXPIRY_SECONDS,
    ) -> str: ...

    async def delete_object(self, *, receipt_key: str) -> None: ...


class S3ReceiptStorage:
    """Async S3/MinIO storage adapter powered by aioboto3."""

    def __init__(
        self,
        *,
        bucket_name: str | None = None,
        endpoint_url: str | None = None,
        region_name: str | None = None,
        aws_access_key_id: str | None = None,
        aws_secret_access_key: str | None = None,
    ) -> None:
        self.bucket_name = bucket_name or settings.S3_BUCKET_NAME
        self.endpoint_url = (
            settings.S3_ENDPOINT_URL if endpoint_url is None else endpoint_url
        ) or None
        self.region_name = region_name or settings.S3_REGION
        self.aws_access_key_id = (
            settings.AWS_ACCESS_KEY_ID if aws_access_key_id is None else aws_access_key_id
        )
        self.aws_secret_access_key = (
            settings.AWS_SECRET_ACCESS_KEY
            if aws_secret_access_key is None
            else aws_secret_access_key
        )
        self._session = aioboto3.Session(
            aws_access_key_id=self.aws_access_key_id,
            aws_secret_access_key=self.aws_secret_access_key,
            region_name=self.region_name,
        )
        self._boto_config = BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"} if self.endpoint_url else {},
        )

    def _client(self):
        return self._session.client(
            "s3",
            endpoint_url=self.endpoint_url,
            config=self._boto_config,
        )

    async def generate_presigned_upload_url(
        self,
        *,
        receipt_key: str,
        content_type: str,
        expires_in: int = UPLOAD_URL_EXPIRY_SECONDS,
    ) -> str:
        async with self._client() as client:
            return await client.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": self.bucket_name,
                    "Key": receipt_key,
                    "ContentType": content_type,
                },
                ExpiresIn=expires_in,
            )

    async def head_and_read_magic_bytes(
        self,
        *,
        receipt_key: str,
        num_bytes: int = 16,
    ) -> StoredObjectHead | None:
        async with self._client() as client:
            try:
                head = await client.head_object(
                    Bucket=self.bucket_name,
                    Key=receipt_key,
                )
            except ClientError as exc:
                error_code = str(exc.response.get("Error", {}).get("Code", ""))
                http_status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                if error_code in {"404", "NoSuchKey", "NotFound"} or http_status == 404:
                    return None
                raise

            content_length = int(head.get("ContentLength", 0))
            if content_length <= 0:
                return StoredObjectHead(content_length=0, header_bytes=b"")

            range_end = max(0, min(num_bytes, content_length) - 1)
            obj = await client.get_object(
                Bucket=self.bucket_name,
                Key=receipt_key,
                Range=f"bytes=0-{range_end}",
            )
            async with obj["Body"] as body_stream:
                header_bytes = await body_stream.read(num_bytes)

            return StoredObjectHead(
                content_length=content_length,
                header_bytes=header_bytes,
            )

    async def generate_presigned_download_url(
        self,
        *,
        receipt_key: str,
        expires_in: int = settings.RECEIPT_DOWNLOAD_EXPIRY_SECONDS,
    ) -> str:
        async with self._client() as client:
            return await client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket_name,
                    "Key": receipt_key,
                },
                ExpiresIn=expires_in,
            )

    async def delete_object(self, *, receipt_key: str) -> None:
        async with self._client() as client:
            await client.delete_object(
                Bucket=self.bucket_name,
                Key=receipt_key,
            )


class ReceiptService:
    """Coordinates expense ownership, S3 receipt URLs, magic-byte validation, and cleanup retries."""

    def __init__(
        self,
        session: AsyncSession,
        storage: ReceiptStorageBackend | None = None,
    ) -> None:
        self.session = session
        self.repo = ExpenseRepository(session)
        self.storage: ReceiptStorageBackend = storage or S3ReceiptStorage()

    async def _get_owned_expense(self, user_id: uuid.UUID, expense_id: uuid.UUID) -> Expense:
        expense = await self.repo.get_by_id_for_user(expense_id, user_id)
        if expense is None:
            raise NotFoundException(
                message="Expense not found",
                code="EXPENSE_NOT_FOUND",
            )
        return expense

    @staticmethod
    def build_receipt_key(
        *,
        user_id: uuid.UUID,
        expense_id: uuid.UUID,
        content_type: str,
    ) -> str:
        ext = ALLOWED_RECEIPT_MIME_TYPES.get(content_type)
        if ext is None:
            raise BadRequestException(
                message="Unsupported receipt content type",
                code="UNSUPPORTED_RECEIPT_TYPE",
            )
        return f"receipts/{user_id}/{expense_id}/{uuid.uuid4()}.{ext}"

    @staticmethod
    def validate_receipt_key_for_expense(
        *,
        receipt_key: str,
        user_id: uuid.UUID,
        expense_id: uuid.UUID,
    ) -> str:
        """Verify receipt_key matches `receipts/{user_id}/{expense_id}/{uuid}.{ext}` and return ext."""
        expected_prefix = f"receipts/{user_id}/{expense_id}/"
        if not receipt_key.startswith(expected_prefix):
            raise BadRequestException(
                message="Receipt key does not match the target user and expense",
                code="INVALID_RECEIPT_KEY",
            )
        remainder = receipt_key[len(expected_prefix) :]
        match = _RECEIPT_FILENAME_RE.match(remainder)
        if not match:
            raise BadRequestException(
                message="Receipt key filename must be a valid UUID with .jpg, .png, or .pdf extension",
                code="INVALID_RECEIPT_KEY",
            )
        return match.group(1)

    async def request_upload_url(
        self,
        *,
        user: User,
        expense_id: uuid.UUID,
        payload: ReceiptUploadRequest,
    ) -> ReceiptUploadResponse:
        """Issue a pre-signed S3 upload URL scoped to a user-owned expense."""
        await self._get_owned_expense(user.id, expense_id)
        receipt_key = self.build_receipt_key(
            user_id=user.id,
            expense_id=expense_id,
            content_type=payload.content_type,
        )
        upload_url = await self.storage.generate_presigned_upload_url(
            receipt_key=receipt_key,
            content_type=payload.content_type,
            expires_in=UPLOAD_URL_EXPIRY_SECONDS,
        )
        return ReceiptUploadResponse(
            upload_url=upload_url,
            receipt_key=receipt_key,
            method="PUT",
            headers={"Content-Type": payload.content_type},
            expires_in=UPLOAD_URL_EXPIRY_SECONDS,
            max_size_bytes=settings.RECEIPT_MAX_SIZE_BYTES,
        )

    async def _best_effort_delete_or_enqueue(self, receipt_key: str) -> None:
        """Attempt immediate S3 delete; if it fails, enqueue ReceiptCleanup for async retry."""
        try:
            await self.storage.delete_object(receipt_key=receipt_key)
        except (ClientError, BotoCoreError, OSError, Exception) as exc:
            logger.warning(
                "S3 delete failed for key=%s, queueing ReceiptCleanup retry: %s",
                receipt_key,
                exc,
            )
            self.session.add(
                ReceiptCleanup(
                    receipt_key=receipt_key,
                    status="PENDING",
                    attempts=0,
                    last_error=str(exc)[:1000],
                )
            )
            await self.session.commit()

    async def confirm_receipt(
        self,
        *,
        user: User,
        expense_id: uuid.UUID,
        payload: ReceiptConfirmRequest,
    ) -> Expense:
        """Verify S3 object existence, <= 5MB size, and real magic bytes before saving receipt_key."""
        expense = await self._get_owned_expense(user.id, expense_id)
        ext = self.validate_receipt_key_for_expense(
            receipt_key=payload.receipt_key,
            user_id=user.id,
            expense_id=expense_id,
        )

        head = await self.storage.head_and_read_magic_bytes(
            receipt_key=payload.receipt_key,
            num_bytes=16,
        )
        if head is None:
            raise NotFoundException(
                message="Uploaded receipt file was not found in storage",
                code="RECEIPT_NOT_UPLOADED",
            )
        if head.content_length <= 0:
            await self._best_effort_delete_or_enqueue(payload.receipt_key)
            raise BadRequestException(
                message="Uploaded receipt file is empty",
                code="EMPTY_RECEIPT_FILE",
            )
        if head.content_length > settings.RECEIPT_MAX_SIZE_BYTES:
            await self._best_effort_delete_or_enqueue(payload.receipt_key)
            raise BadRequestException(
                message=f"Receipt file exceeds maximum size of {settings.RECEIPT_MAX_SIZE_BYTES // (1024 * 1024)} MB",
                code="RECEIPT_TOO_LARGE",
            )

        detected_mime = detect_receipt_mime_from_magic_bytes(head.header_bytes)
        expected_mime = EXTENSION_TO_MIME[ext]
        if detected_mime is None or detected_mime != expected_mime:
            await self._best_effort_delete_or_enqueue(payload.receipt_key)
            raise UnprocessableEntityException(
                message="Uploaded file content does not match an allowed JPG, PNG, or PDF magic signature",
                code="INVALID_RECEIPT_CONTENT",
            )

        previous_key = expense.receipt_key
        expense.receipt_key = payload.receipt_key
        await self.session.commit()
        await self.session.refresh(expense)

        if previous_key and previous_key != payload.receipt_key:
            await self._best_effort_delete_or_enqueue(previous_key)

        return expense

    async def get_download_url(
        self,
        *,
        user: User,
        expense_id: uuid.UUID,
    ) -> ReceiptDownloadResponse:
        """Generate a 15-minute pre-signed download link for an expense's confirmed receipt."""
        expense = await self._get_owned_expense(user.id, expense_id)
        if not expense.receipt_key:
            raise NotFoundException(
                message="No receipt is attached to this expense",
                code="RECEIPT_NOT_FOUND",
            )

        download_url = await self.storage.generate_presigned_download_url(
            receipt_key=expense.receipt_key,
            expires_in=settings.RECEIPT_DOWNLOAD_EXPIRY_SECONDS,
        )
        return ReceiptDownloadResponse(
            expense_id=expense.id,
            receipt_key=expense.receipt_key,
            download_url=download_url,
            expires_in=settings.RECEIPT_DOWNLOAD_EXPIRY_SECONDS,
        )

    async def cleanup_deleted_receipt(self, receipt_key: str) -> None:
        """Delete an S3 receipt after expense deletion or enqueue ReceiptCleanup on failure."""
        await self._best_effort_delete_or_enqueue(receipt_key)
