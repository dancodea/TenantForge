import asyncio
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Protocol

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_TEMPLATES_DIR = Path(__file__).with_name("templates")
_JINJA_ENV = Environment(
    loader=FileSystemLoader(str(_TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)


@dataclass(frozen=True)
class RenderedEmail:
    """Rendered email message ready for delivery."""

    to_email: str
    subject: str
    html_body: str
    text_body: str


class EmailProvider(Protocol):
    """Abstract provider interface for sending transactional emails."""

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
    ) -> None: ...


class SMTPEmailProvider:
    """SMTP email provider (used with Mailpit in local development)."""

    def __init__(self, settings: Settings) -> None:
        self._host = settings.smtp_host
        self._port = settings.smtp_port
        self._username = settings.smtp_username
        self._password = settings.smtp_password
        self._use_tls = settings.smtp_use_tls
        self._from_email = settings.email_from

    def _send_sync(
        self,
        *,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
    ) -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self._from_email
        msg["To"] = to_email
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")

        with smtplib.SMTP(self._host, self._port, timeout=10) as client:
            if self._use_tls:
                client.starttls()
            if self._username and self._password:
                client.login(self._username, self._password)
            client.send_message(msg)

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
    ) -> None:
        await asyncio.to_thread(
            self._send_sync,
            to_email=to_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
        )
        logger.info("email_sent_smtp", to_email=to_email, subject=subject)


class ResendEmailProvider:
    """Resend HTTPS API email provider for production."""

    def __init__(self, settings: Settings) -> None:
        self._api_key = settings.resend_api_key
        self._from_email = settings.email_from

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
    ) -> None:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "from": self._from_email,
                    "to": [to_email],
                    "subject": subject,
                    "html": html_body,
                    "text": text_body,
                },
            )
            response.raise_for_status()
        logger.info("email_sent_resend", to_email=to_email, subject=subject)


class ConsoleEmailProvider:
    """In-memory / structured-log email provider for tests and offline dev."""

    def __init__(self) -> None:
        self.outbox: list[RenderedEmail] = []

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
    ) -> None:
        self.outbox.append(
            RenderedEmail(
                to_email=to_email,
                subject=subject,
                html_body=html_body,
                text_body=text_body,
            )
        )
        logger.info("email_sent_console", to_email=to_email, subject=subject)


def get_email_provider(settings: Settings) -> EmailProvider:
    """Instantiate the configured email provider."""
    if settings.email_provider == "smtp":
        return SMTPEmailProvider(settings)
    if settings.email_provider == "resend":
        return ResendEmailProvider(settings)
    return ConsoleEmailProvider()


def render_email_template(template_name: str, context: dict[str, Any]) -> tuple[str, str]:
    """Render HTML and plain-text Jinja2 email templates."""
    html_template = _JINJA_ENV.get_template(f"{template_name}.html.j2")
    text_template = _JINJA_ENV.get_template(f"{template_name}.txt.j2")
    return html_template.render(**context), text_template.render(**context)
