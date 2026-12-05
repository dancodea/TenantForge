from datetime import UTC, datetime, timedelta
from typing import Any

from arq import ArqRedis
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.email import ConsoleEmailProvider
from app.models.email_token import EmailToken
from app.models.user import User
from app.workers.tasks import send_email_task
from tests.factories import auth_headers, create_user, login_as


async def test_register_queues_verify_email_and_verify_consumes_token(
    client: AsyncClient,
    arq_pool: ArqRedis,
) -> None:
    await create_user(client, email="verify@example.com", full_name="Verify User")

    jobs = await arq_pool.queued_jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job.function == "send_email_task"
    assert job.kwargs["template_name"] == "verify_email"
    token = str(job.kwargs["context"]["token"])

    # Execute worker task with ConsoleEmailProvider to prove full rendering
    provider = ConsoleEmailProvider()
    await send_email_task({"email_provider": provider}, **job.kwargs)
    assert len(provider.outbox) == 1
    assert token in provider.outbox[0].text_body

    # Verify email succeeds and queues welcome email
    verify_resp = await client.post("/api/v1/auth/verify-email", json={"token": token})
    assert verify_resp.status_code == 200

    jobs_after = await arq_pool.queued_jobs()
    assert any(j.kwargs["template_name"] == "welcome" for j in jobs_after)

    # Confirm profile now shows verified
    tokens = await login_as(client, email="verify@example.com")
    me_resp = await client.get("/api/v1/users/me", headers=auth_headers(tokens["access_token"]))
    assert me_resp.status_code == 200
    assert me_resp.json()["email_verified"] is True

    # Reusing the same token fails
    reuse_resp = await client.post("/api/v1/auth/verify-email", json={"token": token})
    assert reuse_resp.status_code == 401
    assert reuse_resp.json()["error"]["code"] == "invalid_credentials"


async def test_verify_email_rejects_expired_token(
    client: AsyncClient,
    arq_pool: ArqRedis,
    db_session: AsyncSession,
) -> None:
    await create_user(client, email="expired.verify@example.com")
    jobs = await arq_pool.queued_jobs()
    token = str(jobs[-1].kwargs["context"]["token"])

    user = (
        await db_session.execute(select(User).where(User.email == "expired.verify@example.com"))
    ).scalar_one()
    email_token = (
        await db_session.execute(select(EmailToken).where(EmailToken.user_id == user.id))
    ).scalar_one()
    email_token.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    resp = await client.post("/api/v1/auth/verify-email", json={"token": token})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "token_expired"


async def test_resend_verification_invalidates_previous_token_and_rate_limits(
    client: AsyncClient,
    arq_pool: ArqRedis,
) -> None:
    await create_user(client, email="resend@example.com")
    initial_jobs = await arq_pool.queued_jobs()
    first_token = str(initial_jobs[-1].kwargs["context"]["token"])

    tokens = await login_as(client, email="resend@example.com")
    headers = auth_headers(tokens["access_token"])

    for _ in range(3):
        resend_resp = await client.post("/api/v1/auth/resend-verification", headers=headers)
        assert resend_resp.status_code == 202

    # 4th resend in 15 min is rate limited
    limited_resp = await client.post("/api/v1/auth/resend-verification", headers=headers)
    assert limited_resp.status_code == 429
    assert limited_resp.json()["error"]["code"] == "rate_limited"
    assert int(limited_resp.headers["Retry-After"]) > 0

    all_jobs = await arq_pool.queued_jobs()
    latest_token = str(all_jobs[-1].kwargs["context"]["token"])
    assert latest_token != first_token

    # Old token was invalidated
    old_resp = await client.post("/api/v1/auth/verify-email", json={"token": first_token})
    assert old_resp.status_code == 401

    # Latest token succeeds
    ok_resp = await client.post("/api/v1/auth/verify-email", json={"token": latest_token})
    assert ok_resp.status_code == 200

    # Resending after verification returns 409
    already_resp = await client.post("/api/v1/auth/resend-verification", headers=headers)
    assert already_resp.status_code == 409


async def test_forgot_password_enumeration_safety_and_reset_revokes_all_sessions(
    client: AsyncClient,
    arq_pool: ArqRedis,
) -> None:
    await create_user(client, email="resetme@example.com")
    session_1 = await login_as(client, email="resetme@example.com", user_agent="Device1")
    session_2 = await login_as(client, email="resetme@example.com", user_agent="Device2")

    unknown_resp = await client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "nobody@example.com"},
    )
    known_resp = await client.post(
        "/api/v1/auth/forgot-password",
        json={"email": "resetme@example.com"},
    )

    assert unknown_resp.status_code == 202
    assert known_resp.status_code == 202
    assert unknown_resp.json() == known_resp.json()

    reset_jobs = [
        j for j in await arq_pool.queued_jobs() if j.kwargs["template_name"] == "password_reset"
    ]
    assert len(reset_jobs) == 1
    assert reset_jobs[0].kwargs["to_email"] == "resetme@example.com"
    reset_token = str(reset_jobs[0].kwargs["context"]["token"])

    reset_resp = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": reset_token, "new_password": "brand-new-strong-password"},
    )
    assert reset_resp.status_code == 200

    # Used reset token cannot be replayed
    replay_resp = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": reset_token, "new_password": "another-strong-password"},
    )
    assert replay_resp.status_code == 401

    # All existing sessions (access and refresh tokens) are revoked immediately
    assert (
        await client.get("/api/v1/users/me", headers=auth_headers(session_1["access_token"]))
    ).status_code == 401
    assert (
        await client.get("/api/v1/users/me", headers=auth_headers(session_2["access_token"]))
    ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": session_1["refresh_token"]},
        )
    ).status_code == 401

    # New password works
    new_tokens = await login_as(
        client,
        email="resetme@example.com",
        password="brand-new-strong-password",
    )
    assert new_tokens["access_token"]


async def test_reset_password_rejects_expired_token(
    client: AsyncClient,
    arq_pool: ArqRedis,
    db_session: AsyncSession,
) -> None:
    await create_user(client, email="expreset@example.com")
    await client.post("/api/v1/auth/forgot-password", json={"email": "expreset@example.com"})

    reset_jobs = [
        j for j in await arq_pool.queued_jobs() if j.kwargs["template_name"] == "password_reset"
    ]
    reset_token = str(reset_jobs[-1].kwargs["context"]["token"])

    user = (
        await db_session.execute(select(User).where(User.email == "expreset@example.com"))
    ).scalar_one()
    tok_row = (
        await db_session.execute(
            select(EmailToken).where(
                EmailToken.user_id == user.id,
                EmailToken.purpose == "reset",
            )
        )
    ).scalar_one()
    tok_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    resp = await client.post(
        "/api/v1/auth/reset-password",
        json={"token": reset_token, "new_password": "brand-new-strong-password"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "token_expired"


async def test_change_password_revokes_only_other_sessions(
    client: AsyncClient,
    arq_pool: ArqRedis,
) -> None:
    await create_user(client, email="changepw@example.com")
    current_session = await login_as(client, email="changepw@example.com", user_agent="Current")
    other_session = await login_as(client, email="changepw@example.com", user_agent="Other")

    wrong_resp = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "wrong-current-password",
            "new_password": "updated-strong-password",
        },
        headers=auth_headers(current_session["access_token"]),
    )
    assert wrong_resp.status_code == 401

    ok_resp = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "correct-horse-battery-staple",
            "new_password": "updated-strong-password",
        },
        headers=auth_headers(current_session["access_token"]),
    )
    assert ok_resp.status_code == 200

    # Current session remains active; other session is revoked immediately
    assert (
        await client.get(
            "/api/v1/users/me",
            headers=auth_headers(current_session["access_token"]),
        )
    ).status_code == 200
    assert (
        await client.get(
            "/api/v1/users/me",
            headers=auth_headers(other_session["access_token"]),
        )
    ).status_code == 401

    changed_jobs = [
        j for j in await arq_pool.queued_jobs() if j.kwargs["template_name"] == "password_changed"
    ]
    assert len(changed_jobs) == 1


async def test_email_change_queues_new_verification_email(
    client: AsyncClient,
    arq_pool: ArqRedis,
) -> None:
    await create_user(client, email="old.addr@example.com")
    tokens = await login_as(client, email="old.addr@example.com")

    patch_resp = await client.patch(
        "/api/v1/users/me",
        json={"email": "new.addr@example.com"},
        headers=auth_headers(tokens["access_token"]),
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["email_verified"] is False

    verify_jobs: list[Any] = [
        j
        for j in await arq_pool.queued_jobs()
        if j.kwargs["template_name"] == "verify_email"
        and j.kwargs["to_email"] == "new.addr@example.com"
    ]
    assert len(verify_jobs) == 1
