"""Local demo webhook receiver verifying X-TenantForge-Signature (HMAC-SHA256).

Usage:
    TENANTFORGE_WEBHOOK_SECRET=whsec_... uv run python scripts/webhook_receiver.py
"""

import hashlib
import hmac
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

MAX_AGE_SECONDS = 300


def verify_signature(secret: str, header_value: str, raw_body: bytes) -> tuple[bool, str]:
    """Verify X-TenantForge-Signature header against raw request bytes."""
    parts: dict[str, str] = {}
    for item in header_value.split(","):
        if "=" in item:
            key, value = item.strip().split("=", 1)
            parts[key] = value

    raw_ts = parts.get("t")
    sig_v1 = parts.get("v1")
    if not raw_ts or not sig_v1:
        return False, "Missing t or v1 signature component"

    try:
        ts = int(raw_ts)
    except ValueError:
        return False, "Invalid timestamp"

    if abs(int(time.time()) - ts) > MAX_AGE_SECONDS:
        return False, "Timestamp outside 5-minute replay window"

    signed_payload = f"{ts}.".encode() + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig_v1.lower()):
        return False, "HMAC mismatch"
    return True, "ok"


class WebhookReceiverHandler(BaseHTTPRequestHandler):
    """HTTP POST handler logging verified webhook events."""

    def do_POST(self) -> None:
        secret = os.environ.get("TENANTFORGE_WEBHOOK_SECRET", "")
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length)
        sig_header = self.headers.get("X-TenantForge-Signature", "")

        if not secret:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"TENANTFORGE_WEBHOOK_SECRET not configured\n")
            return

        ok, reason = verify_signature(secret, sig_header, raw_body)
        if not ok:
            print(f"[REJECTED] {reason}", file=sys.stderr)
            self.send_response(401)
            self.end_headers()
            self.wfile.write(f"Invalid signature: {reason}\n".encode())
            return

        event = json.loads(raw_body.decode("utf-8"))
        print(
            f"[VERIFIED] event={event.get('type')} id={event.get('id')} org={event.get('org_id')}"
        )
        print(json.dumps(event, indent=2))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"received":true}\n')


def main() -> None:
    """Start local receiver server on port 9000."""
    port = int(os.environ.get("WEBHOOK_RECEIVER_PORT", "9000"))
    server = HTTPServer(("127.0.0.1", port), WebhookReceiverHandler)
    print(f"Listening for TenantForge webhooks on http://127.0.0.1:{port}/webhook")
    server.serve_forever()


if __name__ == "__main__":
    main()
