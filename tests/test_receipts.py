"""S3 receipt upload URL, magic-byte confirmation, download link, and cleanup retry tests."""

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.receipt_cleanup import ReceiptCleanup
from app.workers.receipt_cleanup_worker import process_cleanup_batch
from tests.conftest import MotoS3ReceiptStorage

PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
FAKE_EXE_BYTES = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00"


@pytest.mark.asyncio
async def test_receipt_upload_confirm_download_and_delete_cleanup(
    client: AsyncClient,
    moto_storage: MotoS3ReceiptStorage,
    create_auth_user,
) -> None:
    """Mandatory Test #10: Full S3 receipt lifecycle with magic-byte confirmation and delete cleanup."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Receipts"})
    ).json()
    expense = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "42.00",
                "currency": "USD",
                "description": "Cafe receipt",
                "spent_on": "2026-10-18",
            },
        )
    ).json()

    # 1. Request pre-signed upload URL
    upload_req = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt",
        headers=user["headers"],
        json={"content_type": "image/png"},
    )
    assert upload_req.status_code == 200, upload_req.text
    upload_info = upload_req.json()
    receipt_key = upload_info["receipt_key"]
    assert receipt_key.startswith(f"receipts/{user['user']['id']}/{expense['id']}/")
    assert receipt_key.endswith(".png")
    assert upload_info["upload_url"]

    # 2. Simulate client PUT upload to Moto S3
    await moto_storage.put_raw_bytes(
        receipt_key=receipt_key,
        data=PNG_BYTES,
        content_type="image/png",
    )

    # 3. Confirm upload
    confirm_resp = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": receipt_key},
    )
    assert confirm_resp.status_code == 200, confirm_resp.text
    assert confirm_resp.json()["receipt_key"] == receipt_key

    # 4. Get 15-minute pre-signed download link
    dl_resp = await client.get(
        f"/api/v1/expenses/{expense['id']}/receipt",
        headers=user["headers"],
    )
    assert dl_resp.status_code == 200
    assert dl_resp.json()["expires_in"] == 900
    assert receipt_key in dl_resp.json()["download_url"]

    # 5. Deleting expense removes the S3 object too
    del_resp = await client.delete(
        f"/api/v1/expenses/{expense['id']}",
        headers=user["headers"],
    )
    assert del_resp.status_code == 204
    assert await moto_storage.object_exists(receipt_key) is False


@pytest.mark.asyncio
async def test_fake_exe_disguised_as_png_is_rejected_on_confirm(
    client: AsyncClient,
    moto_storage: MotoS3ReceiptStorage,
    create_auth_user,
) -> None:
    """Uploading an EXE disguised with Content-Type image/png fails magic-byte verification."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Security"})
    ).json()
    expense = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "19.00",
                "currency": "USD",
                "description": "Spoofed upload",
                "spent_on": "2026-10-18",
            },
        )
    ).json()

    upload_info = (
        await client.post(
            f"/api/v1/expenses/{expense['id']}/receipt",
            headers=user["headers"],
            json={"content_type": "image/png"},
        )
    ).json()
    receipt_key = upload_info["receipt_key"]

    # Attacker uploads Windows EXE bytes ("MZ...") claiming Content-Type image/png
    await moto_storage.put_raw_bytes(
        receipt_key=receipt_key,
        data=FAKE_EXE_BYTES,
        content_type="image/png",
    )

    confirm_resp = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": receipt_key},
    )
    assert confirm_resp.status_code == 422
    assert confirm_resp.json()["error"]["code"] == "INVALID_RECEIPT_CONTENT"

    # Invalid file was evicted from S3 and never linked to the expense
    assert await moto_storage.object_exists(receipt_key) is False
    fetched = (await client.get(f"/api/v1/expenses/{expense['id']}", headers=user["headers"])).json()
    assert fetched["receipt_key"] is None


@pytest.mark.asyncio
async def test_receipt_confirm_rejects_missing_oversized_and_invalid_keys(
    client: AsyncClient,
    moto_storage: MotoS3ReceiptStorage,
    create_auth_user,
) -> None:
    """Missing S3 objects, >5MB files, and mismatched keys are rejected on confirm."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Checks"})
    ).json()
    expense = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "55.00",
                "currency": "USD",
                "description": "Validation check",
                "spent_on": "2026-10-19",
            },
        )
    ).json()

    upload_info = (
        await client.post(
            f"/api/v1/expenses/{expense['id']}/receipt",
            headers=user["headers"],
            json={"content_type": "application/pdf"},
        )
    ).json()
    receipt_key = upload_info["receipt_key"]

    # Missing in S3 -> 404
    missing = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": receipt_key},
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "RECEIPT_NOT_UPLOADED"

    # Wrong key prefix -> 400
    bad_key = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": "receipts/wrong-user/wrong-exp/file.pdf"},
    )
    assert bad_key.status_code == 400
    assert bad_key.json()["error"]["code"] == "INVALID_RECEIPT_KEY"

    # Oversized (> 5 MB) file -> 400
    oversized_bytes = PDF_BYTES + (b"0" * settings.RECEIPT_MAX_SIZE_BYTES)
    await moto_storage.put_raw_bytes(
        receipt_key=receipt_key,
        data=oversized_bytes,
        content_type="application/pdf",
    )
    too_big = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": receipt_key},
    )
    assert too_big.status_code == 400
    assert too_big.json()["error"]["code"] == "RECEIPT_TOO_LARGE"


@pytest.mark.asyncio
async def test_failed_s3_delete_enqueues_and_retries_cleanup_worker(
    client: AsyncClient,
    db_session: AsyncSession,
    moto_storage: MotoS3ReceiptStorage,
    create_auth_user,
) -> None:
    """When immediate S3 delete fails on expense delete, ReceiptCleanup worker deletes it later."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Invoices"})
    ).json()
    expense = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "250.00",
                "currency": "USD",
                "description": "PDF invoice",
                "spent_on": "2026-10-20",
            },
        )
    ).json()

    upload_info = (
        await client.post(
            f"/api/v1/expenses/{expense['id']}/receipt",
            headers=user["headers"],
            json={"content_type": "application/pdf"},
        )
    ).json()
    receipt_key = upload_info["receipt_key"]
    await moto_storage.put_raw_bytes(
        receipt_key=receipt_key,
        data=PDF_BYTES,
        content_type="application/pdf",
    )
    confirm = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": receipt_key},
    )
    assert confirm.status_code == 200

    # Simulate transient S3 outage during expense deletion
    moto_storage.should_fail_delete = True
    del_resp = await client.delete(
        f"/api/v1/expenses/{expense['id']}",
        headers=user["headers"],
    )
    assert del_resp.status_code == 204
    assert await moto_storage.object_exists(receipt_key) is True

    pending = (await db_session.execute(select(ReceiptCleanup))).scalar_one()
    assert pending.receipt_key == receipt_key
    assert pending.status == "PENDING"

    # S3 recovers and cleanup worker finishes deletion
    moto_storage.should_fail_delete = False
    processed = await process_cleanup_batch(db_session, storage=moto_storage)
    assert processed == 1
    assert await moto_storage.object_exists(receipt_key) is False

    await db_session.refresh(pending)
    assert pending.status == "COMPLETED"


@pytest.mark.asyncio
async def test_receipt_download_404_when_unattached_and_replace_deletes_old(
    client: AsyncClient,
    moto_storage: MotoS3ReceiptStorage,
    create_auth_user,
) -> None:
    """GET /receipt returns 404 if unattached, and confirming a new key cleans up the old receipt."""
    user = await create_auth_user(base_currency="USD")
    cat = (
        await client.post("/api/v1/categories", headers=user["headers"], json={"name": "Travel"})
    ).json()
    expense = (
        await client.post(
            "/api/v1/expenses",
            headers=user["headers"],
            json={
                "category_id": cat["id"],
                "amount": "75.00",
                "currency": "USD",
                "description": "Train ticket",
                "spent_on": "2026-10-21",
            },
        )
    ).json()

    no_receipt = await client.get(f"/api/v1/expenses/{expense['id']}/receipt", headers=user["headers"])
    assert no_receipt.status_code == 404
    assert no_receipt.json()["error"]["code"] == "RECEIPT_NOT_FOUND"

    # First upload (JPEG)
    up1 = (
        await client.post(
            f"/api/v1/expenses/{expense['id']}/receipt",
            headers=user["headers"],
            json={"content_type": "image/jpeg"},
        )
    ).json()
    key1 = up1["receipt_key"]
    await moto_storage.put_raw_bytes(receipt_key=key1, data=b"\xff\xd8\xff\xe0JFIF", content_type="image/jpeg")
    await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": key1},
    )

    # Replace with PNG
    up2 = (
        await client.post(
            f"/api/v1/expenses/{expense['id']}/receipt",
            headers=user["headers"],
            json={"content_type": "image/png"},
        )
    ).json()
    key2 = up2["receipt_key"]
    await moto_storage.put_raw_bytes(receipt_key=key2, data=PNG_BYTES, content_type="image/png")
    c2 = await client.post(
        f"/api/v1/expenses/{expense['id']}/receipt/confirm",
        headers=user["headers"],
        json={"receipt_key": key2},
    )
    assert c2.status_code == 200
    assert c2.json()["receipt_key"] == key2
    assert await moto_storage.object_exists(key1) is False
    assert await moto_storage.object_exists(key2) is True


def test_magic_byte_detector_and_cleanup_backoff() -> None:
    """Unit checks for JPEG/PNG/PDF magic bytes, spoofing rejection, and backoff schedule."""
    from app.services.receipt_service import detect_receipt_mime_from_magic_bytes
    from app.workers.receipt_cleanup_worker import compute_cleanup_backoff_seconds

    assert detect_receipt_mime_from_magic_bytes(b"\xff\xd8\xff\xe1") == "image/jpeg"
    assert detect_receipt_mime_from_magic_bytes(PNG_BYTES) == "image/png"
    assert detect_receipt_mime_from_magic_bytes(PDF_BYTES) == "application/pdf"
    assert detect_receipt_mime_from_magic_bytes(FAKE_EXE_BYTES) is None

    assert compute_cleanup_backoff_seconds(1) == 10
    assert compute_cleanup_backoff_seconds(2) == 20
    assert compute_cleanup_backoff_seconds(3) == 40

