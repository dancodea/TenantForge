# ADR 0003: Atomic Redis Lua Token Bucket Rate Limiting

- **Status:** Accepted
- **Date:** 2026-12-07

## Context

TenantForge enforces three distinct rate-limiting layers:
1. Per-IP protection on public authentication endpoints (10 requests/minute).
2. Per-API-key limiting (plan RPM / 2) so one machine integration cannot starve an organization.
3. Per-organization limiting governed by the organization's subscription plan (60 / 600 / 3,000 RPM).

When running multiple Uvicorn API workers or instances behind a load balancer, in-memory limiters drift out of sync, and non-atomic Redis `GET` + `SET` sequences introduce race conditions under concurrent bursts.

## Decision

We chose an **atomic token bucket implemented as a single Lua script in Redis**, evaluated via `EVAL`.

### Implementation Details

1. **Atomicity & Clock Consistency:** The Lua script uses Redis server `TIME` and performs refill, allowance check, and `HSET`/`EXPIRE` in a single atomic execution on the Redis event loop.
2. **Smooth Bursts:** A token bucket permits legitimate short bursts up to plan capacity while capping sustained throughput at `capacity / 60` tokens/sec, avoiding fixed-window boundary spikes.
3. **Standard Headers:** Every response (success and `429`) carries `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset`; blocked requests include `Retry-After`.
4. **Failure Modes:**
   - **Authentication endpoints fail closed** (`503 Service Unavailable`) if Redis is unreachable so brute-force protection cannot be bypassed during a cache outage.
   - **Tenant API endpoints fail open** (logging the error and incrementing `tenantforge_rate_limit_redis_errors_total`) so a Redis blip never takes down paying customer traffic.

## Consequences

- **Positive:** Zero race conditions across API replicas, single round-trip per check, smooth burst behavior, and safe failure semantics per endpoint risk profile.
- **Negative / Trade-offs:** Requires Redis connectivity for accurate cross-instance limiting and slightly more complex script logic than a simple `INCR`/`EXPIRE` counter.
