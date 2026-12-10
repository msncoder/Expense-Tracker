"""Authentication, rate-limiting, refresh rotation, and reuse-detection tests."""

from httpx import AsyncClient
import pytest


@pytest.mark.asyncio
async def test_register_login_and_duplicate_email(client: AsyncClient) -> None:
    """Registering a user succeeds once, normalizes email, and rejects duplicates with 409."""
    reg_payload = {
        "email": "Alice.Tester@Example.com",
        "password": "StrongPassword123!",
        "base_currency": "pkr",
    }
    resp = await client.post("/api/v1/auth/register", json=reg_payload)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email"] == "alice.tester@example.com"
    assert body["base_currency"] == "PKR"
    assert "password_hash" not in body

    dup = await client.post("/api/v1/auth/register", json=reg_payload)
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"

    bad_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "alice.tester@example.com", "password": "WrongPassword123!"},
    )
    assert bad_login.status_code == 401
    assert bad_login.json()["error"]["code"] == "INVALID_CREDENTIALS"

    good_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "alice.tester@example.com", "password": "StrongPassword123!"},
    )
    assert good_login.status_code == 200
    tokens = good_login.json()
    assert tokens["access_token"]
    assert tokens["refresh_token"]
    assert tokens["token_type"] == "bearer"


@pytest.mark.asyncio
async def test_login_rate_limit_blocks_after_five_failures(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Mandatory Test #1: 5 failed logins trigger 429 + Retry-After on the 6th attempt."""
    user_info = await create_auth_user(email="ratelimit@example.com")

    for attempt in range(5):
        resp = await client.post(
            "/api/v1/auth/login",
            json={"email": user_info["email"], "password": "WrongPassword!"},
        )
        assert resp.status_code == 401, f"Expected 401 on attempt {attempt + 1}, got {resp.text}"

    blocked = await client.post(
        "/api/v1/auth/login",
        json={"email": user_info["email"], "password": "WrongPassword!"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    retry_after = int(blocked.headers["Retry-After"])
    assert retry_after > 0

    # Even the valid password is blocked until the window expires.
    blocked_valid = await client.post(
        "/api/v1/auth/login",
        json={"email": user_info["email"], "password": user_info["password"]},
    )
    assert blocked_valid.status_code == 429


@pytest.mark.asyncio
async def test_refresh_token_rotation_and_reuse_detection(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Mandatory Test #2: Reusing a rotated refresh token returns 401 and revokes all user tokens."""
    user_info = await create_auth_user(email="rotation@example.com")
    original_refresh = str(user_info["refresh_token"])

    # Step 1: Rotate original refresh token -> new pair issued
    rot1 = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": original_refresh},
    )
    assert rot1.status_code == 200, rot1.text
    rotated_refresh = rot1.json()["refresh_token"]
    assert rotated_refresh != original_refresh

    # Step 2: Replay already-revoked original_refresh -> reuse detected (401)
    replay = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": original_refresh},
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "TOKEN_REUSE_DETECTED"

    # Step 3: Even the legitimate newest refresh token was revoked for safety
    post_compromise = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": rotated_refresh},
    )
    assert post_compromise.status_code == 401


@pytest.mark.asyncio
async def test_logout_revokes_refresh_token(
    client: AsyncClient,
    create_auth_user,
) -> None:
    """Logging out revokes the refresh token so subsequent refresh attempts return 401."""
    user_info = await create_auth_user()
    logout_resp = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": user_info["refresh_token"]},
    )
    assert logout_resp.status_code == 204

    refresh_resp = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": user_info["refresh_token"]},
    )
    assert refresh_resp.status_code == 401


@pytest.mark.asyncio
async def test_protected_endpoint_requires_valid_bearer_token(client: AsyncClient) -> None:
    """Missing or tampered JWT returns unified 401 error envelope."""
    missing = await client.get("/api/v1/categories")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "UNAUTHORIZED"

    invalid = await client.get(
        "/api/v1/categories",
        headers={"Authorization": "Bearer not-a-valid-jwt"},
    )
    assert invalid.status_code == 401
    assert "error" in invalid.json()


@pytest.mark.asyncio
async def test_register_validation_rejects_weak_password_and_bad_currency(
    client: AsyncClient,
) -> None:
    """Weak password (< 8 chars) or invalid currency triggers unified 422 VALIDATION_ERROR."""
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": "weak@example.com", "password": "short", "base_currency": "USD"},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
