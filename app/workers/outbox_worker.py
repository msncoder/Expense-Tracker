"""Asynchronous transactional outbox worker with SKIP LOCKED, coalescing, and backoff."""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import logging
import signal
import uuid

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import asc, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.logging import setup_logging
from app.core.redis import close_redis, init_redis
from app.db.models.outbox import OutboxEvent
from app.db.session import AsyncSessionLocal
from app.services.budget_service import (
    BUDGET_CHECK_EVENT,
    OUTBOX_WAKEUP_CHANNEL,
    BudgetService,
)

logger = logging.getLogger(__name__)

MAX_OUTBOX_ATTEMPTS = 5
MAX_BACKOFF_SECONDS = 300
DEFAULT_BACKPRESSURE_DELAY_SECONDS = 0.05


def compute_backoff_seconds(attempts: int) -> int:
    """Return capped exponential backoff delay in seconds for failed outbox retries."""
    exponent = max(0, attempts - 1)
    return min(MAX_BACKOFF_SECONDS, 2**exponent * 2)


async def process_outbox_batch(
    session: AsyncSession,
    *,
    batch_size: int | None = None,
    max_attempts: int = MAX_OUTBOX_ATTEMPTS,
) -> int:
    """Claim and process up to `batch_size` due PENDING outbox events using SKIP LOCKED.

    Returns the number of outbox rows claimed and handled in this batch.
    """
    limit = batch_size or settings.OUTBOX_BATCH_SIZE
    now = datetime.now(timezone.utc)

    stmt = (
        select(OutboxEvent)
        .where(
            OutboxEvent.status == "PENDING",
            OutboxEvent.next_retry_at <= func.now(),
        )
        .order_by(asc(OutboxEvent.next_retry_at), asc(OutboxEvent.created_at))
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(stmt)
    events = list(result.scalars().all())
    if not events:
        return 0

    budget_service = BudgetService(session)
    grouped_budget_events: dict[tuple[uuid.UUID, uuid.UUID, str], list[OutboxEvent]] = defaultdict(
        list
    )

    for event in events:
        if event.event_type != BUDGET_CHECK_EVENT:
            event.status = "FAILED"
            event.last_error = f"Unsupported event_type: {event.event_type}"
            event.attempts += 1
            continue

        try:
            payload = event.payload or {}
            user_id = uuid.UUID(str(payload["user_id"]))
            category_id = uuid.UUID(str(payload["category_id"]))
            year_month = str(payload["year_month"])
            year_str, month_str = year_month.split("-", 1)
            if (
                len(year_str) != 4
                or len(month_str) != 2
                or not year_str.isdigit()
                or not month_str.isdigit()
                or not (1 <= int(month_str) <= 12)
            ):
                raise ValueError(f"Invalid year_month: {year_month}")
        except (KeyError, TypeError, ValueError) as exc:
            event.attempts += 1
            event.last_error = f"Malformed payload: {exc}"[:1000]
            event.status = "FAILED"
            continue

        grouped_budget_events[(user_id, category_id, year_month)].append(event)

    # Coalesce duplicate (user_id, category_id, year_month) evaluations within the batch
    # so large backlogs evaluate each category-month at most once per batch.
    for (user_id, category_id, year_month), group_events in grouped_budget_events.items():
        try:
            async with session.begin_nested():
                created = await budget_service.evaluate_and_notify(
                    user_id=user_id,
                    category_id=category_id,
                    year_month=year_month,
                )
            for event in group_events:
                event.status = "PROCESSED"
                event.processed_at = now
                event.last_error = None
            if created:
                logger.info(
                    "Created %d budget alert(s) for user=%s category=%s month=%s",
                    len(created),
                    user_id,
                    category_id,
                    year_month,
                )
        except Exception as exc:
            error_msg = str(exc)[:1000]
            logger.exception(
                "Outbox evaluation failed for user=%s category=%s month=%s",
                user_id,
                category_id,
                year_month,
            )
            for event in group_events:
                event.attempts += 1
                event.last_error = error_msg
                if event.attempts >= max_attempts:
                    event.status = "FAILED"
                else:
                    delay = compute_backoff_seconds(event.attempts)
                    event.next_retry_at = now + timedelta(seconds=delay)

    await session.commit()
    return len(events)


class OutboxWorker:
    """Async outbox processor combining Redis pub/sub wakeups with polling and backpressure."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        redis_client: Redis | None = None,
        batch_size: int | None = None,
        poll_interval_seconds: float | None = None,
        backpressure_delay_seconds: float = DEFAULT_BACKPRESSURE_DELAY_SECONDS,
    ) -> None:
        self.session_factory = session_factory
        self.redis_client = redis_client
        self.batch_size = batch_size or settings.OUTBOX_BATCH_SIZE
        self.poll_interval_seconds = (
            poll_interval_seconds
            if poll_interval_seconds is not None
            else settings.OUTBOX_POLL_INTERVAL_SECONDS
        )
        self.backpressure_delay_seconds = backpressure_delay_seconds

    async def run_once(self) -> int:
        """Execute a single outbox batch in its own database session."""
        async with self.session_factory() as session:
            return await process_outbox_batch(session, batch_size=self.batch_size)

    async def _wait_for_wakeup_or_timeout(
        self,
        stop_event: asyncio.Event,
    ) -> None:
        """Wait for a Redis wakeup notification or fallback to a bounded sleep."""
        if stop_event.is_set():
            return

        if self.redis_client is not None:
            pubsub = self.redis_client.pubsub()
            try:
                await pubsub.subscribe(OUTBOX_WAKEUP_CHANNEL)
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
                logger.warning("Redis outbox wakeup listener unavailable, falling back to poll: %s", exc)
            finally:
                try:
                    await pubsub.unsubscribe(OUTBOX_WAKEUP_CHANNEL)
                    await pubsub.aclose()
                except RedisError:
                    pass

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=self.poll_interval_seconds)
        except TimeoutError:
            pass

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        """Continuously drain due outbox events until `stop_event` is set."""
        logger.info(
            "OutboxWorker started (batch_size=%d, poll_interval=%.2fs)",
            self.batch_size,
            self.poll_interval_seconds,
        )
        while not stop_event.is_set():
            try:
                processed = await self.run_once()
            except Exception:
                logger.exception("Unexpected error in OutboxWorker loop")
                processed = 0

            if stop_event.is_set():
                break

            if processed >= self.batch_size:
                # Backlog present: yield briefly for DB pool fairness, then drain next batch.
                await asyncio.sleep(self.backpressure_delay_seconds)
            else:
                await self._wait_for_wakeup_or_timeout(stop_event)

        logger.info("OutboxWorker stopped cleanly")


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
        logger.warning("Starting OutboxWorker without Redis wakeup channel: %s", exc)

    worker = OutboxWorker(redis_client=redis_client)
    try:
        await worker.run_forever(stop_event)
    finally:
        await close_redis()


if __name__ == "__main__":
    asyncio.run(_main())
