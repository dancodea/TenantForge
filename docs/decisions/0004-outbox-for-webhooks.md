# ADR 0004: Transactional Outbox Pattern for Outbound Webhooks

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

TenantForge emits domain events (`project.created`, `task.updated`, `member.joined`, `api_key.revoked`, `subscription.changed`, etc.) to customer-configured webhook URLs. If application services enqueued background webhook jobs or performed HTTP requests directly inside request handlers:

1. A crash or Redis outage after PostgreSQL `COMMIT` would silently drop webhook events.
2. A PostgreSQL rollback after queuing a job would deliver phantom webhooks for changes that never persisted.
3. Slow or unreachable customer endpoints would stall API responses.

## Decision

We implement the **transactional outbox pattern**:

1. Every mutating service writes an `outbox_events` row (`org_id`, `event_type`, `payload`, `created_at`) inside the **same SQLAlchemy database transaction** as the domain mutation and `audit_logs` entry.
2. An ARQ background worker task (`process_outbox_events`) polls unprocessed outbox rows (`WHERE processed_at IS NULL`) using `FOR UPDATE SKIP LOCKED`, matches active `webhook_endpoints` subscribed to `event_type`, materializes `webhook_deliveries` rows with full event envelopes (`id`, `type`, `created_at`, `org_id`, `data`), marks the outbox rows processed, and enqueues asynchronous HTTP delivery jobs.
3. HTTP delivery (`deliver_webhook_task`) signs requests with HMAC-SHA256 (`X-TenantForge-Signature: t=<unix>,v1=<hex>`), validates SSRF safety at registration and immediately prior to dispatch, disables redirects, enforces a 10-second timeout, retries transient failures (`1m`, `5m`, `30m`, `2h`, `12h`), and auto-disables endpoints after 20 consecutive failures while emailing the organization owner.

## Consequences

- **Atomicity:** Outbox writes succeed or roll back cleanly with the business transaction.
- **At-least-once delivery:** Workers provide durable retries and manual redelivery without blocking API latency; receivers are expected to treat `event.id` idempotently and verify `X-TenantForge-Signature`.
- **Operational simplicity:** PostgreSQL + ARQ handle fanout and backoff without adding Kafka or RabbitMQ infrastructure.
