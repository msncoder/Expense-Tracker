# Ahya Expense Tracker API

Production-oriented, fully async multi-currency Expense Tracker API built with FastAPI, PostgreSQL, Redis, SQLAlchemy 2.0, Alembic, and S3-compatible storage.

## 1. Project Overview

The API allows an authenticated user to:

- register and sign in;
- maintain categories and monthly budgets;
- create, filter, list, update, and delete expenses;
- track spending in multiple currencies;
- generate a monthly report in the user's base currency;
- retry expense creation safely using an idempotency key;
- receive 80% and 100% budget alerts through transactional outbox events;
- import up to 100,000 CSV rows through a background worker;
- upload and verify JPG, PNG, or PDF receipts through pre-signed S3 URLs.

### Backend Architecture

- **API:** FastAPI with `/api/v1` routing
- **Database:** Async SQLAlchemy 2.0 with asyncpg and PostgreSQL
- **Validation:** Pydantic v2
- **Authentication:** Argon2 password hashing and signed JWT access tokens
- **Refresh sessions:** opaque refresh tokens stored by SHA-256 hash
- **Redis:** login rate limiting, idempotency locking, and worker wakeup
- **Background processing:** unified asyncio workers for outbox, CSV imports, and receipt cleanup
- **Object storage:** aioboto3 with AWS S3, MinIO, or LocalStack
- **Migrations:** Alembic
- **Tests:** pytest, pytest-asyncio, httpx AsyncClient, real PostgreSQL, Redis, and Moto S3

### Technology Stack

| Area | Technology |
|---|---|
| Language | Python 3.11+ |
| API | FastAPI, Uvicorn |
| Validation | Pydantic v2 |
| Database | PostgreSQL 16 |
| ORM | Async SQLAlchemy 2.0 |
| PostgreSQL driver | asyncpg |
| Migrations | Alembic |
| Cache/coordination | Redis 7 |
| Password hashing | Argon2 |
| Storage | AWS S3 / MinIO / LocalStack, aioboto3 |
| Testing | pytest, pytest-cov, HTTPX, Moto |
| Containers | Docker and Docker Compose |

## 2. Project Structure

```text
app/
  api/v1/endpoints/       HTTP route definitions
  core/                   Settings, security, Redis, logging, exceptions
  db/models/              SQLAlchemy ORM models
  db/session.py           Async engine and session dependency
  repositories/           Database query and mutation classes
  schemas/                Pydantic request and response models
  services/               Business logic
  utils/                  Currency, cursor, and validation helpers
  workers/                Outbox, CSV import, and receipt cleanup workers
alembic/
  versions/               Database migrations and exchange-rate seed
tests/                    Async HTTP and service integration tests
postman/                  Importable Postman collection
documents/                Assessment PDF supplied for this project
```

Important implementation files:

- `app/main.py` — application lifespan, middleware, and router registration
- `app/api/deps.py` — bearer authentication and dependency injection
- `app/core/exceptions.py` — unified error response handlers
- `app/services/expense_service.py` — expense CRUD and concurrency logic
- `app/services/report_service.py` — single-query monthly report
- `app/services/idempotency_service.py` — idempotency claims and replay
- `app/services/budget_service.py` — outbox emission and notifications
- `app/workers/csv_worker.py` — streaming CSV `COPY` worker
- `app/services/receipt_service.py` — all S3 receipt storage logic

## 3. Local Installation and Setup

### Python environment

Use Python 3.11 or newer.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Environment configuration

Copy `.env.example` to `.env` and replace development placeholders for local and production use:

```bash
cp .env.example .env
```

Do not commit `.env` or real credentials. The repository `.gitignore` excludes `.env` and `.env.*` except `.env.example`.

Important variables:

- `DATABASE_URL`
- `TEST_DATABASE_URL`
- `REDIS_URL`
- `TEST_REDIS_URL`
- `JWT_SECRET_KEY`
- `ACCESS_TOKEN_EXPIRE_MINUTES`
- `REFRESH_TOKEN_EXPIRE_DAYS`
- `S3_ENDPOINT_URL`
- `S3_BUCKET_NAME`
- `S3_REGION`
- `AWS_ACCESS_KEY_ID`
- `AWS_SECRET_ACCESS_KEY`
- `RECEIPT_MAX_SIZE_BYTES`
- `CSV_UPLOAD_TMP_DIR`

For AWS, use an IAM role and Secrets Manager or SSM rather than access keys.

### PostgreSQL

Create the application and test databases:

```sql
CREATE DATABASE expense_tracker;
CREATE DATABASE expense_tracker_test;
```

The default local PostgreSQL URL is:

```text
postgresql+asyncpg://postgres:postgres@localhost:5432/expense_tracker
```

### Redis

The default Redis URL is `redis://localhost:6379/0`. Redis DB `1` is used by tests.

### Docker Compose

The supported local stack starts PostgreSQL, Redis, MinIO, the API, and workers:

```bash
docker compose up --build
```

API URL:

```text
http://localhost:8000/api/v1
```

Swagger UI: `http://localhost:8000/docs`

ReDoc: `http://localhost:8000/redoc`

### Run API directly

After PostgreSQL and Redis are running:

```bash
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Run all background workers:

```bash
python -m app.workers.main
```

## 4. Database and Migrations

Alembic is configured in `alembic.ini` and `alembic/env.py`. The active database URL comes from `DATABASE_URL`.

Apply all migrations:

```bash
alembic upgrade head
```

Check current migration revision:

```bash
alembic current
```

View migration history:

```bash
alembic history --verbose
```

Generate a migration after ORM model changes:

```bash
alembic revision --autogenerate -m "describe schema change"
```

Review the generated file before applying it.

Roll back one revision:

```bash
alembic downgrade -1
```

Roll back to a specific revision:

```bash
alembic downgrade <revision_id>
```

Downgrade all migrations:

```bash
alembic downgrade base
```

The initial migration creates application tables and indexes. The second migration seeds PKR, AED, USD, EUR, and GBP exchange rates for 90 days.

## 5. API Documentation

- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- OpenAPI JSON: `http://localhost:8000/api/v1/openapi.json`
- API base URL: `http://localhost:8000/api/v1`
- Postman collection: `postman/collection.json`

### Implemented Endpoints

| Folder | Method | Actual Path |
|---|---|---|
| Health | GET | `/health` |
| Auth | POST | `/auth/register` |
| Auth | POST | `/auth/login` |
| Auth | POST | `/auth/refresh` |
| Auth | POST | `/auth/logout` |
| Categories | POST | `/categories` |
| Categories | GET | `/categories` |
| Expenses | POST | `/expenses/import` |
| Expenses | POST | `/expenses` |
| Expenses | GET | `/expenses` |
| Expenses | GET | `/expenses/{expense_id}` |
| Expenses | PATCH | `/expenses/{expense_id}` |
| Expenses | DELETE | `/expenses/{expense_id}` |
| Receipts | POST | `/expenses/{expense_id}/receipt` |
| Receipts | POST | `/expenses/{expense_id}/receipt/confirm` |
| Receipts | GET | `/expenses/{expense_id}/receipt` |
| Reports | GET | `/reports/monthly?year=YYYY&month=MM` |
| Notifications | GET | `/notifications?limit=50` |
| Imports | GET | `/imports/{job_id}` |

Protected endpoints require `Authorization: Bearer <access_token>`.

The implemented receipt upload route is currently `POST /expenses/{expense_id}/receipt`. The PDF required name is `POST /expenses/{expense_id}/receipt/upload-url`; this route name was not implemented exactly and remains a code fix.

## 6. Testing

Run the complete suite:

```bash
pytest
```

The configured pytest command includes application coverage:

```bash
pytest --cov=app --cov-report=term-missing --cov-fail-under=85
```

Run a single file:

```bash
pytest tests/test_auth.py -v
```

Run one test:

```bash
pytest tests/test_auth.py::test_refresh_token_rotation_and_reuse_detection -v
```

Generate HTML coverage:

```bash
pytest --cov=app --cov-report=html
```

### Test Environment

- PostgreSQL test database: `TEST_DATABASE_URL`
- Redis test database: `TEST_REDIS_URL`
- Clean database state is enforced with `TRUNCATE` before tests
- S3 interactions use Moto; no real S3 is called
- Test fixtures use HTTPX `AsyncClient`

### Coverage Status

Current test coverage was not verified successfully. During this audit, `pytest -q` stopped during collection because:

- the local environment was Python 3.14.2 with pytest-asyncio 0.26.0, and fixture collection raised an internal `_arg2fixturedefs` compatibility error;
- worker modules import `setup_logging`, while the current module exports `configure_logging`.

Therefore no coverage percentage is claimed. The target remains at least 85%. Fix collection and worker startup, then rerun the suite before publishing a verified coverage number.

## 7. AWS Deployment Notes

### API and Workers

- Run API and worker roles as separate ECS services or EC2 process groups.
- Start with 2 API instances behind an Application Load Balancer for availability.
- API instances must be stateless; PostgreSQL is the source of truth and Redis is coordination-only.
- Worker instances can scale independently; PostgreSQL `SKIP LOCKED` allows safe batch claiming.
- Use health checks and restart policies. ECS desired count or EC2 Auto Scaling can replace unhealthy instances.
- Start new API task definitions during a rolling deployment.
- Run migrations as a separate short-lived ECS task or deployment step.
- Keep old and new application versions migration-compatible during each rollout.
- Use graceful shutdown for workers and SIGTERM signal handling.

### Database

- Use RDS PostgreSQL in private subnets.
- Database security group should allow TCP 5432 only from API and worker security groups.
- Do not allow public database access.
- Store `DATABASE_URL` credentials in AWS Secrets Manager or SSM Parameter Store.
- Grant ECS task IAM roles permission to read only the required secret.
- Enable backups and preferably Multi-AZ for production.

### Redis

- Use ElastiCache Redis private subnets.
- API and workers should resolve it through in-cluster DNS.
- Redis security groups should allow only API/worker ports, normally 6379.
- Failed-login Redis data is ephemeral. If Redis restarts, rate-limit counters may be lost; new security policy should decide whether to fail open or fail closed.
- Idempotency coordination uses PostgreSQL unique constraints as the durable fallback. Redis lock loss may allow a DB conflict until a winner transaction completes.
- Worker wakeups can be lost safely because workers also poll.

### S3

- Keep the receipt bucket private.
- Block public access at the account/bucket level.
- Require TLS.
- Use the ECS task role or EC2 instance profile; do not store access keys in code or environment variables.
- The pre-signed URLs are short lived.
- Store receipt keys in the database only after the object is confirmed.

### Environment Variables

- `APP_ENV=production`
- `DATABASE_URL`
- `REDIS_URL`
- `JWT_SECRET_KEY`
- `S3_BUCKET_NAME`
- `S3_REGION`
- `S3_ENDPOINT_URL` should be empty or unset for AWS S3
- `RECEIPT_MAX_SIZE_BYTES`
- `RECEIPT_DOWNLOAD_EXPIRY_SECONDS`
- `CSV_UPLOAD_TMP_DIR`
- Worker batch and polling settings

No AWS deployment was executed in this audit.

### Migrations During Zero-Downtime Release

1. Run backward-compatible Alembic migrations before new application instances are introduced.
2. Add tables/columns instead of renaming or deleting them.
3. Deploy the new application in a rolling task deployment.
4. Do not remove old columns or constraints until every old instance is drained.
5. After success, run a second cleanup migration if removal was required.
6. Run migrations only once per release, with a migration lock/external deployment job.

### S3 Least-Privilege IAM Policy

Replace `<bucket-name>` with the configured `S3_BUCKET_NAME`. This policy reflects the implemented operations:

- `PutObject` for presigned uploads
- `GetObject` for presigned downloads and server-side reads
- `HeadObject` for existence and metadata checks
- `DeleteObject` for receipt deletion

Bucket-level `GetBucketLocation` is generally needed by some AWS SDK configurations, but it can often be avoided with explicit region configuration. The policy below excludes it. Test against the target account before production use.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReceiptObjectAccess",
      "Effect": "Allow",
      "Action": [
        "s3:PutObject",
        "s3:GetObject",
        "s3:HeadObject",
        "s3:DeleteObject"
      ],
      "Resource": "arn:aws:s3:::<bucket-name>/receipts/*"
    }
  ]
}
```

The application also needs presigned URL capability with the task role. AWS IAM does not grant signing separately. Presigned operations are authorized using the signing identity's normal S3 permissions.

## 8. Five Technical Short Answers

### 1. Why use a pre-signed upload URL instead of sending the file through the API? What can go wrong with a pre-signed URL, and how is it guarded?

A pre-signed upload URL sends the large receipt object directly from the client to S3-compatible storage, so the FastAPI API does not receive the file bytes or become the bandwidth bottleneck. It also separates API traffic from object storage traffic and lets S3 enforce object upload limits. Risks include leaked URLs, expired URLs, oversized uploads, wrong MIME types, uploading into another key, and orphaned objects that are never confirmed. The implementation should enforce a short expiry, a user/expense-specific key, size and type conditions in the signed request, confirm-by-key ownership, inspect the first bytes after upload, and clean rejected or replaced objects. The current confirm flow performs existence, 5 MB, and magic-byte validation, but the actual upload route is not yet named exactly as required and must add signed size/type conditions.

### 2. How would you find and fix slow `GET /expenses` behavior at 20 million rows?

Start with `EXPLAIN (ANALYZE, BUFFERS)` on the observed filter combination and check sequential scans, actual row counts, heap hits/reads, sort time, and index usage. Use the existing `(user_id, spent_on DESC, id DESC)` composite keyset index for the default unfiltered query and add indexes aligned with frequent filters, for example `(user_id, category_id, spent_on DESC, id DESC)` and `(user_id, currency, spent_on DESC)`. Keep keyset pagination instead of offset pagination because offset skip cost grows and row insertion can shift offset results. For description search, use an indexed trigram query strategy such as PostgreSQL `pg_trgm` only after measuring it. N+1 is avoided by loading expense rows in one query and using response schemas instead of querying each expense relationship separately.

### 3. What breaks when the API runs on 3 servers behind a load balancer, and how is it made safe?

Access and refresh tokens must use a shared signing secret and shared refresh-token database state. Redis rate limiting must be centralized so failed-login counters are shared across servers. Workers must use PostgreSQL `SKIP LOCKED` and unique constraints for event-safe claiming and notification deduplication, because every server may execute jobs. File uploads should use storage keys without server-local state and confirm objects from the shared bucket. Alembic migrations must run once externally, before incompatible application code is deployed, and releases must remain backward-compatible during overlap. In this implementation, Redis coordination is shared, refresh tokens and idempotency records are durable in PostgreSQL, and outbox/notification deduplication is database-backed.

### 4. What happens if the outbox worker is down for 2 hours and 500,000 events pile up?

The API continues to write expense and outbox rows normally because worker processing is asynchronous. When the worker returns, it claims batches with `SKIP LOCKED`, not all 500,000 events at once. The current implementation uses configurable batch size and polling/backpressure delays, but 500,000 backlog should be scaled across worker instances and monitored with queue depth. Each worker should process bounded batches, yield between batches, use exponential retry, and keep database pool usage small. Duplicate or already-processed events are safe because notification inserts use a uniqueness constraint.

### 5. Where did the code choose something simple over something perfect, and why?

The outbox worker coalesces duplicate `(user_id, category_id, year_month)` events only within the current batch. A perfect implementation might maintain a separate complex scheduling/recalculation engine or real-time streaming system. Coalescing within a batch is simpler, bounded, and sufficient for this assessment because the final notification insert is protected by a database uniqueness constraint. That keeps worker crash recovery, duplicate events, and multi-worker concurrency safe without a larger distributed orchestration dependency.

## 9. AI Usage Disclosure

AI assistance was used for repository analysis and documentation generation. It was not used to claim implementation behavior beyond evidence in source code. Final source status was determined by reviewing routers, Pydantic models, services, repositories, migrations, workers, tests, and the PDF.

AI assistance did not independently execute AWS deployment or certify AWS permissions. AI assistance did not certify test coverage when test collection failed. A human developer must review, run, and explain every implementation detail before the review call.

## 10. Skipped and Remaining Work

The project is not submission-ready until these items are resolved:

1. Worker imports fail because `setup_logging` is not exported; use `configure_logging` or add a compatible wrapper.
2. The pytest suite stopped during collection in the current local environment.
3. The required receipt route `/expenses/{expense_id}/receipt/upload-url` is not implemented; the actual route is `/expenses/{expense_id}/receipt`.
4. Pre-signed uploads do not yet include signed size/type conditions.
5. Editing an expense between categories does not enqueue an outbox check for the old category.
6. Deleting an expense does not enqueue a budget recalculation event.
7. CSV jobs stuck in `PROCESSING` need recovery/reclaim logic.
8. CSV row errors are currently limited to 1,000 stored entries.
9. Category month-spend calculations should explicitly define missing exchange-rate behavior.
10. A verified coverage percentage is unavailable.
11. AWS IAM policy and deployment steps are documented but not AWS-tested.

## 11. Final Audit Report

### Audit Verification Evidence

The final audit was checked against the PDF extracted text, all FastAPI route decorators, Pydantic schemas, SQLAlchemy migrations/models, repositories, services, workers, and test source files.

Validation performed for this documentation update:

- `postman/collection.json` parsed successfully with `python -m json.tool`.
- 19 implemented route requests were counted in the collection.
- Collection variables include `base_url`, `access_token`, `refresh_token`, `user_id`, `expense_id`, `category_id`, and `job_id`.
- Receipt routes were checked against the actual router implementation and remain transparently marked as needing a PDF-route-name fix.
- `pytest -q` was executed again, but collection failed with the pytest-asyncio compatibility error and worker `setup_logging` import errors listed above.
- The coverage percentage remains unverified because a successful test run was not possible.
- No real credentials or secrets were added to README or Postman documentation.

### Mandatory Feature Status

| Area | Status | Evidence and limitation |
|---|---|---|
| Core auth | Completed | Register, login, refresh, logout, Argon2, JWT |
| Refresh reuse protection | Completed | Old-token replay revokes active family/user tokens |
| Failed-login rate limit | Implemented but Needs Fixes | Redis Lua counter exists; runtime suite not verified |
| Category CRUD/list | Completed | POST/GET only; PDF did not require update/delete |
| Expense CRUD | Completed | All PDF methods present |
| Expense ownership | Completed | Repository queries include `user_id` |
| Expense keyset pagination | Completed | `(spent_on DESC, id DESC)` tuple cursor |
| ETag/If-Match | Completed | Version SQL update and tests exist |
| Idempotency | Partially Completed | DB unique, Redis lock, replay/cache, expiry |
| Monthly report | Completed | Single SQL query, joins, group, and window function |
| Exchange-rate seed | Completed | 90-day migration and test seed |
| Budget outbox | Completed | Expense/outbox same transaction |
| Budget notifications | Completed | Worker and DB unique constraint |
| Budget edit/delete recalculation | Needs Fixes | Update/delete do not fully reverse old totals |
| CSV import | Partially Completed | Streaming COPY and status; recovery remains incomplete |
| S3 receipts | Needs Fixes | Storage logic complete but required route name differs |
| Receipt cleanup | Completed | Cleanup table and worker exist |
| Tests | Cannot Verify | Collection currently fails |
| Coverage | Cannot Verify | No verified result and no README number |
| Postman collection | Completed | 19 actual routes collected |
| README | Completed | Setup, API, AWS, answers, and audit included |

### Database and Relationships

- Core models exist for users, categories, expenses, exchange rates, refresh tokens, idempotency keys, outbox events, notifications, import jobs, and receipt cleanups.
- Category and user foreign keys, expense ownership, and unique constraints are present.
- Required indexes include expense keyset sorting, currency filtering, refresh tokens, exchange-rate fallback, notifications, and import/outbox records.
- Description search and amount-range EXPLAIN-based indexes should be added only after workload verification.

### Submission Checklist

- [x] README setup and migration instructions
- [ ] `pytest` passes and verified coverage is at least 85%
- [x] Postman collection for implemented endpoints
- [x] Deployment notes and five PDF short answers
- [x] No real secrets detected in source
- [x] README lists unfinished items and proposed work
