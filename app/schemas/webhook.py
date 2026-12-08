import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CreateWebhookRequest(BaseModel):
    """POST /api/v1/organizations/{org_id}/webhooks payload."""

    url: str = Field(min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=255)
    events: list[str] = Field(min_length=1)


class UpdateWebhookRequest(BaseModel):
    """PATCH /api/v1/organizations/{org_id}/webhooks/{webhook_id} payload."""

    url: str | None = Field(default=None, min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=255)
    events: list[str] | None = Field(default=None, min_length=1)
    is_active: bool | None = None


class WebhookResponse(BaseModel):
    """Public metadata for an outbound webhook endpoint (excludes secret)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    url: str
    description: str | None
    events: list[str]
    is_active: bool
    consecutive_failures: int
    disabled_at: datetime | None
    last_delivery_at: datetime | None
    last_status_code: int | None
    created_at: datetime
    updated_at: datetime


class WebhookCreatedResponse(WebhookResponse):
    """Returned on creation or secret rotation, containing the plaintext secret once."""

    secret: str


class WebhookHealthSchema(BaseModel):
    """Summary health metrics for a webhook endpoint."""

    total_deliveries: int
    delivered_count: int
    failed_count: int
    retrying_count: int


class WebhookDetailResponse(WebhookResponse):
    """Single webhook endpoint view with delivery health counts."""

    health: WebhookHealthSchema


class WebhookListResponse(BaseModel):
    """Keyset-paginated list of organization webhook endpoints."""

    data: list[WebhookResponse]
    next_cursor: str | None
    has_more: bool


class WebhookDeliveryResponse(BaseModel):
    """Outbound webhook delivery record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    endpoint_id: uuid.UUID
    outbox_event_id: uuid.UUID | None
    event_type: str
    payload: dict[str, Any]
    status: str
    attempts: int
    next_attempt_at: datetime | None
    delivered_at: datetime | None
    response_status: int | None
    response_body: str | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class WebhookDeliveryListResponse(BaseModel):
    """Keyset-paginated list of deliveries for a webhook endpoint."""

    data: list[WebhookDeliveryResponse]
    next_cursor: str | None
    has_more: bool
