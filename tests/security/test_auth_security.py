from httpx import AsyncClient

from tests.factories import auth_headers, create_user, login_as


async def test_refresh_token_reuse_detection_revokes_entire_family(
    client: AsyncClient,
) -> None:
    await create_user(client, email="victim@example.com")
    initial = await login_as(client, email="victim@example.com")
    refresh_1 = initial["refresh_token"]

    # Legitimate rotation produces refresh_2 and access_2
    rot_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
    assert rot_resp.status_code == 200
    rotated = rot_resp.json()
    refresh_2 = rotated["refresh_token"]
    access_2 = rotated["access_token"]

    # Attacker replays already-rotated refresh_1 -> triggers reuse detection
    replay_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
    assert replay_resp.status_code == 401
    assert replay_resp.json()["error"]["code"] == "unauthenticated"

    # Both the newer refresh_2 and active access_2 in the same family must now fail
    subsequent_refresh = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_2},
    )
    assert subsequent_refresh.status_code == 401

    subsequent_me = await client.get("/api/v1/users/me", headers=auth_headers(access_2))
    assert subsequent_me.status_code == 401


async def test_login_lockout_per_email_returns_429_with_retry_after(
    client: AsyncClient,
) -> None:
    await create_user(client, email="locked@example.com")

    for _ in range(5):
        resp = await client.post(
            "/api/v1/auth/login",
            json={"email": "locked@example.com", "password": "wrong-password-123"},
        )
        assert resp.status_code == 401

    # 6th attempt must be blocked even with the correct password
    blocked = await client.post(
        "/api/v1/auth/login",
        json={"email": "locked@example.com", "password": "correct-horse-battery-staple"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert int(blocked.headers["Retry-After"]) > 0


async def test_login_lockout_per_ip_blocks_other_emails(client: AsyncClient) -> None:
    await create_user(client, email="target1@example.com")
    await create_user(client, email="target2@example.com")

    for i in range(5):
        resp = await client.post(
            "/api/v1/auth/login",
            json={"email": f"spray{i}@example.com", "password": "wrong-password-123"},
        )
        assert resp.status_code == 401

    blocked = await client.post(
        "/api/v1/auth/login",
        json={"email": "target2@example.com", "password": "correct-horse-battery-staple"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"


async def test_user_cannot_revoke_another_users_session(client: AsyncClient) -> None:
    await create_user(client, email="alice@example.com")
    await create_user(client, email="bob@example.com")

    alice_tokens = await login_as(client, email="alice@example.com")
    bob_tokens = await login_as(client, email="bob@example.com")

    bob_sessions = (
        await client.get(
            "/api/v1/users/me/sessions",
            headers=auth_headers(bob_tokens["access_token"]),
        )
    ).json()["data"]
    bob_session_id = bob_sessions[0]["session_id"]

    # Alice attempting to delete Bob's session must receive 404 (not 403)
    resp = await client.delete(
        f"/api/v1/users/me/sessions/{bob_session_id}",
        headers=auth_headers(alice_tokens["access_token"]),
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
