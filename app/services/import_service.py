"""Service layer for streaming CSV uploads, duplicate detection, and job status lookup."""

import asyncio
import hashlib
import logging
import os
from pathlib import Path
import uuid

import aiofiles
from fastapi import UploadFile
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    BadRequestException,
    ConflictException,
    NotFoundException,
)
from app.db.models.import_job import ImportJob
from app.db.models.user import User

logger = logging.getLogger(__name__)

IMPORT_WAKEUP_CHANNEL = "imports:wakeup"
UPLOAD_CHUNK_SIZE = 64 * 1024
MAX_CSV_UPLOAD_BYTES = 50 * 1024 * 1024
ALLOWED_CSV_CONTENT_TYPES = frozenset(
    {
        "text/csv",
        "application/csv",
        "application/vnd.ms-excel",
        "text/plain",
        "application/octet-stream",
    }
)


async def _safe_unlink(path: Path) -> None:
    """Remove a temporary upload file without blocking the event loop."""
    try:
        await asyncio.to_thread(path.unlink, missing_ok=True)
    except OSError as exc:
        logger.warning("Failed to remove temporary import file %s: %s", path, exc)


class ImportService:
    """Handles streaming CSV expense imports and per-user job status queries."""

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis

    async def _notify_import_wakeup(self) -> None:
        """Send a best-effort non-blocking Redis signal so import workers wake up immediately."""
        if self.redis is None:
            return
        try:
            await self.redis.publish(IMPORT_WAKEUP_CHANNEL, "1")
        except RedisError as exc:
            logger.warning("Failed to publish CSV import wakeup signal: %s", exc)

    @staticmethod
    def _sanitize_file_name(raw_name: str | None) -> str:
        base_name = os.path.basename((raw_name or "").strip())
        if not base_name:
            return "import.csv"
        return base_name[:255]

    @staticmethod
    def _validate_upload_metadata(file: UploadFile, safe_name: str) -> None:
        content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
        has_csv_ext = safe_name.lower().endswith(".csv")
        if not has_csv_ext and content_type not in {"text/csv", "application/csv"}:
            raise BadRequestException(
                message="Only CSV files (.csv) are supported for bulk expense imports",
                code="INVALID_CSV_FILE",
            )
        if content_type and content_type not in ALLOWED_CSV_CONTENT_TYPES:
            raise BadRequestException(
                message=f"Unsupported file content type '{content_type}' for CSV import",
                code="INVALID_CSV_FILE",
            )

    @staticmethod
    def _resolve_confined_path(job_id: uuid.UUID) -> Path:
        base_dir = Path(settings.CSV_UPLOAD_TMP_DIR).resolve()
        target_path = (base_dir / f"{job_id}.csv").resolve()
        if not str(target_path).startswith(str(base_dir) + os.sep):
            raise BadRequestException(
                message="Invalid upload destination path",
                code="INVALID_UPLOAD_PATH",
            )
        return target_path

    async def enqueue_csv_import(
        self,
        *,
        user: User,
        file: UploadFile,
    ) -> ImportJob:
        """Stream an uploaded CSV to disk, compute SHA-256, deduplicate, and queue an ImportJob."""
        safe_name = self._sanitize_file_name(file.filename)
        self._validate_upload_metadata(file, safe_name)

        job_id = uuid.uuid4()
        base_dir = Path(settings.CSV_UPLOAD_TMP_DIR).resolve()
        await asyncio.to_thread(base_dir.mkdir, parents=True, exist_ok=True)
        dest_path = self._resolve_confined_path(job_id)

        hasher = hashlib.sha256()
        total_bytes = 0

        try:
            async with aiofiles.open(dest_path, mode="wb") as out_file:
                while True:
                    chunk = await file.read(UPLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_CSV_UPLOAD_BYTES:
                        raise BadRequestException(
                            message=f"CSV file exceeds maximum allowed size of {MAX_CSV_UPLOAD_BYTES // (1024 * 1024)}MB",
                            code="CSV_FILE_TOO_LARGE",
                        )
                    hasher.update(chunk)
                    await out_file.write(chunk)
        except Exception:
            await _safe_unlink(dest_path)
            raise

        if total_bytes == 0:
            await _safe_unlink(dest_path)
            raise BadRequestException(
                message="Uploaded CSV file is empty",
                code="EMPTY_CSV_FILE",
            )

        file_hash = hasher.hexdigest()

        insert_stmt = (
            pg_insert(ImportJob)
            .values(
                id=job_id,
                user_id=user.id,
                file_name=safe_name,
                file_hash=file_hash,
                file_path=str(dest_path),
                status="PENDING",
            )
            .on_conflict_do_nothing(index_elements=["user_id", "file_hash"])
            .returning(ImportJob)
        )
        result = await self.session.execute(insert_stmt)
        job = result.scalar_one_or_none()
        if job is None:
            await _safe_unlink(dest_path)
            raise ConflictException(
                message="This CSV file has already been uploaded",
                code="DUPLICATE_IMPORT_FILE",
            )

        await self.session.commit()
        await self._notify_import_wakeup()
        return job

    async def get_job_status(
        self,
        *,
        user: User,
        job_id: uuid.UUID,
    ) -> ImportJob:
        """Fetch an ImportJob owned by `user`, or raise 404."""
        stmt = select(ImportJob).where(
            ImportJob.id == job_id,
            ImportJob.user_id == user.id,
        )
        result = await self.session.execute(stmt)
        job = result.scalar_one_or_none()
        if job is None:
            raise NotFoundException(
                message="Import job not found",
                code="IMPORT_JOB_NOT_FOUND",
            )
        return job
