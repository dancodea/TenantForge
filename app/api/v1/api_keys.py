import uuid
from typing import Annotated

from arq import ArqRedis
from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, get_arq_pool, require
from app.db.session import get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.api_key import (
    ApiKeyCreatedResponse,
    ApiKeyListResponse,
    ApiKeyResponse,
    CreateApiKeyRequest,
    UpdateApiKeyRequest,
)
from app.services.api_key_service import ApiKeyService

router = APIRouter(prefix="/organizations/{org_id}/api-keys", tags=["api-keys"])

_LIST_API_KEYS_PARAMS = frozenset({"limit", "cursor", "include_revoked"})


@router.post(
    "",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an API key",
)
async def create_api_key(
    payload: CreateApiKeyRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("apikeys:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
) -> ApiKeyCreatedResponse:
    """Create a scoped API key (full secret is returned only once)."""
    service = ApiKeyService(db, arq_pool)
    return await service.create_key(tenant, payload)


@router.get(
    "",
    response_model=ApiKeyListResponse,
    summary="List organization API keys",
)
async def list_api_keys(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("apikeys:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
    include_revoked: bool = False,
) -> ApiKeyListResponse:
    """List API keys by prefix (never exposing the secret or hash)."""
    reject_unknown_query_params(request, _LIST_API_KEYS_PARAMS)
    service = ApiKeyService(db)
    return await service.list_keys(
        tenant,
        limit=limit,
        cursor=cursor,
        include_revoked=include_revoked,
    )


@router.get(
    "/{key_id}",
    response_model=ApiKeyResponse,
    summary="Get API key metadata",
)
async def get_api_key(
    key_id: uuid.UUID,
    _tenant: Annotated[TenantPrincipal, Depends(require("apikeys:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> ApiKeyResponse:
    """Return metadata for a single API key including last_used_at."""
    service = ApiKeyService(db)
    return await service.get_key(key_id)


@router.patch(
    "/{key_id}",
    response_model=ApiKeyResponse,
    summary="Update an API key",
)
async def update_api_key(
    key_id: uuid.UUID,
    payload: UpdateApiKeyRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("apikeys:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> ApiKeyResponse:
    """Rename an API key or update its scopes or expiration."""
    service = ApiKeyService(db)
    return await service.update_key(tenant, key_id, payload)


@router.post(
    "/{key_id}/rotate",
    response_model=ApiKeyCreatedResponse,
    summary="Rotate an API key",
)
async def rotate_api_key(
    key_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("apikeys:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
) -> ApiKeyCreatedResponse:
    """Issue a new API key and set the old key to expire after a 24-hour grace period."""
    service = ApiKeyService(db, arq_pool)
    return await service.rotate_key(tenant, key_id)


@router.delete(
    "/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an API key",
)
async def revoke_api_key(
    key_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("apikeys:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> Response:
    """Revoke an API key immediately."""
    service = ApiKeyService(db)
    await service.revoke_key(tenant, key_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
