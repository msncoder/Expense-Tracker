"""Streaming bulk CSV import, duplicate file rejection, row errors, and COPY batch tests."""

from decimal import Decimal
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.workers.csv_worker import process_next_import_job


@pytest.mark.asyncio
async def test_csv_import_valid_invalid_rows_and_duplicate_rejection(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Mandatory Test #9: Streaming CSV import records row errors, inserts valid rows, and rejects duplicates."""
    user = await create_auth_user(base_currency="USD")
    cat_food = (
        await client.post(
            "/api/v1/categories",
            headers=user["headers"],
            json={"name": "Food", "monthly_budget": "1000.00"},
        )
    ).json()

    csv_content = (
        "category,amount,currency,spent_on,description\n"
        "Food,25.50,USD,2026-10-01,Lunch\n"
        f"{cat_food['name']},30.00,eur,2026-10-02,Dinner\n"
        "Food,-10.00,USD,2026-10-03,Negative amount\n"
        "UnknownCat,12.00,USD,2026-10-04,Bad category\n"
        "Food,15.00,US,2026-10-05,Invalid currency\n"
        "Food,15.00,USD,2026-13-40,Invalid date\n"
    ).encode("utf-8")

    upload_resp = await client.post(
        "/api/v1/expenses/import",
        headers=user["headers"],
        files={"file": ("october_expenses.csv", csv_content, "text/csv")},
    )
    assert upload_resp.status_code == 202, upload_resp.text
    accepted = upload_resp.json()
    job_id = accepted["job_id"]
    assert accepted["status"] == "PENDING"

    # Re-uploading identical bytes must fail cleanly with 409 Conflict
    dup_resp = await client.post(
        "/api/v1/expenses/import",
        headers=user["headers"],
        files={"file": ("october_copy.csv", csv_content, "text/csv")},
    )
    assert dup_resp.status_code == 409
    assert dup_resp.json()["error"]["code"] == "DUPLICATE_IMPORT_FILE"

    # Run streaming CSV worker synchronously on the pending job
    worked = await process_next_import_job(db_session)
    assert worked is True

    status_resp = await client.get(f"/api/v1/imports/{job_id}", headers=user["headers"])
    assert status_resp.status_code == 200, status_resp.text
    job_status = status_resp.json()
    assert job_status["status"] == "COMPLETED"
    assert job_status["rows_done"] == 2
    assert job_status["rows_failed"] == 4
    assert [err["row"] for err in job_status["errors"]] == [4, 5, 6, 7]

    expenses_resp = await client.get("/api/v1/expenses", headers=user["headers"])
    assert expenses_resp.status_code == 200
    items = expenses_resp.json()["items"]
    assert len(items) == 2
    assert {Decimal(item["amount"]) for item in items} == {Decimal("25.50"), Decimal("30.00")}


@pytest.mark.asyncio
async def test_csv_import_multi_batch_copy_and_isolation(
    client: AsyncClient,
    db_session: AsyncSession,
    create_auth_user,
) -> None:
    """Chunked CSV streaming handles multiple COPY batches and isolates job status per user."""
    user_a = await create_auth_user(base_currency="USD")
    user_b = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user_a["headers"], json={"name": "BatchCat"})
    ).json()

    lines = ["category_id,amount,currency,spent_on,description"]
    for idx in range(250):
        lines.append(f"{cat['id']},1.25,USD,2026-10-10,Row {idx}")
    payload = ("\n".join(lines) + "\n").encode("utf-8")

    resp = await client.post(
        "/api/v1/expenses/import",
        headers=user_a["headers"],
        files={"file": ("batch_250.csv", payload, "text/csv")},
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]

    # User B cannot view User A's import job
    foreign_status = await client.get(f"/api/v1/imports/{job_id}", headers=user_b["headers"])
    assert foreign_status.status_code == 404

    worked = await process_next_import_job(db_session, batch_size=100)
    assert worked is True

    done_status = (await client.get(f"/api/v1/imports/{job_id}", headers=user_a["headers"])).json()
    assert done_status["status"] == "COMPLETED"
    assert done_status["rows_done"] == 250
    assert done_status["rows_failed"] == 0


@pytest.mark.asyncio
async def test_csv_import_rejects_empty_and_invalid_files(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Empty files or non-CSV uploads return 400 and unknown job_id returns 404."""
    user = await create_auth_user()

    empty = await client.post(
        "/api/v1/expenses/import",
        headers=user["headers"],
        files={"file": ("empty.csv", b"", "text/csv")},
    )
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "EMPTY_CSV_FILE"

    bad_ext = await client.post(
        "/api/v1/expenses/import",
        headers=user["headers"],
        files={"file": ("malware.exe", b"MZ\x90\x00", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400
    assert bad_ext.json()["error"]["code"] == "INVALID_CSV_FILE"

    missing_job = await client.get(f"/api/v1/imports/{uuid.uuid4()}", headers=user["headers"])
    assert missing_job.status_code == 404
