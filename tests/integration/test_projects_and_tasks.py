from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import uuid7
from app.db.session import set_tenant_context
from app.models.task import Task
from tests.factories import auth_headers, create_org, create_verified_user, login_as


async def test_project_crud_plan_limit_archive_restore_and_cascade(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await create_verified_user(client, db_session, email="pm@example.com")
    tokens = await login_as(client, email="pm@example.com")
    headers = auth_headers(tokens["access_token"])

    org = await create_org(client, tokens["access_token"], name="PM Org", slug="pm-org")
    org_id = org["id"]

    # Create 3 projects (Free plan limit = 3)
    project_ids: list[str] = []
    for name in ("Alpha", "Beta", "Gamma"):
        resp = await client.post(
            f"/api/v1/organizations/{org_id}/projects",
            json={"name": name, "description": f"{name} description"},
            headers=headers,
        )
        assert resp.status_code == 201
        project_ids.append(resp.json()["id"])

    # 4th project fails with 402 plan_limit_reached
    over_limit = await client.post(
        f"/api/v1/organizations/{org_id}/projects",
        json={"name": "Delta"},
        headers=headers,
    )
    assert over_limit.status_code == 402
    assert over_limit.json()["error"]["code"] == "plan_limit_reached"
    assert over_limit.json()["error"]["details"]["limit"] == "projects"
    assert over_limit.json()["error"]["details"]["max"] == 3

    # List projects with search, sort, and unknown query param check
    assert (
        await client.get(f"/api/v1/organizations/{org_id}/projects?unknown=1", headers=headers)
    ).status_code == 400
    assert (
        await client.get(f"/api/v1/organizations/{org_id}/projects?sort=bad", headers=headers)
    ).status_code == 400

    sorted_asc = (
        await client.get(f"/api/v1/organizations/{org_id}/projects?sort=name", headers=headers)
    ).json()["data"]
    assert [p["name"] for p in sorted_asc] == ["Alpha", "Beta", "Gamma"]

    filtered = (
        await client.get(f"/api/v1/organizations/{org_id}/projects?q=bet", headers=headers)
    ).json()["data"]
    assert [p["name"] for p in filtered] == ["Beta"]

    alpha_id = project_ids[0]
    # Add two tasks in Alpha and check task_counts on GET /projects/{id}
    t1 = (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects/{alpha_id}/tasks",
            json={"title": "First task", "status": "todo"},
            headers=headers,
        )
    ).json()
    await client.post(
        f"/api/v1/organizations/{org_id}/projects/{alpha_id}/tasks",
        json={"title": "Done task", "status": "done"},
        headers=headers,
    )

    detail = (
        await client.get(f"/api/v1/organizations/{org_id}/projects/{alpha_id}", headers=headers)
    ).json()
    assert detail["task_counts"] == {"total": 2, "todo": 1, "in_progress": 0, "done": 1}

    # Update project
    upd = await client.patch(
        f"/api/v1/organizations/{org_id}/projects/{alpha_id}",
        json={"name": "Alpha Prime"},
        headers=headers,
    )
    assert upd.status_code == 200
    assert upd.json()["name"] == "Alpha Prime"

    # Archive project -> tasks become read-only
    arch = await client.post(
        f"/api/v1/organizations/{org_id}/projects/{alpha_id}/archive",
        headers=headers,
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"

    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/projects/{alpha_id}",
            json={"name": "Blocked"},
            headers=headers,
        )
    ).status_code == 409
    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects/{alpha_id}/tasks",
            json={"title": "Blocked task"},
            headers=headers,
        )
    ).status_code == 409
    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/tasks/{t1['id']}",
            json={"status": "in_progress"},
            headers=headers,
        )
    ).status_code == 409
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/tasks/{t1['id']}",
            headers=headers,
        )
    ).status_code == 409

    # Restore project -> tasks writable again
    restored = await client.post(
        f"/api/v1/organizations/{org_id}/projects/{alpha_id}/restore",
        headers=headers,
    )
    assert restored.status_code == 200
    assert restored.json()["status"] == "active"
    assert (
        await client.patch(
            f"/api/v1/organizations/{org_id}/tasks/{t1['id']}",
            json={"status": "in_progress"},
            headers=headers,
        )
    ).status_code == 200

    # Delete project cascades to its tasks
    assert (
        await client.delete(f"/api/v1/organizations/{org_id}/projects/{alpha_id}", headers=headers)
    ).status_code == 204
    assert (
        await client.get(f"/api/v1/organizations/{org_id}/tasks/{t1['id']}", headers=headers)
    ).status_code == 404


async def test_task_lifecycle_filters_and_member_assignment_rules(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await create_verified_user(client, db_session, email="lead@example.com")
    outsider = await create_verified_user(client, db_session, email="outsider@example.com")

    lead_tokens = await login_as(client, email="lead@example.com")
    lead_headers = auth_headers(lead_tokens["access_token"])
    lead_id = (await client.get("/api/v1/users/me", headers=lead_headers)).json()["id"]

    org = await create_org(client, lead_tokens["access_token"], name="Task Org", slug="task-org")
    org_id = org["id"]

    p1 = (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects",
            json={"name": "Backend"},
            headers=lead_headers,
        )
    ).json()["id"]
    p2 = (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects",
            json={"name": "Frontend"},
            headers=lead_headers,
        )
    ).json()["id"]

    # Assigning to a non-member on create returns 422 unprocessable
    bad_assign = await client.post(
        f"/api/v1/organizations/{org_id}/projects/{p1}/tasks",
        json={"title": "Invalid assign", "assignee_id": outsider["id"]},
        headers=lead_headers,
    )
    assert bad_assign.status_code == 422
    assert bad_assign.json()["error"]["code"] == "unprocessable"

    due_soon = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    due_later = (datetime.now(UTC) + timedelta(days=10)).isoformat()

    task_a = (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects/{p1}/tasks",
            json={
                "title": "Implement RLS",
                "priority": "high",
                "due_date": due_soon,
            },
            headers=lead_headers,
        )
    ).json()
    task_b = (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects/{p2}/tasks",
            json={
                "title": "Write docs",
                "status": "done",
                "priority": "low",
                "assignee_id": lead_id,
                "due_date": due_later,
            },
            headers=lead_headers,
        )
    ).json()

    # Assign task_a to org member, and reject non-member on /assign
    assert (
        await client.post(
            f"/api/v1/organizations/{org_id}/tasks/{task_a['id']}/assign",
            json={"assignee_id": outsider["id"]},
            headers=lead_headers,
        )
    ).status_code == 422

    assigned = await client.post(
        f"/api/v1/organizations/{org_id}/tasks/{task_a['id']}/assign",
        json={"assignee_id": lead_id},
        headers=lead_headers,
    )
    assert assigned.status_code == 200
    assert assigned.json()["assignee_id"] == lead_id

    # Cross-project org task filters
    high_tasks = (
        await client.get(
            f"/api/v1/organizations/{org_id}/tasks?priority=high&assignee_id={lead_id}",
            headers=lead_headers,
        )
    ).json()["data"]
    assert [t["id"] for t in high_tasks] == [task_a["id"]]

    due_cutoff = (datetime.now(UTC) + timedelta(days=5)).isoformat().replace("+00:00", "Z")
    due_filtered = (
        await client.get(
            f"/api/v1/organizations/{org_id}/tasks?due_before={due_cutoff}",
            headers=lead_headers,
        )
    ).json()["data"]
    assert [t["id"] for t in due_filtered] == [task_a["id"]]

    # Unassign via PATCH with explicit null
    unassigned = await client.patch(
        f"/api/v1/organizations/{org_id}/tasks/{task_b['id']}",
        json={"assignee_id": None},
        headers=lead_headers,
    )
    assert unassigned.status_code == 200
    assert unassigned.json()["assignee_id"] is None

    # Delete task_b
    assert (
        await client.delete(
            f"/api/v1/organizations/{org_id}/tasks/{task_b['id']}",
            headers=lead_headers,
        )
    ).status_code == 204


async def test_keyset_pagination_through_1000_seeded_tasks(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await create_verified_user(client, db_session, email="pager@example.com")
    tokens = await login_as(client, email="pager@example.com")
    headers = auth_headers(tokens["access_token"])

    org = await create_org(client, tokens["access_token"], name="Scale Org", slug="scale-org")
    org_id = org["id"]
    project = (
        await client.post(
            f"/api/v1/organizations/{org_id}/projects",
            json={"name": "Big Project"},
            headers=headers,
        )
    ).json()
    project_id = project["id"]

    # Seed 1,000 tasks directly inside the RLS tenant context
    await set_tenant_context(db_session, org_id)
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [
        {
            "id": uuid7(),
            "org_id": org_id,
            "project_id": project_id,
            "title": f"Task {i:04d}",
            "description": "",
            "status": "todo",
            "priority": "medium",
            "created_at": base_time + timedelta(seconds=i),
            "updated_at": base_time + timedelta(seconds=i),
        }
        for i in range(1000)
    ]
    await db_session.execute(insert(Task), rows)
    await db_session.commit()

    collected_ids: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        url = f"/api/v1/organizations/{org_id}/projects/{project_id}/tasks?limit=100"
        if cursor is not None:
            url += f"&cursor={cursor}"
        resp = await client.get(url, headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        collected_ids.extend(item["id"] for item in body["data"])
        pages += 1
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        cursor = body["next_cursor"]

    assert pages == 10
    assert len(collected_ids) == 1000
    assert len(set(collected_ids)) == 1000
