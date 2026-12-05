from typing import Any

from httpx import AsyncClient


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


def auth_headers(access_token: str) -> dict[str, str]:
    """Build Authorization Bearer header dict."""
    return {"Authorization": f"Bearer {access_token}"}
