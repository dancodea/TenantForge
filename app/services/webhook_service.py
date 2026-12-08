import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from arq import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantPrincipal
from app.core.config import Settings
from app.core.errors import InternalError, NotFoundError, UnprocessableError
from app.core.security import (
    compute_webhook_signature,
    decrypt_secret,
    encrypt_secret,
    generate_webhook_secret,
)
from app.core.ssrf import SUPPORTED_WEBHOOK_EVENT_SET, validate_webhook_url
from app.db.base import uuid7
from app.models.webhook_delivery import WebhookDelivery
from app.models.webhook_endpoint import WebhookEndpoint
from app.repositories.plan_repository import PlanRepository
from app.repositories.user_repository import UserRepository
from app.repositories.webhook_repository import WebhookRepository
from app.schemas.webhook import (
    CreateWebhookRequest,
    UpdateWebhookRequest,
    WebhookCreatedResponse,
    WebhookDeliveryListResponse,
    WebhookDeliveryResponse,
    WebhookDetailResponse,
    WebhookHealthSchema,
    WebhookListResponse,
    WebhookResponse,
)
from app.services.audit_service import actor_from_tenant, record_audit_event
from app.services.plan_limits import enforce_plan_count_limit

WEBHOOK_RETRY_DELAYS_SECONDS: tuple[int, ...] = (60, 300, 1800, 7200, 43200)
MAX_CONSECUTIVE_WEBHOOK_FAILURES = 20
WEBHOOK_DELIVERY_TIMEOUT_SECONDS = 10.0


def build_webhook_envelope(
    *,
    event_id: uuid.UUID,
    event_type: str,
    org_id: uuid.UUID,
    created_at: datetime,
    data: dict[str, Any],
) -> dict[str, Any]:
    """Build standard outbound webhook event envelope."""
    return {
        "id": str(event_id),
        "type": event_type,
        "created_at": created_at.isoformat(),
        "org_id": str(org_id),
        "data": data,
    }


async def deliver_webhook_once(
    session: AsyncSession,
    *,
    delivery: WebhookDelivery,
    endpoint: WebhookEndpoint,
    settings: Settings,
    arq_pool: ArqRedis | None = None,
    http_client: httpx.AsyncClient | None = None,
    now: datetime | None = None,
) -> WebhookDelivery:
    """Execute one HTTP webhook delivery attempt, updating retry state and endpoint health."""
    current_time = now or datetime.now(UTC)
    raw_body = json.dumps(delivery.payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    delivery.attempts += 1

    success = False
    status_code: int | None = None
    response_body: str | None = None
    error_message: str | None = None

    try:
        validated_url = await validate_webhook_url(endpoint.url, app_env=settings.app_env)
        secret = decrypt_secret(endpoint.secret_encrypted, settings)
        timestamp = int(current_time.timestamp())
        sig_header = compute_webhook_signature(secret, timestamp, raw_body)
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "TenantForge-Webhooks/1.0",
            "X-TenantForge-Event": delivery.event_type,
            "X-TenantForge-Delivery": str(delivery.id),
            "X-TenantForge-Signature": sig_header,
        }

        if http_client is not None:
            resp = await http_client.post(
                validated_url,
                content=raw_body,
                headers=headers,
                timeout=WEBHOOK_DELIVERY_TIMEOUT_SECONDS,
                follow_redirects=False,
            )
        else:
            async with httpx.AsyncClient(
                timeout=WEBHOOK_DELIVERY_TIMEOUT_SECONDS,
                follow_redirects=False,
            ) as client:
                resp = await client.post(validated_url, content=raw_body, headers=headers)

        status_code = resp.status_code
        response_body = resp.text[:2048] if resp.text else None
        if 200 <= status_code < 300:
            success = True
        else:
            error_message = f"Endpoint returned HTTP {status_code}"
    except Exception as exc:
        error_message = str(exc)[:1000]

    endpoint.last_delivery_at = current_time
    endpoint.last_status_code = status_code
    delivery.response_status = status_code
    delivery.response_body = response_body

    if success:
        delivery.status = "delivered"
        delivery.delivered_at = current_time
        delivery.next_attempt_at = None
        delivery.last_error = None
        endpoint.consecutive_failures = 0
    else:
        delivery.last_error = error_message
        endpoint.consecutive_failures += 1

        # Initial attempt (#1) + 5 retries (#2..#6) before permanently marking failed
        retry_index = delivery.attempts - 1
        if retry_index < len(WEBHOOK_RETRY_DELAYS_SECONDS):
            delay_seconds = WEBHOOK_RETRY_DELAYS_SECONDS[retry_index]
            delivery.status = "retrying"
            delivery.next_attempt_at = current_time + timedelta(seconds=delay_seconds)
        else:
            delivery.status = "failed"
            delivery.next_attempt_at = None

        if endpoint.consecutive_failures >= MAX_CONSECUTIVE_WEBHOOK_FAILURES and endpoint.is_active:
            endpoint.is_active = False
            endpoint.disabled_at = current_time
            if arq_pool is not None:
                from app.repositories.organization_repository import OrganizationRepository

                org = await OrganizationRepository(session).get_by_id(endpoint.org_id)
                owner = (
                    await UserRepository(session).get_by_id(org.owner_id)
                    if org is not None
                    else None
                )
                if org is not None and owner is not None:
                    await arq_pool.enqueue_job(
                        "send_email_task",
                        to_email=owner.email,
                        subject=f"Webhook disabled for {org.name}",
                        template_name="webhook_disabled",
                        context={
                            "full_name": owner.full_name,
                            "org_name": org.name,
                            "webhook_url": endpoint.url,
                            "consecutive_failures": endpoint.consecutive_failures,
                        },
                    )

    await session.flush()
    await session.refresh(delivery)
    return delivery


class WebhookService:
    """Management and test/redelivery operations for organization webhook endpoints."""

    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        arq_pool: ArqRedis | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._arq_pool = arq_pool
        self._webhooks = WebhookRepository(session)
        self._plans = PlanRepository(session)

    @staticmethod
    def _validate_events(events: list[str]) -> list[str]:
        unique_events = list(dict.fromkeys(events))
        invalid = [ev for ev in unique_events if ev not in SUPPORTED_WEBHOOK_EVENT_SET]
        if invalid:
            raise UnprocessableError(
                f"Unsupported webhook event(s): {', '.join(invalid)}.",
                details={"field": "events", "invalid_events": invalid},
            )
        return unique_events

    async def create_webhook(
        self,
        tenant: TenantPrincipal,
        payload: CreateWebhookRequest,
    ) -> WebhookCreatedResponse:
        """Create a webhook endpoint after enforcing plan limit, SSRF guard, and encryption."""
        plan = await self._plans.get_by_id(tenant.organization.plan_id)
        if plan is None:
            raise InternalError("Organization plan record is missing.")

        current_count = await self._webhooks.count_for_org(tenant.org_id)
        enforce_plan_count_limit(
            plan,
            limit_key="webhook_endpoints",
            current_count=current_count,
            resource_label="webhook endpoints",
        )

        validated_url = await validate_webhook_url(payload.url, app_env=self._settings.app_env)
        events = self._validate_events(payload.events)

        raw_secret = generate_webhook_secret()
        encrypted = encrypt_secret(raw_secret, self._settings)

        endpoint = WebhookEndpoint(
            org_id=tenant.org_id,
            url=validated_url,
            description=payload.description,
            secret_encrypted=encrypted,
            events=events,
            is_active=True,
        )
        await self._webhooks.create_endpoint(endpoint)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="webhook.created",
            resource_type="webhook_endpoint",
            resource_id=endpoint.id,
            metadata={"url": validated_url, "events": events},
        )

        base = WebhookResponse.model_validate(endpoint)
        return WebhookCreatedResponse(**base.model_dump(), secret=raw_secret)

    async def list_webhooks(
        self,
        tenant: TenantPrincipal,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> WebhookListResponse:
        """List organization webhook endpoints using keyset pagination."""
        items, next_cursor, has_more = await self._webhooks.list_endpoints(
            tenant.org_id,
            limit=limit,
            cursor=cursor,
        )
        return WebhookListResponse(
            data=[WebhookResponse.model_validate(item) for item in items],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def get_webhook(
        self,
        tenant: TenantPrincipal,
        webhook_id: uuid.UUID,
    ) -> WebhookDetailResponse:
        """Return one webhook endpoint with delivery health summary."""
        endpoint = await self._webhooks.get_endpoint(tenant.org_id, webhook_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")

        counts = await self._webhooks.get_delivery_counts(tenant.org_id, webhook_id)
        total = sum(counts.values())
        base = WebhookResponse.model_validate(endpoint)
        return WebhookDetailResponse(
            **base.model_dump(),
            health=WebhookHealthSchema(
                total_deliveries=total,
                delivered_count=counts["delivered"],
                failed_count=counts["failed"],
                retrying_count=counts["retrying"] + counts["pending"],
            ),
        )

    async def update_webhook(
        self,
        tenant: TenantPrincipal,
        webhook_id: uuid.UUID,
        payload: UpdateWebhookRequest,
    ) -> WebhookResponse:
        """Update webhook URL, description, subscribed events, or active state."""
        endpoint = await self._webhooks.get_endpoint(tenant.org_id, webhook_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")

        changed: dict[str, Any] = {}
        if payload.url is not None:
            endpoint.url = await validate_webhook_url(payload.url, app_env=self._settings.app_env)
            changed["url"] = endpoint.url
        if "description" in payload.model_fields_set:
            endpoint.description = payload.description
            changed["description"] = payload.description
        if payload.events is not None:
            endpoint.events = self._validate_events(payload.events)
            changed["events"] = endpoint.events
        if payload.is_active is not None:
            endpoint.is_active = payload.is_active
            changed["is_active"] = payload.is_active
            if payload.is_active:
                endpoint.consecutive_failures = 0
                endpoint.disabled_at = None

        await self._session.flush()
        await self._session.refresh(endpoint)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="webhook.updated",
            resource_type="webhook_endpoint",
            resource_id=endpoint.id,
            metadata=changed,
        )
        return WebhookResponse.model_validate(endpoint)

    async def delete_webhook(self, tenant: TenantPrincipal, webhook_id: uuid.UUID) -> None:
        """Delete a webhook endpoint and audit the deletion."""
        endpoint = await self._webhooks.get_endpoint(tenant.org_id, webhook_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")

        url = endpoint.url
        await self._webhooks.delete_endpoint(endpoint)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="webhook.deleted",
            resource_type="webhook_endpoint",
            resource_id=webhook_id,
            metadata={"url": url},
        )

    async def rotate_secret(
        self,
        tenant: TenantPrincipal,
        webhook_id: uuid.UUID,
    ) -> WebhookCreatedResponse:
        """Generate and store a new encrypted signing secret for an endpoint."""
        endpoint = await self._webhooks.get_endpoint(tenant.org_id, webhook_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")

        raw_secret = generate_webhook_secret()
        endpoint.secret_encrypted = encrypt_secret(raw_secret, self._settings)
        await self._session.flush()
        await self._session.refresh(endpoint)

        actor_type, actor_id = actor_from_tenant(tenant)
        await record_audit_event(
            self._session,
            org_id=tenant.org_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="webhook.secret_rotated",
            resource_type="webhook_endpoint",
            resource_id=endpoint.id,
        )
        base = WebhookResponse.model_validate(endpoint)
        return WebhookCreatedResponse(**base.model_dump(), secret=raw_secret)

    async def send_test_event(
        self,
        tenant: TenantPrincipal,
        webhook_id: uuid.UUID,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> WebhookDeliveryResponse:
        """Send a signed webhook.test ping delivery immediately."""
        endpoint = await self._webhooks.get_endpoint(tenant.org_id, webhook_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")

        now = datetime.now(UTC)
        event_id = uuid7()
        envelope = build_webhook_envelope(
            event_id=event_id,
            event_type="webhook.test",
            org_id=tenant.org_id,
            created_at=now,
            data={"ping": True, "webhook_id": str(endpoint.id)},
        )
        delivery = WebhookDelivery(
            org_id=tenant.org_id,
            endpoint_id=endpoint.id,
            outbox_event_id=None,
            event_type="webhook.test",
            payload=envelope,
            status="pending",
            attempts=0,
        )
        await self._webhooks.create_delivery(delivery)
        updated = await deliver_webhook_once(
            self._session,
            delivery=delivery,
            endpoint=endpoint,
            settings=self._settings,
            arq_pool=self._arq_pool,
            http_client=http_client,
            now=now,
        )
        return WebhookDeliveryResponse.model_validate(updated)

    async def list_deliveries(
        self,
        tenant: TenantPrincipal,
        webhook_id: uuid.UUID,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> WebhookDeliveryListResponse:
        """List delivery attempt history for a webhook endpoint."""
        endpoint = await self._webhooks.get_endpoint(tenant.org_id, webhook_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")

        items, next_cursor, has_more = await self._webhooks.list_deliveries(
            tenant.org_id,
            webhook_id,
            limit=limit,
            cursor=cursor,
        )
        return WebhookDeliveryListResponse(
            data=[WebhookDeliveryResponse.model_validate(item) for item in items],
            next_cursor=next_cursor,
            has_more=has_more,
        )

    async def redeliver(
        self,
        tenant: TenantPrincipal,
        webhook_id: uuid.UUID,
        delivery_id: uuid.UUID,
    ) -> WebhookDeliveryResponse:
        """Requeue a webhook delivery for immediate manual retry."""
        endpoint = await self._webhooks.get_endpoint(tenant.org_id, webhook_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")

        delivery = await self._webhooks.get_delivery(tenant.org_id, webhook_id, delivery_id)
        if delivery is None:
            raise NotFoundError("Webhook delivery not found.")

        delivery.status = "pending"
        delivery.next_attempt_at = datetime.now(UTC)
        await self._session.flush()
        await self._session.refresh(delivery)

        if self._arq_pool is not None:
            await self._arq_pool.enqueue_job(
                "deliver_webhook_task",
                delivery_id=str(delivery.id),
                org_id=str(tenant.org_id),
            )
        return WebhookDeliveryResponse.model_validate(delivery)
