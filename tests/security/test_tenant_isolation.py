import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import Settings
from app.db.base import uuid7
from app.db.session import set_tenant_context
from app.models.webhook_delivery import WebhookDelivery
from app.models.webhook_endpoint import WebhookEndpoint
from app.repositories.usage_repository import UsageRepository
from app.repositories.webhook_repository import WebhookRepository
from tests.factories import auth_headers, create_org, create_verified_user, login_as

TENANT_TABLES = (
    "roles",
    "memberships",
    "subscriptions",
    "invitations",
    "projects",
    "tasks",
    "api_keys",
    "usage_daily",
    "audit_logs",
    "webhook_endpoints",
    "webhook_deliveries",
)


async def _setup_two_tenants(
    client: AsyncClient,
    db_session: AsyncSession,
) -> tuple[dict[str, str], dict[str, str], dict[str, object], dict[str, object]]:
    await create_verified_user(client, db_session, email="tenant.a@example.com")
    await create_verified_user(client, db_session, email="tenant.b@example.com")

    tokens_a = await login_as(client, email="tenant.a@example.com")
    tokens_b = await login_as(client, email="tenant.b@example.com")

    org_a = await create_org(client, tokens_a["access_token"], name="Tenant Alpha", slug="tenant-a")
    org_b = await create_org(client, tokens_b["access_token"], name="Tenant Beta", slug="tenant-b")

    # Seed an invitation, project, and task in each org for RLS checks
    assert (
        await client.post(
            f"/api/v1/organizations/{org_a['id']}/invitations",
            json={"email": "invite.a@example.com"},
            headers=auth_headers(tokens_a["access_token"]),
        )
    ).status_code == 201
    assert (
        await client.post(
            f"/api/v1/organizations/{org_b['id']}/invitations",
            json={"email": "invite.b@example.com"},
            headers=auth_headers(tokens_b["access_token"]),
        )
    ).status_code == 201

    proj_a = (
        await client.post(
            f"/api/v1/organizations/{org_a['id']}/projects",
            json={"name": "Alpha Project"},
            headers=auth_headers(tokens_a["access_token"]),
        )
    ).json()
    proj_b = (
        await client.post(
            f"/api/v1/organizations/{org_b['id']}/projects",
            json={"name": "Beta Project"},
            headers=auth_headers(tokens_b["access_token"]),
        )
    ).json()

    task_a = (
        await client.post(
            f"/api/v1/organizations/{org_a['id']}/projects/{proj_a['id']}/tasks",
            json={"title": "Alpha Task"},
            headers=auth_headers(tokens_a["access_token"]),
        )
    ).json()
    task_b = (
        await client.post(
            f"/api/v1/organizations/{org_b['id']}/projects/{proj_b['id']}/tasks",
            json={"title": "Beta Task"},
            headers=auth_headers(tokens_b["access_token"]),
        )
    ).json()

    key_a = (
        await client.post(
            f"/api/v1/organizations/{org_a['id']}/api-keys",
            json={"name": "Alpha Key", "scopes": ["projects:read", "tasks:read"]},
            headers=auth_headers(tokens_a["access_token"]),
        )
    ).json()
    key_b = (
        await client.post(
            f"/api/v1/organizations/{org_b['id']}/api-keys",
            json={"name": "Beta Key", "scopes": ["projects:read", "tasks:read"]},
            headers=auth_headers(tokens_b["access_token"]),
        )
    ).json()

    org_a["project_id"] = proj_a["id"]
    org_a["task_id"] = task_a["id"]
    org_a["api_key"] = key_a["key"]
    org_b["project_id"] = proj_b["id"]
    org_b["task_id"] = task_b["id"]
    org_b["api_key_id"] = key_b["id"]

    # Seed a usage_daily row for both organizations under their RLS contexts
    today = datetime.now(UTC).date()
    org_a_id = uuid.UUID(str(org_a["id"]))
    org_b_id = uuid.UUID(str(org_b["id"]))
    await set_tenant_context(db_session, org_a_id)
    await UsageRepository(db_session).upsert_daily_metric(
        org_id=org_a_id,
        day=today,
        metric="api_requests",
        count=3,
        api_key_id=None,
    )
    await set_tenant_context(db_session, org_b_id)
    await UsageRepository(db_session).upsert_daily_metric(
        org_id=org_b_id,
        day=today,
        metric="api_requests",
        count=5,
        api_key_id=None,
    )

    # Seed webhook_endpoints and webhook_deliveries in both orgs under RLS context
    for target_org_id, target_url in (
        (org_a_id, "https://alpha.example.com/hook"),
        (org_b_id, "https://beta.example.com/hook"),
    ):
        await set_tenant_context(db_session, target_org_id)
        wh_repo = WebhookRepository(db_session)
        ep = await wh_repo.create_endpoint(
            WebhookEndpoint(
                org_id=target_org_id,
                url=target_url,
                secret_encrypted="encrypted-placeholder",
                events=["project.created"],
                is_active=True,
            )
        )
        await wh_repo.create_delivery(
            WebhookDelivery(
                org_id=target_org_id,
                endpoint_id=ep.id,
                event_type="project.created",
                payload={"id": str(uuid7()), "type": "project.created"},
                status="pending",
            )
        )

    await db_session.execute(text("SELECT set_config('app.current_org', '', true)"))

    return tokens_a, tokens_b, org_a, org_b


async def test_api_cross_tenant_org_endpoints_return_404_not_403(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    tokens_a, _, org_a, org_b = await _setup_two_tenants(client, db_session)
    headers_a = auth_headers(tokens_a["access_token"])
    org_b_id = org_b["id"]

    # User of A requesting org B endpoints must always get 404 (never 403)
    for method, path, body in [
        ("GET", f"/api/v1/organizations/{org_b_id}", None),
        ("PATCH", f"/api/v1/organizations/{org_b_id}", {"name": "Hijacked"}),
        ("DELETE", f"/api/v1/organizations/{org_b_id}", {"slug": "tenant-b"}),
        ("GET", f"/api/v1/organizations/{org_b_id}/settings", None),
        ("PATCH", f"/api/v1/organizations/{org_b_id}/settings", {"timezone": "UTC"}),
        ("GET", f"/api/v1/organizations/{org_b_id}/roles", None),
        (
            "POST",
            f"/api/v1/organizations/{org_b_id}/roles",
            {"name": "x", "permissions": ["org:read"]},
        ),
        ("GET", f"/api/v1/organizations/{org_b_id}/members", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/invitations", None),
        ("POST", f"/api/v1/organizations/{org_b_id}/invitations", {"email": "x@example.com"}),
        ("GET", f"/api/v1/organizations/{org_b_id}/projects", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/projects/{org_b['project_id']}", None),
        ("POST", f"/api/v1/organizations/{org_b_id}/projects", {"name": "Steal"}),
        ("GET", f"/api/v1/organizations/{org_b_id}/tasks", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/tasks/{org_b['task_id']}", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/api-keys", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/api-keys/{org_b['api_key_id']}", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/usage", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/usage/daily", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/usage/by-api-key", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/limits", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/subscription", None),
        ("PUT", f"/api/v1/organizations/{org_b_id}/subscription", {"plan_code": "pro"}),
        ("POST", f"/api/v1/organizations/{org_b_id}/subscription/cancel", None),
        ("POST", f"/api/v1/organizations/{org_b_id}/subscription/resume", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/audit-logs", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/audit-logs/export", None),
        ("GET", f"/api/v1/organizations/{org_b_id}/webhooks", None),
        # Also verify org A's own path cannot access org B's project/task IDs
        ("GET", f"/api/v1/organizations/{org_a['id']}/projects/{org_b['project_id']}", None),
        ("GET", f"/api/v1/organizations/{org_a['id']}/tasks/{org_b['task_id']}", None),
        (
            "POST",
            f"/api/v1/organizations/{org_a['id']}/projects/{org_b['project_id']}/tasks",
            {"title": "Cross-tenant task"},
        ),
    ]:
        resp = await client.request(method, path, json=body, headers=headers_a)
        assert resp.status_code == 404, f"{method} {path} returned {resp.status_code}"
        assert resp.json()["error"]["code"] == "not_found"


async def test_user_a_lists_organizations_and_sees_zero_from_b(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    tokens_a, tokens_b, org_a, _ = await _setup_two_tenants(client, db_session)
    await create_org(client, tokens_b["access_token"], name="Tenant Beta 2", slug="tenant-b-2")
    await create_org(client, tokens_b["access_token"], name="Tenant Beta 3", slug="tenant-b-3")

    resp = await client.get(
        "/api/v1/users/me/organizations",
        headers=auth_headers(tokens_a["access_token"]),
    )
    assert resp.status_code == 200
    items = resp.json()["data"]
    assert len(items) == 1
    assert items[0]["org_id"] == org_a["id"]


async def test_direct_sql_as_tf_app_with_context_a_cannot_see_b_rows(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, org_a, org_b = await _setup_two_tenants(client, db_session)
    org_a_id = uuid.UUID(str(org_a["id"]))
    org_b_id = uuid.UUID(str(org_b["id"]))

    await set_tenant_context(db_session, org_a_id)

    for table in TENANT_TABLES:
        b_rows = (
            await db_session.execute(
                text(f"SELECT id FROM {table} WHERE org_id = :org_b"),
                {"org_b": org_b_id},
            )
        ).fetchall()
        assert b_rows == [], f"RLS leaked rows from {table} for org_b under context org_a"

        all_visible_orgs = (
            (await db_session.execute(text(f"SELECT DISTINCT org_id FROM {table}"))).scalars().all()
        )
        assert all_visible_orgs == [org_a_id]


async def test_direct_sql_as_tf_app_with_no_context_returns_zero_rows(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await _setup_two_tenants(client, db_session)

    # Clear any prior transaction-local setting (empty string and RESET)
    await db_session.execute(text("SELECT set_config('app.current_org', '', true)"))
    for table in TENANT_TABLES:
        rows = (await db_session.execute(text(f"SELECT id FROM {table}"))).fetchall()
        assert rows == [], f"{table} returned rows without tenant context"


async def test_insert_row_for_different_org_fails_rls_with_check(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, org_a, org_b = await _setup_two_tenants(client, db_session)
    org_a_id = uuid.UUID(str(org_a["id"]))
    org_b_id = uuid.UUID(str(org_b["id"]))

    await set_tenant_context(db_session, org_a_id)

    # Attempting to insert a role for org_b while app.current_org = org_a must fail WITH CHECK
    with pytest.raises(DBAPIError) as exc_info:
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    "INSERT INTO roles (id, org_id, name, description, permissions, is_system) "
                    "VALUES (:id, :org_id, 'injected', 'hack', ARRAY['org:read'], false)"
                ),
                {"id": uuid7(), "org_id": org_b_id},
            )
    assert "row-level security policy" in str(exc_info.value).lower()


async def test_composite_fk_prevents_cross_tenant_role_assignment(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, org_a, org_b = await _setup_two_tenants(client, db_session)
    org_a_id = uuid.UUID(str(org_a["id"]))
    org_b_id = uuid.UUID(str(org_b["id"]))

    # Read a role id from org_b under org_b context
    await set_tenant_context(db_session, org_b_id)
    org_b_role_id = (
        await db_session.execute(
            text("SELECT id FROM roles WHERE org_id = :b LIMIT 1"),
            {"b": org_b_id},
        )
    ).scalar_one()

    # Read user_b id from users (not a member of org_a yet)
    user_b_id = (
        await db_session.execute(text("SELECT id FROM users WHERE email = 'tenant.b@example.com'"))
    ).scalar_one()

    # Switch to org_a context and attempt to assign org_b's role_id to a membership in org_a
    await set_tenant_context(db_session, org_a_id)
    with pytest.raises(DBAPIError) as exc_info:
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    "INSERT INTO memberships (id, org_id, user_id, role_id, status) "
                    "VALUES (:id, :org_id, :user_id, :role_id, 'active')"
                ),
                {
                    "id": uuid7(),
                    "org_id": org_a_id,
                    "user_id": user_b_id,
                    "role_id": org_b_role_id,
                },
            )
    assert (
        "fk_memberships_org_id_role_id_roles" in str(exc_info.value)
        or "foreign key" in str(exc_info.value).lower()
    )


async def test_composite_fk_prevents_task_pointing_to_other_tenants_project(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, org_a, org_b = await _setup_two_tenants(client, db_session)
    org_a_id = uuid.UUID(str(org_a["id"]))
    org_b_project_id = uuid.UUID(str(org_b["project_id"]))

    await set_tenant_context(db_session, org_a_id)
    with pytest.raises(DBAPIError) as exc_info:
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    "INSERT INTO tasks "
                    "(id, org_id, project_id, title, description, status, priority) "
                    "VALUES (:id, :org_id, :project_id, 'Cross-tenant', '', 'todo', 'medium')"
                ),
                {
                    "id": uuid7(),
                    "org_id": org_a_id,
                    "project_id": org_b_project_id,
                },
            )
    assert (
        "fk_tasks_org_id_project_id_projects" in str(exc_info.value)
        or "foreign key" in str(exc_info.value).lower()
    )


async def test_api_key_of_org_a_rejected_on_org_b_path(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, org_a, org_b = await _setup_two_tenants(client, db_session)
    api_key_a = str(org_a["api_key"])
    org_b_id = org_b["id"]

    resp = await client.get(
        f"/api/v1/organizations/{org_b_id}/projects",
        headers={"X-API-Key": api_key_a},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "permission_denied"


async def test_audit_logs_update_and_delete_are_blocked_by_grants_and_trigger(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    _, _, org_a, _ = await _setup_two_tenants(client, db_session)
    org_a_id = uuid.UUID(str(org_a["id"]))

    await set_tenant_context(db_session, org_a_id)

    # Layer 1: tf_app is blocked by least-privilege grants and/or append-only trigger
    with pytest.raises(DBAPIError) as app_upd_exc:
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE audit_logs SET action = 'tampered' WHERE org_id = :org_id"),
                {"org_id": org_a_id},
            )
    app_upd_msg = str(app_upd_exc.value).lower()
    assert "permission denied" in app_upd_msg or "append-only" in app_upd_msg

    with pytest.raises(DBAPIError) as app_del_exc:
        async with db_session.begin_nested():
            await db_session.execute(
                text("DELETE FROM audit_logs WHERE org_id = :org_id"),
                {"org_id": org_a_id},
            )
    app_del_msg = str(app_del_exc.value).lower()
    assert "permission denied" in app_del_msg or "append-only" in app_del_msg

    # Layer 2: Even the privileged admin/migration role hits the append-only trigger
    admin_engine = create_async_engine(test_settings.admin_database_url, pool_pre_ping=True)
    try:
        async with admin_engine.connect() as conn:
            outer_tx = await conn.begin()
            admin_session = AsyncSession(
                bind=conn,
                expire_on_commit=False,
                autoflush=False,
                join_transaction_mode="create_savepoint",
            )
            try:
                row_id = uuid7()
                await admin_session.execute(
                    text(
                        "INSERT INTO audit_logs "
                        "(id, org_id, actor_type, action, resource_type, metadata) "
                        "VALUES (:id, NULL, 'system', 'trigger.test', 'system', '{}'::jsonb)"
                    ),
                    {"id": row_id},
                )
                with pytest.raises(DBAPIError) as trig_upd_exc:
                    async with admin_session.begin_nested():
                        await admin_session.execute(
                            text("UPDATE audit_logs SET action = 'tampered' WHERE id = :id"),
                            {"id": row_id},
                        )
                assert "append-only" in str(trig_upd_exc.value).lower()

                with pytest.raises(DBAPIError) as trig_del_exc:
                    async with admin_session.begin_nested():
                        await admin_session.execute(
                            text("DELETE FROM audit_logs WHERE id = :id"),
                            {"id": row_id},
                        )
                assert "append-only" in str(trig_del_exc.value).lower()
            finally:
                await admin_session.close()
                await outer_tx.rollback()
    finally:
        await admin_engine.dispose()
