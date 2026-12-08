import uuid
from typing import Annotated

from arq import ArqRedis
from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal, get_arq_pool, require
from app.core.config import Settings, get_settings
from app.db.session import get_tenant_db
from app.repositories.pagination import reject_unknown_query_params
from app.schemas.webhook import (
    CreateWebhookRequest,
    UpdateWebhookRequest,
    WebhookCreatedResponse,
    WebhookDeliveryListResponse,
    WebhookDeliveryResponse,
    WebhookDetailResponse,
    WebhookListResponse,
    WebhookResponse,
)
from app.services.webhook_service import WebhookService

router = APIRouter(prefix="/organizations/{org_id}/webhooks", tags=["webhooks"])

_PAGINATION_PARAMS = frozenset({"limit", "cursor"})


@router.post(
    "",
    response_model=WebhookCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a webhook endpoint",
)
async def create_webhook(
    payload: CreateWebhookRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> WebhookCreatedResponse:
    """Create a webhook endpoint after enforcing plan limits and SSRF validation."""
    service = WebhookService(db, settings)
    return await service.create_webhook(tenant, payload)


@router.get(
    "",
    response_model=WebhookListResponse,
    summary="List webhook endpoints",
)
async def list_webhooks(
    request: Request,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> WebhookListResponse:
    """List webhook endpoints configured for the organization."""
    reject_unknown_query_params(request, _PAGINATION_PARAMS)
    service = WebhookService(db, settings)
    return await service.list_webhooks(tenant, limit=limit, cursor=cursor)


@router.get(
    "/{webhook_id}",
    response_model=WebhookDetailResponse,
    summary="Get a webhook endpoint with health summary",
)
async def get_webhook(
    webhook_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> WebhookDetailResponse:
    """Return endpoint configuration alongside delivery health summary."""
    service = WebhookService(db, settings)
    return await service.get_webhook(tenant, webhook_id)


@router.patch(
    "/{webhook_id}",
    response_model=WebhookResponse,
    summary="Update a webhook endpoint",
)
async def update_webhook(
    webhook_id: uuid.UUID,
    payload: UpdateWebhookRequest,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> WebhookResponse:
    """Update endpoint URL, events, description, or active flag."""
    service = WebhookService(db, settings)
    return await service.update_webhook(tenant, webhook_id, payload)


@router.delete(
    "/{webhook_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a webhook endpoint",
)
async def delete_webhook(
    webhook_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Delete a webhook endpoint and its delivery history."""
    service = WebhookService(db, settings)
    await service.delete_webhook(tenant, webhook_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{webhook_id}/test",
    response_model=WebhookDeliveryResponse,
    summary="Send a signed test ping event",
)
async def send_webhook_test(
    webhook_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
) -> WebhookDeliveryResponse:
    """Dispatch a signed webhook.test ping immediately and record the delivery."""
    service = WebhookService(db, settings, arq_pool)
    return await service.send_test_event(tenant, webhook_id)


@router.post(
    "/{webhook_id}/rotate-secret",
    response_model=WebhookCreatedResponse,
    summary="Rotate webhook signing secret",
)
async def rotate_webhook_secret(
    webhook_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> WebhookCreatedResponse:
    """Generate a new signing secret and return it once."""
    service = WebhookService(db, settings)
    return await service.rotate_secret(tenant, webhook_id)


@router.get(
    "/{webhook_id}/deliveries",
    response_model=WebhookDeliveryListResponse,
    summary="List webhook deliveries",
)
async def list_webhook_deliveries(
    request: Request,
    webhook_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:read"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> WebhookDeliveryListResponse:
    """List delivery attempt history for a webhook endpoint."""
    reject_unknown_query_params(request, _PAGINATION_PARAMS)
    service = WebhookService(db, settings)
    return await service.list_deliveries(tenant, webhook_id, limit=limit, cursor=cursor)


@router.post(
    "/{webhook_id}/deliveries/{delivery_id}/redeliver",
    response_model=WebhookDeliveryResponse,
    summary="Queue a manual webhook redelivery",
)
async def redeliver_webhook(
    webhook_id: uuid.UUID,
    delivery_id: uuid.UUID,
    tenant: Annotated[TenantPrincipal, Depends(require("webhooks:manage"))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    arq_pool: Annotated[ArqRedis, Depends(get_arq_pool)],
) -> WebhookDeliveryResponse:
    """Reset delivery state to pending and enqueue immediate redelivery."""
    service = WebhookService(db, settings, arq_pool)
    return await service.redeliver(tenant, webhook_id, delivery_id)
