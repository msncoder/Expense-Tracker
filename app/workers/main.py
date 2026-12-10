"""Unified async entrypoint running outbox, CSV import, and receipt cleanup workers."""

import asyncio
import logging
import signal

from redis.asyncio import Redis

from app.core.logging import setup_logging
from app.core.redis import close_redis, init_redis
from app.db.session import engine
from app.workers.csv_worker import CsvImportWorker
from app.workers.outbox_worker import OutboxWorker
from app.workers.receipt_cleanup_worker import ReceiptCleanupWorker

logger = logging.getLogger(__name__)


async def run_all_workers(stop_event: asyncio.Event | None = None) -> None:
    """Start all background workers concurrently until `stop_event` triggers shutdown."""
    active_stop = stop_event or asyncio.Event()
    redis_client: Redis | None = None
    try:
        redis_client = await init_redis()
    except Exception as exc:
        logger.warning("Workers starting without Redis wakeup channel: %s", exc)

    outbox_worker = OutboxWorker(redis_client=redis_client)
    csv_worker = CsvImportWorker(redis_client=redis_client)
    cleanup_worker = ReceiptCleanupWorker()

    try:
        await asyncio.gather(
            outbox_worker.run_forever(active_stop),
            csv_worker.run_forever(active_stop),
            cleanup_worker.run_forever(active_stop),
        )
    finally:
        await close_redis()
        await engine.dispose()


async def _main() -> None:
    setup_logging()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    logger.info("Starting Expense Tracker background worker suite")
    await run_all_workers(stop_event)
    logger.info("Expense Tracker background worker suite exited")


if __name__ == "__main__":
    asyncio.run(_main())
