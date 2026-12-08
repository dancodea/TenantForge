import asyncio
import ipaddress
import socket
from typing import Final
from urllib.parse import urlsplit

from app.core.errors import UnprocessableError

SUPPORTED_WEBHOOK_EVENTS: Final[tuple[str, ...]] = (
    "member.joined",
    "member.removed",
    "member.role_changed",
    "invitation.created",
    "project.created",
    "project.updated",
    "project.deleted",
    "task.created",
    "task.updated",
    "task.deleted",
    "api_key.created",
    "api_key.revoked",
    "subscription.changed",
)

SUPPORTED_WEBHOOK_EVENT_SET: Final[frozenset[str]] = frozenset(SUPPORTED_WEBHOOK_EVENTS)

_DISALLOWED_HOSTNAMES: Final[frozenset[str]] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
    }
)


def is_ip_disallowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP address is loopback, private, link-local, or non-global."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_ip_disallowed(ip.ipv4_mapped)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


async def resolve_host_ips(
    hostname: str,
    port: int,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve hostname to unique IPv4/IPv6 addresses via async getaddrinfo."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        addr = info[4][0]
        parsed = ipaddress.ip_address(str(addr).split("%", 1)[0])
        if parsed not in ips:
            ips.append(parsed)
    return ips


async def validate_webhook_url(url: str, *, app_env: str = "development") -> str:
    """Validate webhook URL scheme and block private/loopback/link-local SSRF targets."""
    cleaned = url.strip()
    parsed = urlsplit(cleaned)

    allowed_schemes = {"https", "http"} if app_env in {"development", "test"} else {"https"}
    if parsed.scheme.lower() not in allowed_schemes:
        expected = "https" if app_env not in {"development", "test"} else "http or https"
        raise UnprocessableError(
            f"Webhook URL scheme must be {expected}.",
            details={"field": "url"},
        )

    if parsed.username or parsed.password:
        raise UnprocessableError(
            "Webhook URL must not include embedded credentials.",
            details={"field": "url"},
        )

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise UnprocessableError(
            "Webhook URL must include a valid hostname.",
            details={"field": "url"},
        )

    if (
        hostname in _DISALLOWED_HOSTNAMES
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise UnprocessableError(
            "Webhook URL cannot target internal or local hostnames.",
            details={"field": "url"},
        )

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if is_ip_disallowed(literal_ip):
            raise UnprocessableError(
                "Webhook URL cannot target private, loopback, or link-local IP addresses.",
                details={"field": "url"},
            )
        return cleaned

    try:
        resolved_ips = await resolve_host_ips(hostname, port)
    except OSError as exc:
        raise UnprocessableError(
            "Webhook hostname could not be resolved.",
            details={"field": "url"},
        ) from exc

    if not resolved_ips:
        raise UnprocessableError(
            "Webhook hostname resolved to no IP addresses.",
            details={"field": "url"},
        )

    for ip in resolved_ips:
        if is_ip_disallowed(ip):
            raise UnprocessableError(
                "Webhook URL resolves to a disallowed private, loopback, or link-local IP.",
                details={"field": "url"},
            )

    return cleaned
