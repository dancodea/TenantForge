# TenantForge

Multi-tenant B2B SaaS backend built with Python 3.12, FastAPI, PostgreSQL 16 (Row Level Security), and Redis 7.

## Build Progress

- [x] Phase 0: Project setup
- [x] Phase 1: Foundations
- [x] Phase 2: Identity core
- [x] Phase 3: Email flows and the worker
- [x] Phase 4: Organizations and the tenant wall
- [x] Phase 5: Members, roles and invitations
- [x] Phase 6: The sample product (Projects & Tasks)
- [x] Phase 7: API keys and unified principals
- [x] Phase 8: Rate limits, usage and billing
- [x] Phase 9: Audit logs, outbox and webhooks
- [ ] Phase 10: Two factor, admin and polish
- [ ] Phase 11: Hardening and performance
- [ ] Phase 12: Deploy and present

## Webhook Signature Verification

Every outbound webhook includes `X-TenantForge-Signature: t=<unix_timestamp>,v1=<hex_hmac_sha256>`, where the signature covers `<timestamp>.<raw_request_body>`. Receivers should verify the HMAC and reject timestamps older than 5 minutes (`300` seconds).

### Python

```python
import hashlib
import hmac
import time


def verify_tenantforge_signature(secret: str, header: str, raw_body: bytes) -> bool:
    parts = dict(item.strip().split("=", 1) for item in header.split(",") if "=" in item)
    ts = int(parts["t"])
    if abs(int(time.time()) - ts) > 300:
        return False
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, parts["v1"])
```

### Node.js

```javascript
import crypto from "node:crypto";

export function verifyTenantForgeSignature(secret, header, rawBody) {
  const parts = Object.fromEntries(header.split(",").map((s) => s.trim().split("=", 2)));
  const ts = Number(parts.t);
  if (!Number.isFinite(ts) || Math.abs(Math.floor(Date.now() / 1000) - ts) > 300) {
    return false;
  }
  const expected = crypto
    .createHmac("sha256", secret)
    .update(`${ts}.`)
    .update(rawBody)
    .digest("hex");
  return crypto.timingSafeEqual(Buffer.from(expected, "hex"), Buffer.from(parts.v1, "hex"));
}
```
