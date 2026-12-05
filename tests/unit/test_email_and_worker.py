from typing import Any

import pytest

from app.core.config import Settings
from app.integrations.email import (
    ConsoleEmailProvider,
    ResendEmailProvider,
    SMTPEmailProvider,
    get_email_provider,
    render_email_template,
)
from app.workers.tasks import send_email_task, worker_heartbeat


@pytest.mark.parametrize(
    ("template_name", "context"),
    [
        (
            "verify_email",
            {"full_name": "Ada", "token": "tok123", "verify_url": "http://test/v?t=tok123"},
        ),
        ("welcome", {"full_name": "Ada"}),
        (
            "password_reset",
            {"full_name": "Ada", "token": "rst123", "reset_url": "http://test/r?t=rst123"},
        ),
        ("password_changed", {"full_name": "Ada"}),
    ],
)
def test_render_email_templates(template_name: str, context: dict[str, Any]) -> None:
    html_body, text_body = render_email_template(template_name, context)
    assert "Ada" in html_body
    assert "Ada" in text_body


async def test_send_email_task_uses_provider() -> None:
    provider = ConsoleEmailProvider()
    ctx: dict[str, Any] = {"email_provider": provider}
    await send_email_task(
        ctx,
        to_email="ada@example.com",
        subject="Verify your email",
        template_name="verify_email",
        context={
            "full_name": "Ada Lovelace",
            "token": "verify-tok",
            "verify_url": "http://localhost:8000/verify-email?token=verify-tok",
        },
    )
    assert len(provider.outbox) == 1
    sent = provider.outbox[0]
    assert sent.to_email == "ada@example.com"
    assert "verify-tok" in sent.html_body
    assert "verify-tok" in sent.text_body


def test_get_email_provider_factory() -> None:
    assert isinstance(
        get_email_provider(Settings(_env_file=None, email_provider="smtp")),
        SMTPEmailProvider,
    )
    assert isinstance(
        get_email_provider(Settings(_env_file=None, email_provider="resend")),
        ResendEmailProvider,
    )
    assert isinstance(
        get_email_provider(Settings(_env_file=None, email_provider="console")),
        ConsoleEmailProvider,
    )


async def test_smtp_provider_sends_multipart_message(monkeypatch: pytest.MonkeyPatch) -> None:
    sent_messages: list[Any] = []

    class DummySMTP:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            self.host = host
            self.port = port

        def __enter__(self) -> "DummySMTP":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def starttls(self) -> None:
            pass

        def login(self, user: str, password: str) -> None:
            pass

        def send_message(self, msg: Any) -> None:
            sent_messages.append(msg)

    monkeypatch.setattr("app.integrations.email.smtplib.SMTP", DummySMTP)
    provider = SMTPEmailProvider(Settings(_env_file=None, email_provider="smtp"))
    await provider.send_email(
        to_email="ada@example.com",
        subject="Hello",
        html_body="<p>Hi</p>",
        text_body="Hi",
    )
    assert len(sent_messages) == 1
    assert sent_messages[0]["To"] == "ada@example.com"
    assert sent_messages[0]["Subject"] == "Hello"


async def test_worker_heartbeat_sets_redis_key(redis_client: Any) -> None:
    await worker_heartbeat({"redis": redis_client})
    value = await redis_client.get("worker:heartbeat")
    assert value is not None
