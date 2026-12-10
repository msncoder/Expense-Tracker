"""Shared pytest fixtures for real PostgreSQL, Redis, HTTPX AsyncClient, and Moto S3 tests."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

import boto3
from botocore.exceptions import ClientError
from httpx import ASGITransport, AsyncClient
from moto import mock_aws
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.api.deps import get_receipt_storage
from app.core.config import settings
from app.core.redis import get_redis
from app.db.base import Base
import app.db.models  # noqa: F401 - register all ORM models on Base.metadata
from app.db.models.exchange_rate import ExchangeRate
from app.db.session import get_db
from app.main import app
from app.services.receipt_service import (
    UPLOAD_URL_EXPIRY_SECONDS,
    ReceiptStorageBackend,
    StoredObjectHead,
)

NON_SEED_TABLES: tuple[str, ...] = (
    "receipt_cleanups",
    "import_jobs",
    "notifications",
    "outbox_events",
    "idempotency_keys",
    "refresh_tokens",
    "expenses",
    "categories",
    "users",
)

SEED_DAYS = 90
BASE_RATES_TO_USD: dict[str, tuple[Decimal, Decimal]] = {
    "USD": (Decimal("1.00000000"), Decimal("0.00000000")),
    "AED": (Decimal("0.27229408"), Decimal("0.00000000")),
    "EUR": (Decimal("1.08500000"), Decimal("0.00150000")),
    "GBP": (Decimal("1.27000000"), Decimal("0.00180000")),
    "PKR": (Decimal("0.00359000"), Decimal("0.00000500")),
}


class MotoS3ReceiptStorage:
    """Async-safe S3 storage backend backed by Moto's in-memory S3 mock."""

    def __init__(self, bucket_name: str = settings.S3_BUCKET_NAME) -> None:
        self.bucket_name = bucket_name
        self.client = boto3.client(
            "s3",
            region_name=settings.S3_REGION,
            aws_access_key_id="test-access-key",
            aws_secret_access_key="test-secret-key",
        )
        self.should_fail_delete = False

    async def ensure_bucket(self) -> None:
        def _create() -> None:
            try:
                self.client.head_bucket(Bucket=self.bucket_name)
            except ClientError:
                self.client.create_bucket(Bucket=self.bucket_name)

        await asyncio.to_thread(_create)

    async def put_raw_bytes(
        self,
        *,
        receipt_key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        """Helper used by tests to upload raw bytes directly into the Moto S3 bucket."""
        await asyncio.to_thread(
            self.client.put_object,
            Bucket=self.bucket_name,
            Key=receipt_key,
            Body=data,
            ContentType=content_type,
        )

    async def object_exists(self, receipt_key: str) -> bool:
        def _check() -> bool:
            try:
                self.client.head_object(Bucket=self.bucket_name, Key=receipt_key)
                return True
            except ClientError:
                return False

        return await asyncio.to_thread(_check)

    async def generate_presigned_upload_url(
        self,
        *,
        receipt_key: str,
        content_type: str,
        expires_in: int = UPLOAD_URL_EXPIRY_SECONDS,
    ) -> str:
        return await asyncio.to_thread(
            self.client.generate_presigned_url,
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
        def _fetch() -> StoredObjectHead | None:
            try:
                head = self.client.head_object(Bucket=self.bucket_name, Key=receipt_key)
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                if code in {"404", "NoSuchKey", "NotFound"} or status == 404:
                    return None
                raise

            content_length = int(head.get("ContentLength", 0))
            if content_length <= 0:
                return StoredObjectHead(content_length=0, header_bytes=b"")

            range_end = max(0, min(num_bytes, content_length) - 1)
            obj = self.client.get_object(
                Bucket=self.bucket_name,
                Key=receipt_key,
                Range=f"bytes=0-{range_end}",
            )
            header_bytes = obj["Body"].read(num_bytes)
            return StoredObjectHead(
                content_length=content_length,
                header_bytes=header_bytes,
            )

        return await asyncio.to_thread(_fetch)

    async def generate_presigned_download_url(
        self,
        *,
        receipt_key: str,
        expires_in: int = settings.RECEIPT_DOWNLOAD_EXPIRY_SECONDS,
    ) -> str:
        return await asyncio.to_thread(
            self.client.generate_presigned_url,
            "get_object",
            Params={"Bucket": self.bucket_name, "Key": receipt_key},
            ExpiresIn=expires_in,
        )

    async def delete_object(self, *, receipt_key: str) -> None:
        if self.should_fail_delete:
            raise RuntimeError("Simulated S3 delete failure")
        await asyncio.to_thread(
            self.client.delete_object,
            Bucket=self.bucket_name,
            Key=receipt_key,
        )


async def seed_default_exchange_rates(session: AsyncSession) -> None:
    """Idempotently populate 90 days of Decimal exchange rates for test runs."""
    today = datetime.now(timezone.utc).date()
    rows: list[dict[str, object]] = []
    for day_offset in range(SEED_DAYS):
        valid_on = today - timedelta(days=day_offset)
        wave = Decimal((day_offset % 7) - 3)
        for currency, (base_rate, step) in BASE_RATES_TO_USD.items():
            rate = (base_rate + (wave * step)).quantize(Decimal("0.00000001"))
            rows.append(
                {
                    "currency": currency,
                    "valid_on": valid_on,
                    "rate_to_usd": rate,
                }
            )
    stmt = (
        pg_insert(ExchangeRate)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["currency", "valid_on"])
    )
    await session.execute(stmt)
    await session.commit()


@pytest.fixture(scope="session")
async def db_engine() -> AsyncGenerator[AsyncEngine, None]:
    """Create schema on real PostgreSQL once per test session and tear down on exit."""
    engine = create_async_engine(
        settings.TEST_DATABASE_URL,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=10,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with session_factory() as session:
        await seed_default_exchange_rates(session)

    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture(scope="session")
def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Provide session maker bound to the test PostgreSQL engine."""
    return async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest.fixture(autouse=True)
async def clean_database(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[None, None]:
    """Truncate transactional tables and keep exchange_rates seeded cleanly before each test."""
    table_list = ", ".join(NON_SEED_TABLES)
    async with session_factory() as session:
        await session.execute(text(f"TRUNCATE TABLE {table_list} RESTART IDENTITY CASCADE"))
        await session.commit()
    yield


@pytest.fixture
async def db_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session for direct DB assertions or worker invocations."""
    async with session_factory() as session:
        yield session


@pytest.fixture
async def redis_client() -> AsyncGenerator[Redis, None]:
    """Yield a flushed test Redis client isolated on DB 1."""
    client = Redis.from_url(
        settings.TEST_REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
    )
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


@pytest.fixture
async def moto_storage() -> AsyncGenerator[MotoS3ReceiptStorage, None]:
    """Yield a fresh in-memory Moto S3 bucket for receipt tests."""
    with mock_aws():
        storage: ReceiptStorageBackend = MotoS3ReceiptStorage()
        assert isinstance(storage, MotoS3ReceiptStorage)
        await storage.ensure_bucket()
        yield storage


@pytest.fixture
async def client(
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    moto_storage: MotoS3ReceiptStorage,
) -> AsyncGenerator[AsyncClient, None]:
    """Yield an HTTPX AsyncClient wired to the FastAPI app with test dependencies."""

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def _override_get_redis() -> AsyncGenerator[Redis, None]:
        yield redis_client

    def _override_get_receipt_storage() -> ReceiptStorageBackend:
        return moto_storage

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_redis] = _override_get_redis
    app.dependency_overrides[get_receipt_storage] = _override_get_receipt_storage

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def create_auth_user(
    client: AsyncClient,
) -> Callable[..., Awaitable[dict[str, object]]]:
    """Factory fixture registering and logging in a user, returning tokens and auth headers."""

    async def _factory(
        *,
        email: str | None = None,
        password: str = "StrongPass123!",
        full_name: str = "Test User",
        base_currency: str = "PKR",
    ) -> dict[str, object]:
        resolved_email = email or f"user-{uuid.uuid4().hex[:10]}@example.com"
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": resolved_email,
                "password": password,
                "full_name": full_name,
                "base_currency": base_currency,
            },
        )
        assert reg_resp.status_code == 201, reg_resp.text
        user_data = reg_resp.json()

        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": resolved_email, "password": password},
        )
        assert login_resp.status_code == 200, login_resp.text
        tokens = login_resp.json()
        return {
            "user": user_data,
            "email": resolved_email,
            "password": password,
            "access_token": tokens["access_token"],
            "refresh_token": tokens["refresh_token"],
            "headers": {"Authorization": f"Bearer {tokens['access_token']}"},
        }

    return _factory
