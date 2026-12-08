import ipaddress
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.core.config import Settings
from app.core.errors import UnprocessableError
from app.core.security import (
    compute_webhook_signature,
    decrypt_secret,
    encrypt_secret,
    generate_webhook_secret,
    verify_webhook_signature,
)
from app.core.ssrf import validate_webhook_url
from app.models.webhook_delivery import WebhookDelivery
from app.models.webhook_endpoint import WebhookEndpoint
from app.services.audit_service import sanitize_audit_metadata
from app.services.webhook_service import (
    MAX_CONSECUTIVE_WEBHOOK_FAILURES,
    WEBHOOK_RETRY_DELAYS_SECONDS,
    deliver_webhook_once,
)


def _settings(*, app_env: str = "test") -> Settings:
    return Settings(
        app_env=app_env,
        jwt_secret_key="test-jwt-secret-key-at-least-32-characters-long",
        encryption_key="dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcy1sb25nPQ==",
        email_provider="console",
    )


def test_webhook_hmac_signing_and_replay_protection() -> None:
    secret = generate_webhook_secret()
    assert secret.startswith("whsec_")
    raw_body = b'{"id":"evt_1","type":"project.created"}'
    ts = 1_700_000_000

    header = compute_webhook_signature(secret, ts, raw_body)
    assert verify_webhook_signature(secret, header, raw_body, now=ts + 120) is True
    assert verify_webhook_signature("wrong-secret", header, raw_body, now=ts + 120) is False
    assert verify_webhook_signature(secret, header, b'{"tampered":true}', now=ts + 120) is False
    assert verify_webhook_signature(secret, header, raw_body, now=ts + 301) is False
    assert verify_webhook_signature(secret, "malformed", raw_body, now=ts) is False


def test_secret_encryption_round_trip() -> None:
    cfg = _settings()
    plaintext = generate_webhook_secret()
    encrypted = encrypt_secret(plaintext, cfg)
    assert encrypted != plaintext
    assert decrypt_secret(encrypted, cfg) == plaintext


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:9000/hook",
        "https://127.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data/",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/hook",
        "https://172.16.0.1/hook",
        "https://192.168.1.1/hook",
        "https://[::1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://localhost/hook",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://user:pass@hooks.example.com/hook",
        "ftp://hooks.example.com/hook",
    ],
)
async def test_ssrf_blocks_disallowed_urls(bad_url: str) -> None:
    with pytest.raises(UnprocessableError):
        await validate_webhook_url(bad_url, app_env="development")


async def test_ssrf_requires_https_outside_development_and_blocks_private_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Unresolvable DNS host fails closed with UnprocessableError
    monkeypatch.setattr(
        "app.core.ssrf.resolve_host_ips",
        AsyncMock(side_effect=OSError("Temporary failure in name resolution")),
    )
    with pytest.raises(UnprocessableError):
        await validate_webhook_url(
            "https://unresolvable.example.invalid/hook",
            app_env="production",
        )

    # Non-HTTPS URL rejected in production
    with pytest.raises(UnprocessableError):
        await validate_webhook_url("http://hooks.example.com/hook", app_env="production")

    # DNS resolving to private IP rejected
    monkeypatch.setattr(
        "app.core.ssrf.resolve_host_ips",
        AsyncMock(return_value=[ipaddress.ip_address("10.20.30.40")]),
    )
    with pytest.raises(UnprocessableError):
        await validate_webhook_url("https://rebind.example.com/hook", app_env="production")

    # Public DNS allowed
    monkeypatch.setattr(
        "app.core.ssrf.resolve_host_ips",
        AsyncMock(return_value=[ipaddress.ip_address("93.184.216.34")]),
    )
    assert (
        await validate_webhook_url("https://hooks.example.com/webhook", app_env="production")
        == "https://hooks.example.com/webhook"
    )


def test_sanitize_audit_metadata_redacts_secrets_and_tokens() -> None:
    cleaned = sanitize_audit_metadata(
        {
            "name": "Acme",
            "password": "my-secret-password",
            "nested": {
                "refresh_token": "tok_123",
                "api_secret": "sec_abc",
                "prefix": "abcd1234",
            },
            "raw_key": "tf_live_abcd1234_xyz",
        }
    )
    assert cleaned == {
        "name": "Acme",
        "password": "[REDACTED]",
        "nested": {
            "refresh_token": "[REDACTED]",
            "api_secret": "[REDACTED]",
            "prefix": "abcd1234",
        },
        "raw_key": "[REDACTED]",
    }


async def test_webhook_retry_schedule_and_auto_disable_with_fake_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.core.ssrf.resolve_host_ips",
        AsyncMock(return_value=[ipaddress.ip_address("93.184.216.34")]),
    )
    cfg = _settings(app_env="production")
    org_id = uuid.uuid4()
    endpoint = WebhookEndpoint(
        id=uuid.uuid4(),
        org_id=org_id,
        url="https://hooks.example.com/events",
        secret_encrypted=encrypt_secret("whsec_unit_test_secret", cfg),
        events=["project.created"],
        is_active=True,
        consecutive_failures=0,
    )
    delivery = WebhookDelivery(
        id=uuid.uuid4(),
        org_id=org_id,
        endpoint_id=endpoint.id,
        event_type="project.created",
        payload={"id": "evt_1", "type": "project.created", "data": {}},
        status="pending",
        attempts=0,
    )

    session = MagicMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()

    transport = httpx.MockTransport(lambda _request: httpx.Response(502, text="bad gateway"))
    base_time = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)
    current = base_time

    async with httpx.AsyncClient(transport=transport) as http_client:
        observed_delays: list[int] = []
        for idx in range(len(WEBHOOK_RETRY_DELAYS_SECONDS)):
            await deliver_webhook_once(
                session,
                delivery=delivery,
                endpoint=endpoint,
                settings=cfg,
                http_client=http_client,
                now=current,
            )
            assert delivery.status == "retrying"
            assert delivery.attempts == idx + 1
            assert delivery.next_attempt_at is not None
            observed_delays.append(int((delivery.next_attempt_at - current).total_seconds()))
            current = delivery.next_attempt_at

        assert observed_delays == [60, 300, 1800, 7200, 43200]

        # 6th attempt exhausts retries and marks permanently failed
        await deliver_webhook_once(
            session,
            delivery=delivery,
            endpoint=endpoint,
            settings=cfg,
            http_client=http_client,
            now=current,
        )
        assert delivery.status == "failed"
        assert delivery.next_attempt_at is None
        assert endpoint.consecutive_failures == 6
        assert endpoint.is_active is True

        # Reaching 20 consecutive failures auto-disables the endpoint
        endpoint.consecutive_failures = MAX_CONSECUTIVE_WEBHOOK_FAILURES - 1
        another_delivery = WebhookDelivery(
            id=uuid.uuid4(),
            org_id=org_id,
            endpoint_id=endpoint.id,
            event_type="project.created",
            payload={"id": "evt_2", "type": "project.created", "data": {}},
            status="pending",
            attempts=0,
        )
        await deliver_webhook_once(
            session,
            delivery=another_delivery,
            endpoint=endpoint,
            settings=cfg,
            http_client=http_client,
            now=current + timedelta(seconds=10),
        )
        assert endpoint.consecutive_failures == MAX_CONSECUTIVE_WEBHOOK_FAILURES
        assert endpoint.is_active is False
        assert endpoint.disabled_at is not None
