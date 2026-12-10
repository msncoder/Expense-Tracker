"""Asynchronous streaming CSV bulk import worker using PostgreSQL COPY."""

import asyncio
import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import itertools
import logging
import os
from pathlib import Path
import signal
from typing import Any, IO
import uuid

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import asc, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.logging import setup_logging
from app.core.redis import close_redis, init_redis
from app.db.models.category import Category
from app.db.models.import_job import ImportJob
from app.db.session import AsyncSessionLocal
from app.services.budget_service import OUTBOX_WAKEUP_CHANNEL, BudgetService
from app.services.import_service import IMPORT_WAKEUP_CHANNEL
from app.utils.validators import normalize_currency, validate_positive_money

logger = logging.getLogger(__name__)

MAX_STORED_ROW_ERRORS = 1000
MAX_MONEY_AMOUNT = Decimal("999999999999.99")
MAX_DESCRIPTION_LENGTH = 1000
EXPENSE_COPY_COLUMNS = (
    "id",
    "user_id",
    "category_id",
    "amount",
    "currency",
    "description",
    "spent_on",
    "version",
    "created_at",
    "updated_at",
)


def _read_csv_chunk(reader: Any, chunk_size: int) -> list[list[str]]:
    """Read up to `chunk_size` CSV rows from an open csv.reader."""
    return list(itertools.islice(reader, chunk_size))


def _open_csv_stream(file_path: Path) -> tuple[IO[str], Any, list[str]]:
    """Open a UTF-8 CSV stream and return `(file_obj, csv_reader, normalized_headers)`."""
    file_obj = file_path.open("r", encoding="utf-8-sig", newline="")
    try:
        reader = csv.reader(file_obj)
        raw_header = next(reader, None)
        if not raw_header:
            raise ValueError("CSV file is empty or missing a header row")
        headers = [col.strip().lower() for col in raw_header]
        return file_obj, reader, headers
    except Exception:
        file_obj.close()
        raise


def _build_header_index(headers: list[str]) -> dict[str, int]:
    """Validate required CSV headers and map canonical field names to column indices."""
    col_map: dict[str, int] = {}
    for idx, name in enumerate(headers):
        if name and name not in col_map:
            col_map[name] = idx

    resolved: dict[str, int] = {}

    # Category column: support category_id (UUID) or category / category_name
    if "category_id" in col_map:
        resolved["category_id"] = col_map["category_id"]
    if "category" in col_map:
        resolved["category_name"] = col_map["category"]
    elif "category_name" in col_map:
        resolved["category_name"] = col_map["category_name"]

    if "category_id" not in resolved and "category_name" not in resolved:
        raise ValueError("Missing required column: 'category_id' or 'category'/'category_name'")

    for required_col in ("amount", "currency"):
        if required_col not in col_map:
            raise ValueError(f"Missing required column: '{required_col}'")
        resolved[required_col] = col_map[required_col]

    if "spent_on" in col_map:
        resolved["spent_on"] = col_map["spent_on"]
    elif "date" in col_map:
        resolved["spent_on"] = col_map["date"]
    else:
        raise ValueError("Missing required column: 'spent_on' (or 'date')")

    if "description" in col_map:
        resolved["description"] = col_map["description"]

    return resolved


def _parse_csv_row(
    raw_row: list[str],
    *,
    header_idx: dict[str, int],
    user_id: uuid.UUID,
    categories_by_id: dict[uuid.UUID, Category],
    categories_by_name: dict[str, Category],
    now: datetime,
) -> tuple[tuple[Any, ...], Category, date]:
    """Validate one CSV row and return a tuple ready for asyncpg COPY."""
    if not any(cell.strip() for cell in raw_row):
        raise ValueError("Blank CSV row")

    def _cell(key: str) -> str:
        idx = header_idx.get(key)
        if idx is None or idx >= len(raw_row):
            return ""
        return raw_row[idx].strip()

    # Resolve category
    category: Category | None = None
    raw_cat_id = _cell("category_id")
    if raw_cat_id:
        try:
            parsed_cat_id = uuid.UUID(raw_cat_id)
        except ValueError as exc:
            raise ValueError(f"Invalid category_id '{raw_cat_id}'") from exc
        category = categories_by_id.get(parsed_cat_id)
        if category is None:
            raise ValueError(f"Category '{raw_cat_id}' not found for user")
    else:
        raw_cat_name = _cell("category_name")
        if not raw_cat_name:
            raise ValueError("Category is required")
        category = categories_by_name.get(raw_cat_name.lower())
        if category is None:
            raise ValueError(f"Category '{raw_cat_name}' not found for user")

    # Validate amount
    raw_amount = _cell("amount")
    if not raw_amount:
        raise ValueError("Amount is required")
    try:
        amount = Decimal(raw_amount)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal amount '{raw_amount}'") from exc
    validate_positive_money(amount)
    if amount > MAX_MONEY_AMOUNT:
        raise ValueError("Amount exceeds maximum supported precision NUMERIC(14,2)")
    amount = amount.quantize(Decimal("0.01"))

    # Validate currency
    raw_currency = _cell("currency")
    if not raw_currency:
        raise ValueError("Currency is required")
    currency = normalize_currency(raw_currency)

    # Validate date
    raw_spent_on = _cell("spent_on")
    if not raw_spent_on:
        raise ValueError("spent_on date is required")
    try:
        spent_on = date.fromisoformat(raw_spent_on)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO date '{raw_spent_on}' (expected YYYY-MM-DD)") from exc

    description = _cell("description")[:MAX_DESCRIPTION_LENGTH]

    record = (
        uuid.uuid4(),
        user_id,
        category.id,
        amount,
        currency,
        description,
        spent_on,
        1,
        now,
        now,
    )
    return record, category, spent_on


async def _copy_expense_records(
    session: AsyncSession,
    records: list[tuple[Any, ...]],
) -> None:
    """Bulk-insert validated expense tuples using asyncpg's binary COPY protocol."""
    if not records:
        return
    sa_conn = await session.connection()
    raw_conn = await sa_conn.get_raw_connection()
    asyncpg_conn = raw_conn.driver_connection
    if asyncpg_conn is None:
        raise RuntimeError("Underlying asyncpg connection is unavailable for COPY")
    await asyncpg_conn.copy_records_to_table(
        "expenses",
        records=records,
        columns=EXPENSE_COPY_COLUMNS,
    )


async def _safe_remove_file(path: Path) -> None:
    try:
        await asyncio.to_thread(path.unlink, missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete processed CSV file %s: %s", path, exc)


async def process_next_import_job(
    session: AsyncSession,
    *,
    batch_size: int | None = None,
    redis_client: Redis | None = None,
) -> bool:
    """Claim and stream-process one PENDING ImportJob.

    Returns True if a job was claimed and handled, False if none were pending.
    """
    claim_stmt = (
        select(ImportJob)
        .where(ImportJob.status == "PENDING")
        .order_by(asc(ImportJob.created_at))
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = (await session.execute(claim_stmt)).scalar_one_or_none()
    if job is None:
        return False

    job.status = "PROCESSING"
    await session.commit()

    chunk_size = batch_size or settings.CSV_IMPORT_BATCH_SIZE
    base_dir = Path(settings.CSV_UPLOAD_TMP_DIR).resolve()
    file_path = Path(job.file_path).resolve()

    if not str(file_path).startswith(str(base_dir) + os.sep) or not file_path.exists():
        job.status = "FAILED"
        job.error_message = "Import CSV file is missing or outside upload directory"
        job.completed_at = datetime.now(timezone.utc)
        await session.commit()
        return True

    # Load user's categories once for O(1) validation across 100k+ rows.
    cat_stmt = select(Category).where(Category.user_id == job.user_id)
    categories = list((await session.execute(cat_stmt)).scalars().all())
    categories_by_id = {cat.id: cat for cat in categories}
    categories_by_name = {cat.name.strip().lower(): cat for cat in categories}

    file_obj: IO[str] | None = None
    rows_done = 0
    rows_failed = 0
    stored_errors: list[dict[str, Any]] = []
    touched_budget_scopes: dict[tuple[uuid.UUID, str], date] = {}

    try:
        file_obj, reader, headers = await asyncio.to_thread(_open_csv_stream, file_path)
        header_idx = _build_header_index(headers)

        row_number = 1  # Row 1 is the header row; data rows start at 2
        while True:
            raw_chunk = await asyncio.to_thread(_read_csv_chunk, reader, chunk_size)
            if not raw_chunk:
                break

            now = datetime.now(timezone.utc)
            batch_records: list[tuple[Any, ...]] = []

            for raw_row in raw_chunk:
                row_number += 1
                try:
                    record, category, spent_on = _parse_csv_row(
                        raw_row,
                        header_idx=header_idx,
                        user_id=job.user_id,
                        categories_by_id=categories_by_id,
                        categories_by_name=categories_by_name,
                        now=now,
                    )
                    batch_records.append(record)
                    if category.monthly_budget is not None and category.monthly_budget > 0:
                        scope_key = (category.id, spent_on.strftime("%Y-%m"))
                        touched_budget_scopes.setdefault(scope_key, spent_on)
                except ValueError as exc:
                    rows_failed += 1
                    if len(stored_errors) < MAX_STORED_ROW_ERRORS:
                        stored_errors.append({"row": row_number, "error": str(exc)})

            if batch_records:
                await _copy_expense_records(session, batch_records)
                rows_done += len(batch_records)

            job.rows_done = rows_done
            job.rows_failed = rows_failed
            job.errors = list(stored_errors)
            await session.commit()

        # Enqueue one BUDGET_CHECK per touched (category_id, year_month)
        if touched_budget_scopes:
            budget_service = BudgetService(session)
            for (cat_id, _ym), sample_date in touched_budget_scopes.items():
                budget_service.enqueue_budget_check(
                    user_id=job.user_id,
                    category_id=cat_id,
                    spent_on=sample_date,
                )

        job.status = "COMPLETED"
        job.rows_done = rows_done
        job.rows_failed = rows_failed
        job.errors = list(stored_errors)
        job.completed_at = datetime.now(timezone.utc)
        await session.commit()
        if touched_budget_scopes and redis_client is not None:
            try:
                await redis_client.publish(OUTBOX_WAKEUP_CHANNEL, "1")
            except RedisError as exc:
                logger.warning("Failed to publish outbox wakeup after CSV import: %s", exc)
        logger.info(
            "CSV import job %s completed (rows_done=%d, rows_failed=%d)",
            job.id,
            rows_done,
            rows_failed,
        )
    except Exception as exc:
        await session.rollback()
        logger.exception("CSV import job %s failed", job.id)
        failed_job = await session.get(ImportJob, job.id)
        if failed_job is not None:
            failed_job.status = "FAILED"
            failed_job.rows_done = rows_done
            failed_job.rows_failed = rows_failed
            failed_job.errors = list(stored_errors)
            failed_job.error_message = str(exc)[:1000]
            failed_job.completed_at = datetime.now(timezone.utc)
            await session.commit()
    finally:
        if file_obj is not None:
            await asyncio.to_thread(file_obj.close)
        await _safe_remove_file(file_path)

    return True


class CsvImportWorker:
    """Async background worker listening for bulk CSV import jobs."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        redis_client: Redis | None = None,
        batch_size: int | None = None,
        poll_interval_seconds: float | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.redis_client = redis_client
        self.batch_size = batch_size or settings.CSV_IMPORT_BATCH_SIZE
        self.poll_interval_seconds = (
            poll_interval_seconds
            if poll_interval_seconds is not None
            else settings.OUTBOX_POLL_INTERVAL_SECONDS
        )

    async def run_once(self) -> bool:
        """Process at most one pending CSV import job."""
        async with self.session_factory() as session:
            return await process_next_import_job(
                session,
                batch_size=self.batch_size,
                redis_client=self.redis_client,
            )

    async def _wait_for_wakeup_or_timeout(self, stop_event: asyncio.Event) -> None:
        if stop_event.is_set():
            return

        if self.redis_client is not None:
            pubsub = self.redis_client.pubsub()
            try:
                await pubsub.subscribe(IMPORT_WAKEUP_CHANNEL)
                deadline = asyncio.get_running_loop().time() + self.poll_interval_seconds
                while not stop_event.is_set():
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        break
                    msg = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=min(remaining, 0.5),
                    )
                    if msg is not None:
                        return
                return
            except RedisError as exc:
                logger.warning("Redis import wakeup listener unavailable, falling back to poll: %s", exc)
            finally:
                try:
                    await pubsub.unsubscribe(IMPORT_WAKEUP_CHANNEL)
                    await pubsub.aclose()
                except RedisError:
                    pass

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=self.poll_interval_seconds)
        except TimeoutError:
            pass

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        """Continuously process pending CSV import jobs until `stop_event` is set."""
        logger.info(
            "CsvImportWorker started (batch_size=%d, poll_interval=%.2fs)",
            self.batch_size,
            self.poll_interval_seconds,
        )
        while not stop_event.is_set():
            try:
                worked = await self.run_once()
            except Exception:
                logger.exception("Unexpected error in CsvImportWorker loop")
                worked = False

            if stop_event.is_set():
                break

            if worked:
                await asyncio.sleep(0.05)
            else:
                await self._wait_for_wakeup_or_timeout(stop_event)

        logger.info("CsvImportWorker stopped cleanly")


async def _main() -> None:
    setup_logging()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    redis_client: Redis | None = None
    try:
        redis_client = await init_redis()
    except Exception as exc:
        logger.warning("Starting CsvImportWorker without Redis wakeup channel: %s", exc)

    worker = CsvImportWorker(redis_client=redis_client)
    try:
        await worker.run_forever(stop_event)
    finally:
        await close_redis()


if __name__ == "__main__":
    asyncio.run(_main())
