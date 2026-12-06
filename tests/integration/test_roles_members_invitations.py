from datetime import UTC, datetime, timedelta
from typing import Any

from arq import ArqRedis
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import ALL_PERMISSIONS
from app.db.session import set_tenant_context
from app.models.invitation import Invitation
from tests.factories import (
    auth_headers,
    create_org,
    create_user,
    create_verified_user,
    login_as,
)


async def _latest_invitation_token(arq_pool: ArqRedis, email: str) -> str:
    jobs = await arq_pool.queued_jobs()
    matching = [
        j
        for j in jobs
        if j.kwargs.get("template_name") == "invitation" and j.kwargs.get("to_email") == email
    ]
    assert matching, f"No invitation email job found for {email}"
    return str(matching[-1].kwargs["context"]["token"])


async def test_permissions_catalogue_and_custom_role_rules(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client: Any,
    arq_pool: ArqRedis,
) -> None:
    await create_verified_user(client, db_session, email="roles.owner@example.com")
    owner_tokens = await login_as(client, email="roles.owner@example.com")
    owner_headers = auth_headers(owner_tokens["access_token"])

    # GET /permissions
    perms_resp = await client.get("/api/v1/permissions", headers=owner_headers)
    assert perms_resp.status_code == 200
    assert len(perms_resp.json()["data"]) == len(ALL_PERMISSIONS)

    org = await create_org(client, owner_tokens["access_token"], name="Role Org", slug="role-org")
    org_id = org["id"]

    # List roles includes 4 system roles with owner having member_count=1
    roles_resp = await client.get(f"/api/v1/organizations/{org_id}/roles", headers=owner_headers)
    assert roles_resp.status_code == 200
    roles = {r["name"]: r for r in roles_resp.json()["data"]}
    assert roles["owner"]["member_count"] == 1
    assert roles["admin"]["member_count"] == 0

    # Custom role cannot contain org:delete or org:transfer
    owner_perm_resp = await client.post(
        f"/api/v1/organizations/{org_id}/roles",
        json={"name": "super-custom", "permissions": ["org:read", "org:delete"]},
        headers=owner_headers,
    )
    assert owner_perm_resp.status_code == 403

    # Create valid custom role
    custom_resp = await client.post(
        f"/api/v1/organizations/{org_id}/roles",
        json={
            "name": "billing-manager",
            "description": "Manage billing and roles",
            "permissions": ["org:read", "roles:read", "roles:manage"],
        },
        headers=owner_headers,
    )
    assert custom_resp.status_code == 201
    custom_role = custom_resp.json()
    custom_role_id = custom_role["id"]

    # Populate RBAC cache then update role -> cache must be invalidated
    await client.get(f"/api/v1/organizations/{org_id}", headers=owner_headers)
    assert [k async for k in redis_client.scan_iter(match=f"rbac:perms:{org_id}:*")]

    patch_resp = await client.patch(
        f"/api/v1/organizations/{org_id}/roles/{custom_role_id}",
        json={"permissions": ["org:read", "roles:read", "roles:manage", "projects:read"]},
        headers=owner_headers,
    )
    assert patch_resp.status_code == 200
    assert "projects:read" in patch_resp.json()["permissions"]
    assert [k async for k in redis_client.scan_iter(match=f"rbac:perms:{org_id}:*")] == []

    # System roles cannot be edited or deleted
    admin_role_id = roles["admin"]["id"]
    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/roles/{admin_role_id}",
            json={"name": "hacked"},
            headers=owner_headers,
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/roles/{admin_role_id}",
            headers=owner_headers,
        )
    ).status_code == 409

    # Invite a limited user with the custom role (does NOT hold billing:manage)
    await create_verified_user(client, db_session, email="limited@example.com")
    await client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        json={"email": "limited@example.com", "role_id": custom_role_id},
        headers=owner_headers,
    )
    inv_token = await _latest_invitation_token(arq_pool, "limited@example.com")
    limited_tokens = await login_as(client, email="limited@example.com")
    accept_resp = await client.post(
        f"/api/v1/invitations/{inv_token}/accept",
        headers=auth_headers(limited_tokens["access_token"]),
    )
    assert accept_resp.status_code == 200

    # Escalation attempt blocked: limited user holds roles:manage but NOT billing:manage
    escalation = await client.post(
        f"/api/v1/organizations/{org_id}/roles",
        json={"name": "escalated", "permissions": ["org:read", "billing:manage"]},
        headers=auth_headers(limited_tokens["access_token"]),
    )
    assert escalation.status_code == 403
    assert escalation.json()["error"]["code"] == "permission_denied"

    # Role in use cannot be deleted (409 with member_count)
    in_use_del = await client.delete(
        f"/api/v1/organizations/{org_id}/roles/{custom_role_id}",
        headers=owner_headers,
    )
    assert in_use_del.status_code == 409
    assert in_use_del.json()["error"]["details"]["member_count"] == 1

    # Remove the member, then deleting the unused custom role succeeds
    limited_user_id = (
        await client.get(
            "/api/v1/users/me",
            headers=auth_headers(limited_tokens["access_token"]),
        )
    ).json()["id"]
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/members/{limited_user_id}",
            headers=owner_headers,
        )
    ).status_code == 204
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/roles/{custom_role_id}",
            headers=owner_headers,
        )
    ).status_code == 204


async def test_invitation_full_journey_and_edge_cases(
    client: AsyncClient,
    db_session: AsyncSession,
    arq_pool: ArqRedis,
) -> None:
    await create_verified_user(client, db_session, email="inv.owner@example.com")
    owner_tokens = await login_as(client, email="inv.owner@example.com")
    owner_headers = auth_headers(owner_tokens["access_token"])

    org = await create_org(client, owner_tokens["access_token"], name="Invite Org", slug="inv-org")
    org_id = org["id"]

    roles = {
        r["name"]: r
        for r in (
            await client.get(f"/api/v1/organizations/{org_id}/roles", headers=owner_headers)
        ).json()["data"]
    }
    admin_role_id = roles["admin"]["id"]

    # Create first invitation, then re-invite same email -> old token replaced
    first_inv = await client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        json={"email": "invitee@example.com", "role_id": admin_role_id},
        headers=owner_headers,
    )
    assert first_inv.status_code == 201
    first_token = await _latest_invitation_token(arq_pool, "invitee@example.com")

    second_inv = await client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        json={"email": "invitee@example.com", "role_id": admin_role_id},
        headers=owner_headers,
    )
    assert second_inv.status_code == 201
    second_inv_id = second_inv.json()["id"]

    # Resend rotates token
    resend_resp = await client.post(
        f"/api/v1/organizations/{org_id}/invitations/{second_inv_id}/resend",
        headers=owner_headers,
    )
    assert resend_resp.status_code == 200
    latest_token = await _latest_invitation_token(arq_pool, "invitee@example.com")

    # Old token was revoked by replacement
    assert (await client.get(f"/api/v1/invitations/{first_token}")).status_code == 409

    # Public preview works for latest token
    preview = await client.get(f"/api/v1/invitations/{latest_token}")
    assert preview.status_code == 200
    assert preview.json()["org_name"] == "Invite Org"
    assert preview.json()["role_name"] == "admin"

    # Wrong email cannot accept
    await create_verified_user(client, db_session, email="wrong.person@example.com")
    wrong_tokens = await login_as(client, email="wrong.person@example.com")
    wrong_accept = await client.post(
        f"/api/v1/invitations/{latest_token}/accept",
        headers=auth_headers(wrong_tokens["access_token"]),
    )
    assert wrong_accept.status_code == 403

    # Invitee registers (unverified -> 403), verifies, sees /users/me/invitations, accepts
    await create_user(client, email="invitee@example.com", full_name="Invitee User")
    invitee_tokens = await login_as(client, email="invitee@example.com")
    invitee_headers = auth_headers(invitee_tokens["access_token"])

    assert (
        await client.post(f"/api/v1/invitations/{latest_token}/accept", headers=invitee_headers)
    ).status_code == 403

    # Verify invitee email
    verify_jobs = [
        j
        for j in await arq_pool.queued_jobs()
        if j.kwargs.get("template_name") == "verify_email"
        and j.kwargs.get("to_email") == "invitee@example.com"
    ]
    verify_token = str(verify_jobs[-1].kwargs["context"]["token"])
    assert (
        await client.post("/api/v1/auth/verify-email", json={"token": verify_token})
    ).status_code == 200

    # Check GET /users/me/invitations
    my_invs = await client.get("/api/v1/users/me/invitations", headers=invitee_headers)
    assert my_invs.status_code == 200
    assert len(my_invs.json()["data"]) == 1
    assert my_invs.json()["data"][0]["role_name"] == "admin"

    # Accept invitation
    accepted = await client.post(
        f"/api/v1/invitations/{latest_token}/accept",
        headers=invitee_headers,
    )
    assert accepted.status_code == 200
    assert accepted.json()["role_name"] == "admin"

    # Invitee now appears in members with role admin
    members_resp = await client.get(
        f"/api/v1/organizations/{org_id}/members?role=admin",
        headers=owner_headers,
    )
    assert members_resp.status_code == 200
    assert len(members_resp.json()["data"]) == 1
    assert members_resp.json()["data"][0]["email"] == "invitee@example.com"


async def test_expired_and_revoked_invitations(
    client: AsyncClient,
    db_session: AsyncSession,
    arq_pool: ArqRedis,
) -> None:
    await create_verified_user(client, db_session, email="exp.owner@example.com")
    owner_tokens = await login_as(client, email="exp.owner@example.com")
    owner_headers = auth_headers(owner_tokens["access_token"])
    org = await create_org(client, owner_tokens["access_token"], name="Exp Org", slug="exp-org")
    org_id = org["id"]

    # Create invitation and expire it in DB
    inv_resp = await client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        json={"email": "late@example.com"},
        headers=owner_headers,
    )
    inv_id = inv_resp.json()["id"]
    inv_token = await _latest_invitation_token(arq_pool, "late@example.com")

    await set_tenant_context(db_session, org_id)
    inv_row = (
        await db_session.execute(select(Invitation).where(Invitation.id == inv_id))
    ).scalar_one()
    inv_row.expires_at = datetime.now(UTC) - timedelta(hours=1)
    await db_session.commit()

    await create_verified_user(client, db_session, email="late@example.com")
    late_tokens = await login_as(client, email="late@example.com")
    expired_accept = await client.post(
        f"/api/v1/invitations/{inv_token}/accept",
        headers=auth_headers(late_tokens["access_token"]),
    )
    assert expired_accept.status_code == 401
    assert expired_accept.json()["error"]["code"] == "token_expired"

    # List invitations filtered by expired, then revoke an active invitation
    list_exp = await client.get(
        f"/api/v1/organizations/{org_id}/invitations?status=expired",
        headers=owner_headers,
    )
    assert list_exp.status_code == 200
    assert len(list_exp.json()["data"]) == 1

    inv_2 = await client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        json={"email": "cancel@example.com"},
        headers=owner_headers,
    )
    inv_2_id = inv_2.json()["id"]
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/invitations/{inv_2_id}",
            headers=owner_headers,
        )
    ).status_code == 204


async def test_member_plan_limit_pagination_role_rules_and_ownership_transfer(
    client: AsyncClient,
    db_session: AsyncSession,
    arq_pool: ArqRedis,
) -> None:
    await create_verified_user(client, db_session, email="boss@example.com", full_name="Boss")
    boss_tokens = await login_as(client, email="boss@example.com")
    boss_headers = auth_headers(boss_tokens["access_token"])
    boss_id = (await client.get("/api/v1/users/me", headers=boss_headers)).json()["id"]

    org = await create_org(client, boss_tokens["access_token"], name="Limit Org", slug="limit-org")
    org_id = org["id"]

    # Add 2 more members so Free plan reaches its 3-member limit
    member_ids: dict[str, str] = {}
    member_tokens: dict[str, str] = {}
    for idx in (1, 2):
        email = f"m{idx}@example.com"
        m = await create_verified_user(client, db_session, email=email, full_name=f"Member {idx}")
        member_ids[email] = m["id"]
        tok = await login_as(client, email=email)
        member_tokens[email] = tok["access_token"]

        await client.post(
            f"/api/v1/organizations/{org_id}/invitations",
            json={"email": email},
            headers=boss_headers,
        )
        inv_tok = await _latest_invitation_token(arq_pool, email)
        assert (
            await client.post(
                f"/api/v1/invitations/{inv_tok}/accept",
                headers=auth_headers(tok["access_token"]),
            )
        ).status_code == 200

    # 4th member invitation hits 402 plan_limit_reached
    limit_resp = await client.post(
        f"/api/v1/organizations/{org_id}/invitations",
        json={"email": "m3@example.com"},
        headers=boss_headers,
    )
    assert limit_resp.status_code == 402
    assert limit_resp.json()["error"]["code"] == "plan_limit_reached"
    assert limit_resp.json()["error"]["details"]["limit"] == "members"
    assert limit_resp.json()["error"]["details"]["max"] == 3

    # Unknown query parameter on list members returns 400
    bad_param = await client.get(
        f"/api/v1/organizations/{org_id}/members?bogus=1",
        headers=boss_headers,
    )
    assert bad_param.status_code == 400

    # Keyset pagination through 3 members with limit=2
    page1 = (
        await client.get(f"/api/v1/organizations/{org_id}/members?limit=2", headers=boss_headers)
    ).json()
    assert len(page1["data"]) == 2
    assert page1["has_more"] is True
    page2 = (
        await client.get(
            f"/api/v1/organizations/{org_id}/members?limit=2&cursor={page1['next_cursor']}",
            headers=boss_headers,
        )
    ).json()
    assert len(page2["data"]) == 1
    assert page2["has_more"] is False

    # Cannot change own role, cannot remove owner, owner cannot leave
    roles = {
        r["name"]: r["id"]
        for r in (
            await client.get(f"/api/v1/organizations/{org_id}/roles", headers=boss_headers)
        ).json()["data"]
    }
    m1_id = member_ids["m1@example.com"]
    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/members/{boss_id}",
            json={"role_id": roles["admin"]},
            headers=boss_headers,
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/members/{boss_id}",
            headers=boss_headers,
        )
    ).status_code == 409
    assert (
        await client.post(f"/api/v1/organizations/{org_id}/leave", headers=boss_headers)
    ).status_code == 409

    # Transfer ownership: wrong password -> 401, valid -> 200 & emails queued
    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/transfer-ownership",
            json={"new_owner_id": m1_id, "password": "wrong-password"},
            headers=boss_headers,
        )
    ).status_code == 401

    transfer_resp = await client.post(
        f"/api/v1/organizations/{org_id}/transfer-ownership",
        json={"new_owner_id": m1_id, "password": "correct-horse-battery-staple"},
        headers=boss_headers,
    )
    assert transfer_resp.status_code == 200
    assert transfer_resp.json()["owner_id"] == m1_id
    assert transfer_resp.json()["role"] == "admin"

    # Verify both ownership_transferred emails were queued
    transfer_jobs = [
        j
        for j in await arq_pool.queued_jobs()
        if j.kwargs.get("template_name") == "ownership_transferred"
    ]
    assert len(transfer_jobs) == 2

    # Previous owner (now admin) can leave; m2 can also leave
    assert (
        await client.post(f"/api/v1/organizations/{org_id}/leave", headers=boss_headers)
    ).status_code == 204

    # New owner cannot be removed via PATCH role change
    new_owner_headers = auth_headers(member_tokens["m1@example.com"])
    m2_headers = auth_headers(member_tokens["m2@example.com"])
    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/members/{member_ids['m2@example.com']}",
            json={"role_id": roles["admin"]},
            headers=new_owner_headers,
        )
    ).status_code == 200
    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/members/{m1_id}",
            json={"role_id": roles["member"]},
            headers=m2_headers,
        )
    ).status_code == 409
