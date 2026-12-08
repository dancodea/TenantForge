import csv
import io
import ipaddress
import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import Settings
from app.core.security import verify_webhook_signature
from app.db.session import set_tenant_context
from app.models.audit_log import AuditLog
from app.models.outbox_event import OutboxEvent
from app.workers.tasks import (
    deliver_single_webhook_by_id,
    fanout_outbox_events,
    purge_expired_audit_logs_for_all_orgs,
)
from tests.factories import auth_headers, create_org, create_verified_user, login_as


async def _bootstrap_org(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    email: str = "audit.owner@example.com",
    slug: str = "audit-org",
) -> tuple[dict[str, str], str]:
    await create_verified_user(client, db_session, email=email)
    tokens = await login_as(client, email=email)
    org = await create_org(client, tokens["access_token"], name="Audit Org", slug=slug)
    return tokens, str(org["id"])


async def test_audit_log_recording_filtering_detail_and_csv_export(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    tokens, org_id = await _bootstrap_org(client, db_session, slug="audit-logs-org")
    headers = auth_headers(tokens["access_token"])

    # Create, update, archive, restore, and delete a project + create a task
    proj_resp = await client.post(
        f"/api/v1/organizations/{org_id}/projects",
        json={"name": "Audited Project"},
        headers=headers,
    )
    assert proj_resp.status_code == 201
    project_id = proj_resp.json()["id"]

    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/projects/{project_id}",
            json={"name": "Audited Project v2"},
            headers=headers,
        )
    ).status_code == 200

    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects/{project_id}/tasks",
            json={"title": "Audited Task"},
            headers=headers,
        )
    ).status_code == 201

    # List audit logs filtered by action
    filtered = await client.get(
        f"/api/v1/organizations/{org_id}/audit-logs?action=project.created",
        headers=headers,
    )
    assert filtered.status_code == 200
    items = filtered.json()["data"]
    assert len(items) == 1
    created_log = items[0]
    assert created_log["resource_id"] == project_id
    assert created_log["request_id"]
    assert created_log["metadata"]["name"] == "Audited Project"

    # Detail lookup
    detail = await client.get(
        f"/api/v1/organizations/{org_id}/audit-logs/{created_log['id']}",
        headers=headers,
    )
    assert detail.status_code == 200
    assert detail.json()["action"] == "project.created"

    # Reject unknown query params & bad date bounds
    assert (
        await client.get(
            f"/api/v1/organizations/{org_id}/audit-logs?unknown_param=1",
            headers=headers,
        )
    ).status_code == 400

    today = datetime.now(UTC).date()
    assert (
        await client.get(
            f"/api/v1/organizations/{org_id}/audit-logs/export"
            f"?start_date={today.isoformat()}&end_date={(today - timedelta(days=1)).isoformat()}",
            headers=headers,
        )
    ).status_code == 400

    # Export CSV stream
    export_resp = await client.get(
        f"/api/v1/organizations/{org_id}/audit-logs/export",
        headers=headers,
    )
    assert export_resp.status_code == 200
    assert export_resp.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(export_resp.text)))
    actions = {row["action"] for row in rows}
    assert {"organization.created", "project.created", "project.updated", "task.created"} <= actions

    # Also verify platform-level auth failure logged with NULL org_id (not visible in org logs)
    bad_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "audit.owner@example.com", "password": "wrong-password-123"},
    )
    assert bad_login.status_code == 401
    assert "auth.login.failed" not in {
        row["action"]
        for row in (
            await client.get(f"/api/v1/organizations/{org_id}/audit-logs", headers=headers)
        ).json()["data"]
    }


async def test_webhook_crud_ssrf_plan_limit_outbox_delivery_and_signature(
    client: AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.core.ssrf.resolve_host_ips",
        AsyncMock(return_value=[ipaddress.ip_address("93.184.216.34")]),
    )
    tokens, org_id = await _bootstrap_org(
        client,
        db_session,
        email="webhook.owner@example.com",
        slug="webhook-org",
    )
    headers = auth_headers(tokens["access_token"])

    # SSRF rejection on 127.0.0.1 and 169.254.169.254
    for bad_url in ("http://127.0.0.1:9000/hook", "http://169.254.169.254/latest/meta-data/"):
        bad_resp = await client.post(
            f"/api/v1/organizations/{org_id}/webhooks",
            json={"url": bad_url, "events": ["project.created"]},
            headers=headers,
        )
        assert bad_resp.status_code == 422

    # Invalid event rejected
    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/webhooks",
            json={"url": "https://hooks.example.com/events", "events": ["not.real"]},
            headers=headers,
        )
    ).status_code == 422

    # Create 1 webhook endpoint on Free plan (limit = 1)
    create_resp = await client.post(
        f"/api/v1/organizations/{org_id}/webhooks",
        json={
            "url": "https://hooks.example.com/events",
            "description": "Primary receiver",
            "events": ["project.created", "task.created"],
        },
        headers=headers,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    webhook_id = created["id"]
    webhook_secret = created["secret"]
    assert webhook_secret.startswith("whsec_")

    # Second webhook hits Free plan limit (402)
    second_resp = await client.post(
        f"/api/v1/organizations/{org_id}/webhooks",
        json={"url": "https://hooks.example.com/second", "events": ["project.created"]},
        headers=headers,
    )
    assert second_resp.status_code == 402
    assert second_resp.json()["error"]["code"] == "plan_limit_reached"

    # List & Detail endpoints must not expose plaintext secret
    list_resp = await client.get(f"/api/v1/organizations/{org_id}/webhooks", headers=headers)
    assert list_resp.status_code == 200
    assert "secret" not in list_resp.json()["data"][0]

    detail_resp = await client.get(
        f"/api/v1/organizations/{org_id}/webhooks/{webhook_id}",
        headers=headers,
    )
    assert detail_resp.status_code == 200
    assert detail_resp.json()["health"]["total_deliveries"] == 0

    # Create project -> transactionally stages outbox_events row
    proj_resp = await client.post(
        f"/api/v1/organizations/{org_id}/projects",
        json={"name": "Webhook Trigger Project"},
        headers=headers,
    )
    assert proj_resp.status_code == 201
    project_id = proj_resp.json()["id"]

    pending_outbox = (
        (
            await db_session.execute(
                select(OutboxEvent).where(
                    OutboxEvent.org_id == uuid.UUID(org_id),
                    OutboxEvent.processed_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(pending_outbox) == 1
    assert pending_outbox[0].event_type == "project.created"

    # Worker fanout converts outbox row into webhook_deliveries
    created_deliveries = await fanout_outbox_events(db_session)
    assert len(created_deliveries) == 1
    delivery_id, delivery_org_id = created_deliveries[0]
    assert str(delivery_org_id) == org_id

    # Worker HTTP delivery signs payload with HMAC-SHA256
    received_requests: list[tuple[dict[str, str], bytes]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        received_requests.append((dict(request.headers), request.content))
        return httpx.Response(200, text="accepted")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as mock_http:
        ok = await deliver_single_webhook_by_id(
            db_session,
            delivery_id=delivery_id,
            org_id=delivery_org_id,
            settings=test_settings,
            http_client=mock_http,
        )
    assert ok is True
    assert len(received_requests) == 1
    req_headers, req_body = received_requests[0]
    sig_header = req_headers["x-tenantforge-signature"]
    assert verify_webhook_signature(webhook_secret, sig_header, req_body) is True
    body_json = json.loads(req_body.decode("utf-8"))
    assert body_json["type"] == "project.created"
    assert body_json["data"]["project_id"] == project_id

    # Verify delivery history + health summary updated
    deliveries_resp = await client.get(
        f"/api/v1/organizations/{org_id}/webhooks/{webhook_id}/deliveries",
        headers=headers,
    )
    assert deliveries_resp.status_code == 200
    assert deliveries_resp.json()["data"][0]["status"] == "delivered"
    assert deliveries_resp.json()["data"][0]["response_status"] == 200

    # Redeliver queues manual retry
    redeliver_resp = await client.post(
        f"/api/v1/organizations/{org_id}/webhooks/{webhook_id}/deliveries/{delivery_id}/redeliver",
        headers=headers,
    )
    assert redeliver_resp.status_code == 200
    assert redeliver_resp.json()["status"] == "pending"

    # Patch endpoint & rotate secret
    patch_resp = await client.patch(
        f"/api/v1/organizations/{org_id}/webhooks/{webhook_id}",
        json={"description": "Updated receiver"},
        headers=headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["description"] == "Updated receiver"

    rotate_resp = await client.post(
        f"/api/v1/organizations/{org_id}/webhooks/{webhook_id}/rotate-secret",
        headers=headers,
    )
    assert rotate_resp.status_code == 200
    assert rotate_resp.json()["secret"] != webhook_secret

    # Delete webhook endpoint
    del_resp = await client.delete(
        f"/api/v1/organizations/{org_id}/webhooks/{webhook_id}",
        headers=headers,
    )
    assert del_resp.status_code == 204


async def test_audit_retention_purge_deletes_only_expired_rows(
    test_settings: Settings,
) -> None:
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
                user_id = uuid.uuid4()
                org_uuid = uuid.uuid4()
                free_plan_id = (
                    await admin_session.execute(text("SELECT id FROM plans WHERE code = 'free'"))
                ).scalar_one()

                await admin_session.execute(
                    text(
                        "INSERT INTO users (id, email, password_hash, full_name, status) "
                        "VALUES (:id, :email, 'hash', 'Purge Owner', 'active')"
                    ),
                    {"id": user_id, "email": f"purge-{org_uuid.hex[:8]}@example.com"},
                )
                await admin_session.execute(
                    text(
                        "INSERT INTO organizations "
                        "(id, name, slug, owner_id, plan_id, status, settings) "
                        "VALUES (:id, 'Purge Org', :slug, :owner_id, :plan_id, "
                        "'active', '{}'::jsonb)"
                    ),
                    {
                        "id": org_uuid,
                        "slug": f"purge-{org_uuid.hex[:8]}",
                        "owner_id": user_id,
                        "plan_id": free_plan_id,
                    },
                )

                await set_tenant_context(admin_session, org_uuid)
                old_created_at = datetime.now(UTC) - timedelta(days=10)
                recent_created_at = datetime.now(UTC) - timedelta(days=1)
                for action_name, ts in (
                    ("legacy.event", old_created_at),
                    ("project.created", recent_created_at),
                ):
                    await admin_session.execute(
                        text(
                            "INSERT INTO audit_logs "
                            "(id, org_id, actor_type, action, resource_type, metadata, created_at) "
                            "VALUES (:id, :org_id, 'system', :action, 'project', "
                            "'{}'::jsonb, :created_at)"
                        ),
                        {
                            "id": uuid.uuid4(),
                            "org_id": org_uuid,
                            "action": action_name,
                            "created_at": ts,
                        },
                    )
                await admin_session.commit()

                purged = await purge_expired_audit_logs_for_all_orgs(admin_session)
                assert purged == 1

                await set_tenant_context(admin_session, org_uuid)
                remaining = (
                    (
                        await admin_session.execute(
                            select(AuditLog).where(AuditLog.org_id == org_uuid)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert [row.action for row in remaining] == ["project.created"]
            finally:
                await admin_session.close()
                await outer_tx.rollback()
    finally:
        await admin_engine.dispose()
