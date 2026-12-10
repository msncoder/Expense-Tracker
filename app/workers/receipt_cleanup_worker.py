"""Asynchronous worker retrying failed S3 receipt deletions with SKIP LOCKED and backoff."""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import signal

from sqlalchemy import asc, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import setup_logging
from app.db.models.receipt_cleanup import ReceiptCleanup
from app.db.session import AsyncSessionLocal
from app.services.receipt_service import ReceiptStorageBackend, S3ReceiptStorage

logger = logging.getLogger(__name__)

MAX_CLEANUP_ATTEMPTS = 5
MAX_CLEANUP_BACKOFF_SECONDS = 3600
DEFAULT_CLEANUP_BATCH_SIZE = 50
DEFAULT_CLEANUP_POLL_SECONDS = 10.0


def compute_cleanup_backoff_seconds(attempts: int) -> int:
    """Compute exponential backoff delay (seconds) for deferred S3 cleanup retries."""
    exponent = max(0, attempts - 1)
    return min(MAX_CLEANUP_BACKOFF_SECONDS, (2**exponent) * 10)


async def process_cleanup_batch(
    session: AsyncSession,
    *,
    storage: ReceiptStorageBackend | None = None,
    batch_size: int = DEFAULT_CLEANUP_BATCH_SIZE,
    max_attempts: int = MAX_CLEANUP_ATTEMPTS,
) -> int:
    """Claim and retry up to `batch_size` due PENDING ReceiptCleanup tasks."""
    now = datetime.now(timezone.utc)
    stmt = (
        select(ReceiptCleanup)
        .where(
            ReceiptCleanup.status == "PENDING",
            ReceiptCleanup.next_retry_at <= func.now(),
        )
        .order_by(asc(ReceiptCleanup.next_retry_at))
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    if not rows:
        return 0

    active_storage: ReceiptStorageBackend = storage or S3ReceiptStorage()
    for item in rows:
        try:
            await active_storage.delete_object(receipt_key=item.receipt_key)
            item.status = "COMPLETED"
            item.completed_at = now
            item.last_error = None
        except Exception as exc:
            item.attempts += 1
            item.last_error = str(exc)[:1000]
            if item.attempts >= max_attempts:
                item.status = "FAILED"
                logger.error(
                    "Receipt cleanup permanently failed after %d attempts for key=%s: %s",
                    item.attempts,
                    item.receipt_key,
                    exc,
                )
            else:
                delay = compute_cleanup_backoff_seconds(item.attempts)
                item.next_retry_at = now + timedelta(seconds=delay)
                logger.warning(
                    "Receipt cleanup attempt %d failed for key=%s; retrying in %ds",
                    item.attempts,
                    item.receipt_key,
                    delay,
                )

    await session.commit()
    return len(rows)


class ReceiptCleanupWorker:
    """Periodic async worker draining failed S3 receipt deletion tasks."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        storage: ReceiptStorageBackend | None = None,
        batch_size: int = DEFAULT_CLEANUP_BATCH_SIZE,
        poll_interval_seconds: float = DEFAULT_CLEANUP_POLL_SECONDS,
    ) -> None:
        self.session_factory = session_factory
        self.storage = storage
        self.batch_size = batch_size
        self.poll_interval_seconds = poll_interval_seconds

    async def run_once(self) -> int:
        """Execute one receipt cleanup batch inside its own session."""
        async with self.session_factory() as session:
            return await process_cleanup_batch(
                session,
                storage=self.storage,
                batch_size=self.batch_size,
            )

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        """Continuously process pending receipt cleanup retries until stopped."""
        logger.info(
            "ReceiptCleanupWorker started (batch_size=%d, poll_interval=%.2fs)",
            self.batch_size,
            self.poll_interval_seconds,
        )
        while not stop_event.is_set():
            try:
                processed = await self.run_once()
            except Exception:
                logger.exception("Unexpected error in ReceiptCleanupWorker loop")
                processed = 0

            if stop_event.is_set():
                break

            if processed >= self.batch_size:
                await asyncio.sleep(0.05)
            else:
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self.poll_interval_seconds,
                    )
                except TimeoutError:
                    pass

        logger.info("ReceiptCleanupWorker stopped cleanly")


async def _main() -> None:
    setup_logging()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    worker = ReceiptCleanupWorker()
    await worker.run_forever(stop_event)


if __name__ == "__main__":
    asyncio.run(_main())
