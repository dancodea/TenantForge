from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from tests.factories import auth_headers, create_user, login_as


async def test_register_login_refresh_logout_cycle(client: AsyncClient) -> None:
    created = await create_user(
        client,
        email="Ada@Example.com",
        password="correct-horse-battery",
        full_name="Ada Lovelace",
    )
    assert created["email"] == "ada@example.com"
    assert created["email_verified"] is False

    tokens = await login_as(client, email="ada@example.com", password="correct-horse-battery")
    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 900

    me_resp = await client.get("/api/v1/users/me", headers=auth_headers(tokens["access_token"]))
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == "ada@example.com"
    assert me_resp.json()["full_name"] == "Ada Lovelace"

    refreshed_resp = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refreshed_resp.status_code == 200
    refreshed = refreshed_resp.json()
    assert refreshed["refresh_token"] != tokens["refresh_token"]

    logout_resp = await client.post(
        "/api/v1/auth/logout",
        headers=auth_headers(refreshed["access_token"]),
    )
    assert logout_resp.status_code == 204

    # Access token sid must be denylisted immediately in Redis
    denied_resp = await client.get(
        "/api/v1/users/me",
        headers=auth_headers(refreshed["access_token"]),
    )
    assert denied_resp.status_code == 401
    assert denied_resp.json()["error"]["code"] == "unauthenticated"

    # Refresh token from logged-out family must also fail
    post_logout_refresh = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refreshed["refresh_token"]},
    )
    assert post_logout_refresh.status_code == 401


async def test_register_duplicate_email_returns_409(client: AsyncClient) -> None:
    await create_user(client, email="dup@example.com")
    dup_resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "DUP@example.com",
            "password": "another-strong-password",
            "full_name": "Duplicate User",
        },
    )
    assert dup_resp.status_code == 409
    assert dup_resp.json()["error"]["code"] == "conflict"


async def test_login_generic_error_for_unknown_email_and_wrong_password(
    client: AsyncClient,
) -> None:
    await create_user(client, email="real@example.com")

    unknown_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "missing@example.com", "password": "correct-horse-battery-staple"},
    )
    wrong_pw_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "real@example.com", "password": "wrong-password-12345"},
    )

    assert unknown_resp.status_code == 401
    assert wrong_pw_resp.status_code == 401
    assert unknown_resp.json()["error"]["code"] == "invalid_credentials"
    assert wrong_pw_resp.json()["error"]["code"] == "invalid_credentials"
    assert unknown_resp.json()["error"]["message"] == wrong_pw_resp.json()["error"]["message"]


async def test_update_profile_name_and_email_resets_verification(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await create_user(client, email="grace@example.com", full_name="Grace Hopper")
    user = (
        await db_session.execute(select(User).where(User.email == "grace@example.com"))
    ).scalar_one()
    user.email_verified_at = datetime.now(UTC)
    await db_session.commit()

    tokens = await login_as(client, email="grace@example.com")

    patch_resp = await client.patch(
        "/api/v1/users/me",
        json={"full_name": "Admiral Grace Hopper", "email": "grace.new@example.com"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert patch_resp.status_code == 200
    body = patch_resp.json()
    assert body["full_name"] == "Admiral Grace Hopper"
    assert body["email"] == "grace.new@example.com"
    assert body["email_verified"] is False
    assert body["email_verified_at"] is None


async def test_sessions_list_revoke_and_logout_all(client: AsyncClient) -> None:
    await create_user(client, email="multi@example.com")
    session_a = await login_as(client, email="multi@example.com", user_agent="BrowserA/1.0")
    session_b = await login_as(client, email="multi@example.com", user_agent="MobileB/2.0")
    session_c = await login_as(client, email="multi@example.com", user_agent="CLIC/3.0")

    list_resp = await client.get(
        "/api/v1/users/me/sessions",
        headers=auth_headers(session_a["access_token"]),
    )
    assert list_resp.status_code == 200
    sessions = list_resp.json()["data"]
    assert len(sessions) == 3
    current_sessions = [s for s in sessions if s["is_current"]]
    other_sessions = [s for s in sessions if not s["is_current"]]
    assert len(current_sessions) == 1
    assert len(other_sessions) == 2

    # Revoke one other session (session_b or session_c)
    target_id = next(s["session_id"] for s in other_sessions if s["user_agent"] == "MobileB/2.0")
    del_resp = await client.delete(
        f"/api/v1/users/me/sessions/{target_id}",
        headers=auth_headers(session_a["access_token"]),
    )
    assert del_resp.status_code == 204

    # Session B is immediately rejected; Session A and C still work
    b_me = await client.get("/api/v1/users/me", headers=auth_headers(session_b["access_token"]))
    assert b_me.status_code == 401
    c_me = await client.get("/api/v1/users/me", headers=auth_headers(session_c["access_token"]))
    assert c_me.status_code == 200

    # Logout-all revokes all remaining sessions immediately
    logout_all_resp = await client.post(
        "/api/v1/auth/logout-all",
        headers=auth_headers(session_a["access_token"]),
    )
    assert logout_all_resp.status_code == 204

    assert (
        await client.get("/api/v1/users/me", headers=auth_headers(session_a["access_token"]))
    ).status_code == 401
    assert (
        await client.get("/api/v1/users/me", headers=auth_headers(session_c["access_token"]))
    ).status_code == 401


async def test_openapi_exposes_bearer_auth_for_swagger(client: AsyncClient) -> None:
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    schemes = response.json()["components"]["securitySchemes"]
    assert "HTTPBearer" in schemes
    assert schemes["HTTPBearer"]["type"] == "http"
    assert schemes["HTTPBearer"]["scheme"] == "bearer"
