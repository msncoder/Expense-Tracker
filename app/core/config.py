"""Application configuration loaded from environment variables via Pydantic Settings."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized typed application settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "Expense Tracker API"
    APP_ENV: Literal["development", "test", "staging", "production"] = "development"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"
    LOG_LEVEL: str = "INFO"

    # PostgreSQL
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/expense_tracker"
    TEST_DATABASE_URL: str = (
        "postgresql+asyncpg://postgres:postgres@localhost:5432/expense_tracker_test"
    )
    DB_POOL_SIZE: int = Field(default=10, ge=1)
    DB_MAX_OVERFLOW: int = Field(default=20, ge=0)

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"
    TEST_REDIS_URL: str = "redis://localhost:6379/1"

    # JWT & Security
    JWT_SECRET_KEY: str = "change-me-use-a-long-random-secret-key"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, ge=1)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, ge=1)

    # Auth Rate Limiting
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS: int = Field(default=5, ge=1)
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=900, ge=1)

    # Object Storage (AWS S3 / MinIO / LocalStack)
    S3_ENDPOINT_URL: str | None = "http://localhost:9000"
    S3_BUCKET_NAME: str = "expense-receipts"
    S3_REGION: str = "us-east-1"
    AWS_ACCESS_KEY_ID: str | None = None
    AWS_SECRET_ACCESS_KEY: str | None = None
    RECEIPT_MAX_SIZE_BYTES: int = Field(default=5 * 1024 * 1024, ge=1)
    RECEIPT_DOWNLOAD_EXPIRY_SECONDS: int = Field(default=900, ge=1)

    # Idempotency & Background Workers
    IDEMPOTENCY_TTL_HOURS: int = Field(default=24, ge=1)
    CSV_IMPORT_BATCH_SIZE: int = Field(default=2000, ge=1)
    CSV_UPLOAD_TMP_DIR: str = "/tmp/expense_tracker_imports"
    OUTBOX_POLL_INTERVAL_SECONDS: float = Field(default=2.0, gt=0)
    OUTBOX_BATCH_SIZE: int = Field(default=100, ge=1)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()


settings = get_settings()
