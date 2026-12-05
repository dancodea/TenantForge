from datetime import UTC, datetime
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User


async def create_user(
    client: AsyncClient,
    *,
    email: str = "ada@example.com",
    password: str = "correct-horse-battery-staple",
    full_name: str = "Ada Lovelace",
) -> dict[str, Any]:
    """Register a user via API and return the created JSON payload."""
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


async def create_verified_user(
    client: AsyncClient,
    db_session: AsyncSession,
    *,
    email: str = "ada@example.com",
    password: str = "correct-horse-battery-staple",
    full_name: str = "Ada Lovelace",
) -> dict[str, Any]:
    """Register a user via API and mark their email verified in DB."""
    created = await create_user(client, email=email, password=password, full_name=full_name)
    user = (
        await db_session.execute(select(User).where(User.email == email.strip().lower()))
    ).scalar_one()
    user.email_verified_at = datetime.now(UTC)
    await db_session.commit()
    return created


async def login_as(
    client: AsyncClient,
    *,
    email: str = "ada@example.com",
    password: str = "correct-horse-battery-staple",
    user_agent: str = "TenantForgeTest/1.0",
) -> dict[str, Any]:
    """Authenticate a user via API and return the token pair payload."""
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"User-Agent": user_agent},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


async def create_org(
    client: AsyncClient,
    access_token: str,
    *,
    name: str = "Acme Corp",
    slug: str | None = None,
) -> dict[str, Any]:
    """Create an organization via API and return the created JSON payload."""
    payload: dict[str, Any] = {"name": name}
    if slug is not None:
        payload["slug"] = slug
    response = await client.post(
        "/api/v1/organizations",
        json=payload,
        headers=auth_headers(access_token),
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def auth_headers(access_token: str) -> dict[str, str]:
    """Build Authorization Bearer header dict."""
    return {"Authorization": f"Bearer {access_token}"}
