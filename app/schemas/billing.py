import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class SubscriptionPlanInfo(BaseModel):
    """Plan details attached to a subscription response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    price_cents: int


class SubscriptionResponse(BaseModel):
    """Organization subscription state."""

    id: uuid.UUID
    org_id: uuid.UUID
    plan: SubscriptionPlanInfo
    status: str
    current_period_start: datetime
    current_period_end: datetime
    cancel_at_period_end: bool
    created_at: datetime
    updated_at: datetime


class ChangeSubscriptionRequest(BaseModel):
    """PUT /api/v1/organizations/{org_id}/subscription payload."""

    plan_code: Literal["free", "pro", "business"]
