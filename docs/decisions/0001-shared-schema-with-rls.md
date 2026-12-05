# ADR 0001: Shared Schema Multi-Tenancy with PostgreSQL Row Level Security

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

TenantForge serves many B2B organizations (tenants) from a single SaaS platform. Every tenant owns sensitive resources—memberships, roles, invitations, API keys, projects, tasks, usage metrics, audit logs, webhooks, and subscriptions—and cross-tenant data leakage is a critical security failure.

We evaluated three standard relational multi-tenancy architectures:

1. **Database per tenant:** Strongest physical isolation, but operationally expensive (thousands of connection pools, backup schedules, and schema migrations across databases).
2. **Schema per tenant:** Moderate isolation inside one database, but Alembic migrations multiply linearly with tenant count and PostgreSQL catalog/shared-buffers bloat hurts performance at scale.
3. **Shared schema with `org_id` discriminator:** Simple migrations, predictable connection pooling, and cost-efficient scaling—but traditionally vulnerable to a single missing `WHERE org_id = ...` clause in application code.

## Decision

We chose **Shared Schema with `org_id` on every tenant-owned table, enforced by PostgreSQL Row Level Security (RLS)**.

### Implementation Rules

1. **Separated database roles:**
   - `tf_migrator` owns all tables and runs Alembic migrations.
   - `tf_app` is the runtime API/worker role with `NOSUPERUSER` and `NOBYPASSRLS`, ensuring policies are always evaluated.
   - `tf_admin` (`NOSUPERUSER`, `BYPASSRLS`) is reserved exclusively for audited platform-admin queries and narrow `SECURITY DEFINER` cross-tenant lookups.
2. **Forced RLS on every tenant table:**
   Every tenant-owned table enables `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` with a single symmetric policy:
   ```sql
   CREATE POLICY tenant_isolation ON <table>
     USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
     WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid);
   ```
3. **Transaction-local context (`set_config(..., true)`):**
   At the beginning of every tenant request transaction (`get_tenant_db`), the session executes:
   ```sql
   SELECT set_config('app.current_org', :org_id, true);
   ```
   Using `is_local = true` binds the setting strictly to the current transaction, preventing pooled connections from leaking context across requests.
4. **Fail-closed default:**
   `NULLIF(current_setting('app.current_org', true), '')::uuid` evaluates to `NULL` when unset or empty, so queries without tenant context return zero rows and writes are rejected.
5. **Defense in depth:**
   - Composite foreign keys (e.g., `(org_id, role_id)` on `memberships`, `(org_id, project_id)` on `tasks`) prevent cross-tenant relational references at the constraint level.
   - Non-members receive `404 Not Found` (never `403`) on organization-scoped routes so `org_id` existence cannot be enumerated.
   - Every tenant table index starts with `org_id` so the query planner executes RLS predicates via index scans.

## Consequences

- **Positive:** Even if a developer omits a `WHERE org_id = ...` filter in SQLAlchemy, PostgreSQL refuses to read or write another tenant's rows. Schema migrations stay single-pass, and connection pooling remains simple.
- **Negative / Trade-offs:** Every tenant-scoped route and background job must explicitly establish `app.current_org` before touching tenant tables. Cross-tenant platform queries cannot run on the normal `tf_app` session and must go through dedicated audited paths.
- **Verification:** Mandatory automated tests in `tests/security/test_tenant_isolation.py` verify API `404` isolation, direct SQL isolation as `tf_app` with wrong/empty context, `WITH CHECK` write rejection, and composite FK rejection on every push.
