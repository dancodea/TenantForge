# TenantForge Progress Log

This file tracks all build phases, endpoint additions, fixes, and updates against [TenantForge Multi-Tenant SaaS Backend Blueprint.md](./TenantForge%20Multi-Tenant%20SaaS%20Backend%20Blueprint.md).

## Phase Checklist

| Phase | Name | Status | Tag | Notes |
| --- | --- | --- | --- | --- |
| 0 | Project setup | Done | - | Scaffolding repo, uv/Python 3.12, Docker Compose, Makefile, lint, env |
| 1 | Foundations | Done | v0.1 | Config, logging, errors, DB session, Alembic, endpoints 1–4, CI |
| 2 | Identity core | Done | v0.2 | Users, refresh tokens, auth endpoints 5–9 & 19–20, 22–23 |
| 3 | Email flows and the worker | Done | v0.3 | ARQ worker, Mailpit email adapter, endpoints 10–14 |
| 4 | Organizations and the tenant wall | Done | v0.4 | RLS, `tf_app`/`tf_migrator`, tenant isolation tests, ADR |
| 5 | Members, roles and invitations | Done | v0.5 | Roles 44–49, members 33–37, transfer 30, invitations 25, 38–43 |
| 6 | The sample product | Done | v0.6 | Projects 56–62, tasks 63–69, keyset pagination, isolation tests |
| 7 | API keys and unified principals | Done | v0.7 | API keys 50–55, `X-API-Key` auth, scopes, rotation grace |
| 8 | Rate limits, usage and billing | Pending | v0.8 | Redis Lua token bucket, usage 70–73, billing 74–77 |
| 9 | Audit logs, outbox and webhooks | Pending | v0.9 | Append-only audit 78–80, outbox, webhooks 81–89, receiver script |
| 10 | Two factor, admin and polish | Pending | v0.10 | MFA 15–18, admin 90–94, user delete 21, idempotency |
| 11 | Hardening and performance | Pending | v0.11 | Security checklist, `EXPLAIN ANALYZE`, load tests, >=85% coverage |
| 12 | Deploy and present | Pending | v1.0 | Multi-stage Dockerfile, Neon/Upstash/Fly.io, Postman, README |

---

## Update Log

### 2026-12-05 — Phase 0: Project Setup (Completed)
- Initialized Git repository in `/home/daniel-favour/Documents/project/TenantForge`.
- Installed Python 3.12.14 via `uv` and pinned `.python-version` to `3.12`.
- Configured `pyproject.toml` and `uv.lock` with all Phase 0 runtime and dev dependencies, plus `ruff`, `mypy` (`strict = true`), `pytest` (`asyncio_mode = "auto"`), and `coverage` settings.
- Created repository structure per Part 4 (`app/`, `tests/`, `docs/decisions/`, `docker/`, `scripts/`, `.github/workflows/`) with empty `__init__.py` files.
- Added `.gitignore`, `LICENSE` (MIT), `README.md`, `.env.example`, `.pre-commit-config.yaml`, `docker/docker-compose.yml` (`postgres:16-alpine`, `redis:7-alpine`, `axllent/mailpit`), and `Makefile` (`up`, `down`, `migrate`, `test`, `lint`, `format`, `run`, `worker`).
- Note: `docker/docker-compose.yml` defaults `POSTGRES_HOST_PORT` to `5434` (configurable in `.env`) because local PostgreSQL occupies `5432` and `ops-postgres-1` occupies `5433` on this machine.
- **Checkpoint verification:**
  - `make up`: `tenantforge-postgres` (port `5434->5432`), `tenantforge-redis` (port `6379->6379`), and `tenantforge-mailpit` (ports `1025`, `8025`) started and reported `healthy`.
  - `make lint`: `ruff check .` passed, `ruff format --check .` (19 files) passed, `mypy app` passed (`Success: no issues found in 11 source files`).
  - `make test`: `pytest` ran and collected `0 items` (exited with standard pytest code `5` since no tests exist yet).

### 2026-12-05 — Phase 1: Foundations (Completed)
- **Core modules:**
  - `app/core/config.py`: Added `Settings` (`pydantic-settings`) loading `.env`/environment config and cached `get_settings()`.
  - `app/core/logging.py`: Configured `structlog` JSON logging plus `RequestIDMiddleware` (`X-Request-ID` generation/propagation + contextvars binding) and `AccessLogMiddleware` (`method`, `path`, `status`, `duration_ms`).
  - `app/core/errors.py`: Added `AppError` and status-specific subclasses (`ValidationError`, `AuthenticationError`, `PlanLimitError`, `PermissionDeniedError`, `NotFoundError`, `ConflictError`, `UnprocessableError`, `RateLimitedError`, `ServiceUnavailableError`, `InternalError`) plus uniform JSON error handlers (including HTTP 400 `validation_error` mapping for `RequestValidationError`).
- **Database & Alembic:**
  - `app/db/base.py`: Added pure-Python RFC 9562 `uuid7()`, naming-convention `Base`, `UUIDv7Mixin`, and `TimestampMixin`.
  - `app/db/session.py`: Added async engine/sessionmaker factories and transactional `get_db` dependency.
  - `alembic.ini`, `app/db/migrations/env.py`, `app/db/migrations/script.py.mako`: Configured async Alembic runner.
  - Updated `.env.example` `MIGRATION_DATABASE_URL` to use the bootstrap role (`tenantforge`) so `make migrate` creates `tf_migrator` and `tf_app` on a fresh database.
  - `app/db/migrations/versions/0001_create_database_roles.py`: Enabled `citext` extension and created `tf_migrator` and `tf_app` (`NOSUPERUSER`, `NOBYPASSRLS`) with schema/default table grants.
  - `app/db/migrations/versions/0002_create_plans_and_seed.py`: Created `plans` table and seeded `free`, `pro`, and `business` plans matching section 6.1 limits.
- **Plans layer & Endpoints 1–4:**
  - `app/models/plan.py`, `app/schemas/plan.py`, `app/repositories/plan_repository.py`, `app/services/plan_service.py`: Added 4-layer `plans` slice.
  - `app/api/v1/health.py` & `app/api/v1/router.py`: Implemented endpoints 1–4 (`GET /api/v1/health`, `GET /api/v1/health/ready`, `GET /api/v1/metrics` protected by `X-Metrics-Token`, `GET /api/v1/plans`).
  - `app/main.py`: Implemented `create_app()` factory with CORS, `SecurityHeadersMiddleware`, `AccessLogMiddleware`, `RequestIDMiddleware`, error handlers, Prometheus instrumentator, and `/api/v1` router.
- **CI & Tests:**
  - `.github/workflows/ci.yml`: Added CI pipeline (`uv`, `ruff check`, `ruff format --check`, `mypy app`, `pytest --cov` with Postgres 16 and Redis 7 service containers).
  - `tests/conftest.py`: Added `testcontainers` Postgres 16 + Redis 7 fixtures (with CI env overrides), one-time Alembic migration, per-test savepoint rollback via `tf_app`, and `get_settings` / `get_db` overrides.
  - `tests/unit/test_core.py` & `tests/integration/test_health_and_meta.py`: Added 11 unit and integration tests covering UUIDv7, errors, config, endpoints 1–4, readiness failure (503), metrics token auth (401/200), standard 400 validation envelope, and 404 envelope.
- **Fixes applied during Phase 1 verification:**
  - Overrode `get_settings` in `tests/conftest.py` so `GET /api/v1/metrics` and `GET /api/v1/health` use `test_settings` during tests.
  - Replaced deprecated `status.HTTP_422_UNPROCESSABLE_ENTITY` with `status.HTTP_422_UNPROCESSABLE_CONTENT` in `app/core/errors.py`.
  - Added `path_separator = os` in `alembic.ini` to remove the Alembic deprecation warning.
  - Added `asyncio_default_test_loop_scope = "session"` in `pyproject.toml`.
- **Checkpoint verification:**
  - `make migrate`: Applied `0001_create_database_roles` and `0002_create_plans_and_seed` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .` (36 files), and `mypy app` (26 source files) passed with 0 issues.
  - `pytest -v --cov=app --cov-report=term-missing`: 11 passed in 9.96s, 92% total coverage.
- **Git / GitHub:**
  - Added `origin` remote (`git@github.com:dancodea/TenantForge.git`), committed Phase 0 + Phase 1 to `main`, and tagged `v0.1`.

### 2026-12-05 — Phase 2: Identity Core (Completed)
- **Database & Models:**
  - `app/db/migrations/versions/0003_create_users_and_refresh_tokens.py` (revision `0003_users_refresh`): Created `users` (with `CITEXT` email) and `refresh_tokens` tables, FK & partial active indexes, and `tf_migrator`/`tf_app` grants.
  - `app/models/user.py` & `app/models/refresh_token.py`: Added `User` and `RefreshToken` SQLAlchemy models; exported in `app/models/__init__.py`.
  - Updated `app/db/session.py` (`get_db` explicit commit/rollback) and `tests/conftest.py` so security flows (e.g., refresh token reuse detection) can commit family revocations before raising `401`.
- **Security & Dependencies:**
  - Added `email-validator` via `uv add email-validator`.
  - `app/core/common_passwords.txt` & `app/core/security.py`: Added Argon2id password hashing + constant-time `DUMMY_PASSWORD_HASH` verification, password policy validation (>=10 chars, <=128 chars, != email, not in 1,000 common passwords), HS256 JWT encode/decode (`sub`, `sid`, `jti`, `iat`, `exp`, `adm`), 256-bit refresh token generation, and SHA-256 token hashing.
  - `app/api/deps.py`: Added `HTTPBearer` scheme (enabling Swagger Authorize), `Principal`, `get_current_principal`, and `get_current_user` checking JWT validity, Redis `sid` denylist, and active user status.
- **Schemas, Repositories, Services & Endpoints 5–9, 19–20, 22–23:**
  - `app/schemas/auth.py`, `app/schemas/user.py`: Request/response schemas for registration, login, refresh rotation, user profile, and sessions.
  - `app/repositories/user_repository.py`, `app/repositories/refresh_token_repository.py`: Data access with `FOR UPDATE` row locking for token rotation and `.returning()` updates.
  - `app/services/auth_service.py`, `app/services/user_service.py`: Registration, login with Redis email+IP lockout (5 failures / 15m -> `429 Retry-After`), refresh rotation with family-wide reuse detection, logout / logout-all with Redis `sid` denylist, profile updates (resetting email verification on email change), and session listing/revocation.
  - `app/api/v1/auth.py`, `app/api/v1/users.py`, `app/api/v1/router.py`: Mounted endpoints 5–9 (`POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `POST /auth/logout-all`) and 19, 20, 22, 23 (`GET /users/me`, `PATCH /users/me`, `GET /users/me/sessions`, `DELETE /users/me/sessions/{session_id}`).
- **Tests & Fixes:**
  - Added `tests/factories.py`, `tests/unit/test_security.py`, `tests/integration/test_auth_and_users.py`, and `tests/security/test_auth_security.py`.
  - Fixed Alembic revision ID length (`0003_users_refresh`) to fit `alembic_version.version_num` (`VARCHAR(32)`).
  - Enabled `concurrency = ["greenlet", "thread"]` in `pyproject.toml` so `coverage` accurately tracks async SQLAlchemy/greenlet execution.
- **Checkpoint verification:**
  - `make migrate`: Applied `0003_users_refresh` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .`, and `mypy app` passed with 0 issues.
  - `uv run pytest -q --cov=app --cov-report=term-missing`: 25 passed in 18.59s, 94% total coverage.
- **Git / GitHub:**
  - Committed Phase 2 to `main`, tagged `v0.2`, and pushed to `origin`.

### 2026-12-05 — Phase 3: Email Flows and the Worker (Completed)
- **Database & Models:**
  - `app/db/migrations/versions/0004_create_email_tokens.py` (`0004_email_tokens`): Created `email_tokens` table (`verify`, `reset`), FK & partial active index, and `tf_migrator`/`tf_app` grants.
  - `app/models/email_token.py` & `app/repositories/email_token_repository.py`: Added `EmailToken` model (exported in `app/models/__init__.py`) and `EmailTokenRepository` with row locking (`FOR UPDATE`) and invalidation of prior active tokens.
  - `app/repositories/refresh_token_repository.py`: Added `revoke_other_sessions_for_user` to support `change-password`.
- **Email Provider & Templates:**
  - `app/integrations/email.py`: Implemented `EmailProvider` protocol, `SMTPEmailProvider` (Mailpit/SMTP), `ResendEmailProvider`, `ConsoleEmailProvider`, and Jinja2 rendering helper.
  - `app/integrations/templates/`: Added HTML + text Jinja2 templates for `verify_email`, `welcome`, `password_reset`, and `password_changed`.
- **ARQ Worker & Docker:**
  - `app/workers/tasks.py` & `app/workers/settings.py`: Implemented `send_email_task`, `worker_heartbeat` cron (30s Redis heartbeat), `purge_expired_email_tokens` nightly cron, and `WorkerSettings`.
  - `docker/Dockerfile`, `.dockerignore`, & `docker/docker-compose.yml`: Added multi-stage non-root Dockerfile and `worker` service (`network: host` build) wired to `postgres`, `redis`, and `mailpit`.
  - `app/main.py` & `app/api/deps.py`: Wired `ArqRedis` pool in lifespan and added `get_arq_pool` dependency.
- **Email Auth Endpoints (5, 10–14, 20):**
  - `app/schemas/auth.py`, `app/services/auth_service.py`, `app/api/v1/auth.py`:
    - Updated `POST /auth/register` (#5) to issue a 24h `verify` token and queue `verify_email` after commit.
    - Added `POST /auth/verify-email` (#10), `POST /auth/resend-verification` (#11, rate limited 3/15m -> `429`), `POST /auth/forgot-password` (#12, enumeration-safe `202`), `POST /auth/reset-password` (#13, revokes all sessions), and `POST /auth/change-password` (#14, revokes other sessions).
  - `app/services/user_service.py` & `app/api/v1/users.py`: Updated `PATCH /users/me` (#20) to queue a fresh verification email when email changes.
- **Fixes & Tests:**
  - Fixed double-JSON-encoded `structlog` output in `app/core/logging.py` by using `ProcessorFormatter.wrap_for_formatter`.
  - Added `arq_pool` fixture in `tests/conftest.py` and tests in `tests/unit/test_email_and_worker.py` and `tests/integration/test_email_flows.py`.
- **Checkpoint verification:**
  - `make migrate`: Applied `0004_email_tokens` cleanly.
  - `make up`: Started `tenantforge-postgres`, `tenantforge-redis`, `tenantforge-mailpit`, and `tenantforge-worker` (`arq_worker_started` confirmed in worker logs).
  - `make lint` & `pytest -q --cov=app --cov-report=term-missing`: Passed after final edit (`ruff check`, `ruff format --check` on 61 files, `mypy app` on 45 files, 40 passed in 15.04s, 91% total coverage).
- **Git / GitHub:**
  - Committed Phase 3 to `main`, tagged `v0.3`, and pushed to `origin`.

### 2026-12-05 — Phase 4: Organizations and the Tenant Wall (Completed)
- **Database, Roles & RLS:**
  - `app/db/migrations/versions/0005_create_orgs_and_rls.py` (`0005_orgs_rls`):
    - Created `tf_admin` role (`NOSUPERUSER`, `BYPASSRLS`) for cross-tenant platform paths and narrow `SECURITY DEFINER` function `tf_list_user_organizations(uuid)`.
    - Created `organizations` (global), `roles`, `memberships` (with composite FK `(org_id, role_id) -> roles(org_id, id)`), and `subscriptions` (with partial unique index for one active row per org).
    - Enabled `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` on `roles`, `memberships`, and `subscriptions` with fail-closed `NULLIF(current_setting('app.current_org', true), '')::uuid` policies.
  - Updated `.env.example` `ADMIN_DATABASE_URL` to use `tf_admin`.
- **Permissions, Models, Schemas & Repositories:**
  - `app/core/permissions.py`: Added all 24 fixed permission constants, descriptions, `API_KEY_ALLOWED_PERMISSIONS`, and `SYSTEM_ROLES` (`owner`, `admin`, `member`, `viewer`).
  - Added models (`app/models/organization.py`, `role.py`, `membership.py`, `subscription.py`), `app/schemas/organization.py`, `UserOrganizationListResponse` in `app/schemas/user.py`, and repositories (`organization_repository.py`, `role_repository.py`, `membership_repository.py`, `subscription_repository.py`, plus `PlanRepository.get_by_id`).
- **Tenant Context, RBAC & Endpoints (21, 24, 26–29, 31–32):**
  - `app/db/session.py`: Added `set_tenant_context` (`set_config('app.current_org', ..., true)`) and `get_tenant_db` dependency.
  - `app/api/deps.py`: Added `require_verified_user`, `TenantPrincipal`, `resolve_membership` (returns `404` for non-members/missing/deleted orgs, `403 organization_suspended` for suspended orgs, caches permissions in Redis for 60s), `require(permission)` dependency factory, and `invalidate_org_permission_cache`.
  - `app/services/organization_service.py` & `app/api/v1/organizations.py`: Implemented `POST /organizations` (#26, seeds 4 system roles + owner membership + free subscription in one transaction), `GET /organizations/{org_id}` (#27), `PATCH /organizations/{org_id}` (#28), `DELETE /organizations/{org_id}` (#29, slug confirmation + RBAC cache eviction), `GET /organizations/{org_id}/settings` (#31), and `PATCH /organizations/{org_id}/settings` (#32, timezone/domain/default-role validation).
  - `app/services/user_service.py` & `app/api/v1/users.py`: Implemented `GET /users/me/organizations` (#24) and `DELETE /users/me` (#21, blocked with `409` while owning an active org, otherwise soft-deletes/anonymizes and revokes all sessions).
- **ADR, Tests & Fixes:**
  - `docs/decisions/0001-shared-schema-with-rls.md`: Documented the shared-schema + PostgreSQL RLS architecture decision.
  - `tests/factories.py`: Added `create_verified_user` and `create_org` factory helpers.
  - `tests/integration/test_organizations.py` & `tests/security/test_tenant_isolation.py`: Verified RBAC, org lifecycle, `404` non-member isolation, direct SQL isolation as `tf_app` (context A vs B, empty/unset context -> 0 rows), RLS `WITH CHECK` rejection, and composite FK cross-tenant protection.
  - Fixed `MissingGreenlet` in `OrganizationService.update_organization` by calling `await self._session.refresh(org)` after flush before reading `updated_at`.
- **Checkpoint verification:**
  - `make migrate`: Applied `0005_orgs_rls` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .` (77 files), and `mypy app` (58 source files) passed with 0 issues.
  - `uv run pytest -v --cov=app --cov-report=term-missing`: 51 passed in 22.90s, 92% total coverage.
- **Git / GitHub:**
  - Committed Phase 4 to `main`, tagged `v0.4`, and pushed to `origin`.

### 2026-12-06 — Phase 5: Members, Roles, and Invitations (Completed)
- **Database, Models & Email Templates:**
  - `app/db/migrations/versions/0006_create_invitations.py` (`0006_invitations`): Created `invitations` table with partial unique index for active `(org_id, email)`, composite FK `(org_id, role_id) -> roles(org_id, id) ON DELETE SET NULL (role_id)`, `ENABLE` + `FORCE ROW LEVEL SECURITY`, and `SECURITY DEFINER` lookup functions `tf_get_invitation_by_token_hash(varchar)` and `tf_list_user_invitations(citext)` owned by `tf_admin`.
  - `app/models/invitation.py` (exported in `app/models/__init__.py`) and `app/integrations/templates/`: Added `Invitation` model plus `invitation` and `ownership_transferred` HTML + text Jinja2 templates.
- **Pagination, Plan Limits, Schemas & Repositories:**
  - `app/repositories/pagination.py`: Added reusable keyset cursor encoding/decoding and `reject_unknown_query_params` (`400` on unknown query parameters).
  - `app/services/plan_limits.py`: Added reusable `enforce_plan_count_limit` returning `402 plan_limit_reached` with upgrade hint.
  - Added `app/schemas/role.py`, `app/schemas/member.py`, `app/schemas/invitation.py`, `app/repositories/invitation_repository.py`, and extended `RoleRepository` and `MembershipRepository`.
- **Services & Endpoints (25, 30, 33–49):**
  - `app/services/role_service.py` & `app/api/v1/roles.py`: Implemented `GET /permissions` (#44), `GET /organizations/{org_id}/roles` (#45), `POST /organizations/{org_id}/roles` (#46), `GET /organizations/{org_id}/roles/{role_id}` (#47), `PATCH /organizations/{org_id}/roles/{role_id}` (#48, invalidates RBAC cache), and `DELETE /organizations/{org_id}/roles/{role_id}` (#49, `409` with `member_count` or `pending_invitations`). Enforced anti-escalation, owner-only permission protection, and system-role immutability.
  - `app/services/member_service.py`, `app/api/v1/members.py`, & `app/api/v1/organizations.py`: Implemented `GET /organizations/{org_id}/members` (#33), `GET /organizations/{org_id}/members/{user_id}` (#34), `PATCH /organizations/{org_id}/members/{user_id}` (#35, blocks self-change, owner-change, escalation), `DELETE /organizations/{org_id}/members/{user_id}` (#36, blocks owner removal), `POST /organizations/{org_id}/leave` (#37), and `POST /organizations/{org_id}/transfer-ownership` (#30, password check, atomic role swap, queues emails).
  - `app/services/invitation_service.py`, `app/api/v1/invitations.py`, & `app/api/v1/users.py`: Implemented `POST /organizations/{org_id}/invitations` (#38, domain check, member plan limit, re-invite replacement), `GET /organizations/{org_id}/invitations` (#39), `DELETE /organizations/{org_id}/invitations/{invitation_id}` (#40), `POST /organizations/{org_id}/invitations/{invitation_id}/resend` (#41), `GET /invitations/{token}` (#42), `POST /invitations/{token}/accept` (#43, verified email match + member plan limit), and `GET /users/me/invitations` (#25).
- **Fixes & Tests:**
  - Updated `invitations` composite FK to `ON DELETE SET NULL (role_id)` with `LEFT JOIN roles` in lookups + pending-invitation guard in `RoleService.delete_role`, allowing unused custom roles to be deleted even after historical accepted/revoked invitations exist.
  - Added `tests/integration/test_roles_members_invitations.py` and expanded `tests/security/test_tenant_isolation.py` to cover `invitations` RLS and `/roles`, `/members`, `/invitations` cross-tenant `404` isolation.
- **Checkpoint verification:**
  - `make migrate`: Applied `0006_invitations` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .` (92 files), and `mypy app` (72 source files) passed with 0 issues.
  - `uv run pytest -v --cov=app --cov-report=term-missing`: 55 passed in 51.17s, 91% total coverage.
- **Git / GitHub:**
  - Committed Phase 5 to `main`, tagged `v0.5`, and pushed to `origin`.

### 2026-12-06 — Phase 6: The Sample Product — Projects & Tasks (Completed)
- **Database & Models:**
  - `app/db/migrations/versions/0007_create_projects_and_tasks.py` (`0007_projects_tasks`): Created `projects` and `tasks` tables with composite FK `(org_id, project_id) -> projects(org_id, id)` (`ON DELETE CASCADE`), `(org_id, created_at DESC, id DESC)` keyset indexes, partial active-project index, and `ENABLE` + `FORCE ROW LEVEL SECURITY` policies.
  - Added `app/models/project.py` and `app/models/task.py` (exported in `app/models/__init__.py`).
- **Generic Keyset Pagination, Schemas & Repositories:**
  - `app/repositories/pagination.py`: Added generic typed `paginate_keyset` helper supporting `datetime` and string sort keys with deterministic `(sort_col, id)` cursors.
  - Added `app/schemas/project.py`, `app/schemas/task.py`, `app/repositories/project_repository.py`, and `app/repositories/task_repository.py`.
- **Services & Endpoints (56–69):**
  - `app/services/project_service.py` & `app/api/v1/projects.py`: Implemented `POST /organizations/{org_id}/projects` (#56, plan limit check -> `402`), `GET /projects` (#57, keyset pagination, status/name filters, sort), `GET /projects/{project_id}` (#58, task counts), `PATCH /projects/{project_id}` (#59), `DELETE /projects/{project_id}` (#60, cascades tasks), `POST /projects/{project_id}/archive` (#61, makes tasks read-only), and `POST /projects/{project_id}/restore` (#62).
  - `app/services/task_service.py` & `app/api/v1/tasks.py`: Implemented `POST /projects/{project_id}/tasks` (#63), `GET /projects/{project_id}/tasks` (#64), `GET /tasks` (#65, cross-project filters by project, assignee, status, priority, due date, search), `GET /tasks/{task_id}` (#66), `PATCH /tasks/{task_id}` (#67), `DELETE /tasks/{task_id}` (#68), and `POST /tasks/{task_id}/assign` (#69, validates same-org active membership -> `422`).
  - Mounted `projects` and `tasks` routers in `app/api/v1/router.py`.
- **Tests:**
  - `tests/integration/test_projects_and_tasks.py`: Verified project CRUD, `402` project plan limit, archive read-only lock & restore, cascade delete, task assignment (`422` for non-members), filters, and 1,000-row keyset pagination (10 pages x 100, 0 duplicates/skips).
  - `tests/security/test_tenant_isolation.py`: Expanded RLS SQL and `404` API isolation checks to `projects` and `tasks`, and proved the composite FK blocks attaching a task in Org A to Org B's project.
- **Checkpoint verification:**
  - `make migrate`: Applied `0007_projects_tasks` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .` (104 files), and `mypy app` (83 source files) passed with 0 issues.
  - `uv run pytest -v --cov=app --cov-report=term-missing`: 59 passed in 78.89s, 92% total coverage.
- **Git / GitHub:**
  - Committed Phase 6 to `main`, tagged `v0.6`, and pushed to `origin`.

### 2026-12-07 — Phase 7: API Keys and Unified Principals (Completed)
- **Database, Models, Security & Templates:**
  - `app/db/migrations/versions/0008_create_api_keys.py` (`0008_api_keys`): Created `api_keys` table with unique `prefix` & `key_hash`, partial active indexes, `ENABLE` + `FORCE ROW LEVEL SECURITY`, and `SECURITY DEFINER` `tf_lookup_api_key_by_prefix(varchar)` owned by `tf_admin`.
  - Added `app/models/api_key.py` (exported in `app/models/__init__.py`) and `app/integrations/templates/api_key_created.*` Jinja2 templates.
  - `app/core/security.py`: Added `generate_api_key` (`tf_live_<8>_<32>`) and `parse_api_key_prefix`.
- **Unified Principal & `X-API-Key` Auth:**
  - `app/api/deps.py`: Extended `Principal` and `get_current_principal` to accept `X-API-Key` (`APIKeyHeader`) alongside Bearer JWTs, added `UserPrincipal` / `get_current_user_principal` for user-only endpoints, added 60-second Redis-throttled `last_used_at` updates, rejected cross-org API keys with `403`, and added `allow_api_key` flag on `require(permission, allow_api_key=...)`.
  - Updated `app/api/v1/projects.py` (#56–62) and `app/api/v1/tasks.py` (#63–69) with `allow_api_key=True`; kept `auth.py`, `users.py`, `organizations.py`, `members.py`, `invitations.py`, `roles.py`, and `api_keys.py` user-only.
- **Schemas, Repository, Service & Endpoints (50–55):**
  - Added `app/schemas/api_key.py`, `app/repositories/api_key_repository.py`, `app/services/api_key_service.py`, and `app/api/v1/api_keys.py` (mounted in `app/api/v1/router.py`).
  - Implemented `POST /api-keys` (#50, plan limit check -> `402`, notification email), `GET /api-keys` (#51), `GET /api-keys/{key_id}` (#52), `PATCH /api-keys/{key_id}` (#53), `POST /api-keys/{key_id}/rotate` (#54, 24-hour old-key grace period), and `DELETE /api-keys/{key_id}` (#55, immediate revocation).
- **Tests:**
  - Extended `tests/unit/test_security.py`, added `tests/integration/test_api_keys.py`, and expanded `tests/security/test_tenant_isolation.py` to cover `api_keys` RLS and prove an API key of Org A is rejected with `403` on Org B's path.
- **Checkpoint verification:**
  - `make migrate`: Applied `0008_api_keys` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .` (111 files), and `mypy app` (89 source files) passed with 0 issues.
  - `uv run pytest -v --cov=app --cov-report=term-missing`: 63 passed in 87.27s, 92% total coverage.
- **Git / GitHub:**
  - Committed Phase 7 to `main`, tagged `v0.7`, and pushed to `origin`.

### 2026-12-08 — Phase 8: Rate Limits, Usage, and Billing (Completed)
- **Database, Models, Metrics & ADR:**
  - `app/db/migrations/versions/0009_create_usage_daily.py` (`0009_usage_daily`): Created `usage_daily` table with `UNIQUE NULLS NOT DISTINCT (org_id, day, metric, api_key_id)` (`uq_usage_daily_bucket`), `ENABLE` + `FORCE ROW LEVEL SECURITY` (`tenant_isolation`), and `tf_migrator`/`tf_app`/`tf_admin` grants.
  - Added `app/models/usage_daily.py` (exported in `app/models/__init__.py`) and `app/integrations/templates/plan_changed.{html,txt}.j2` templates.
  - Added `docs/decisions/0003-redis-rate-limiting.md` and Prometheus counters (`RATE_LIMIT_REJECTIONS`, `RATE_LIMIT_REDIS_ERRORS`, `PLAN_LIMIT_REJECTIONS`, `LOGIN_FAILURES`) in `app/core/metrics.py` (wired into `rate_limit.py`, `plan_limits.py`, `auth_service.py`).
- **Three-Layer Rate Limiting & Usage Metering:**
  - `app/core/rate_limit.py` & `app/api/v1/auth.py`: Implemented atomic Redis Lua token bucket (`check_token_bucket`), fail-closed `10 rpm` per-IP protection (`enforce_auth_rate_limit`) on public auth routes (`/register`, `/login`, `/refresh`, `/verify-email`, `/resend-verification`, `/forgot-password`, `/reset-password`).
  - `app/api/deps.py` & `app/main.py`: Resolved `TenantPrincipal.plan`, enforced fail-open per-key (`plan_rpm // 2`) and per-org (`plan_rpm`) rate limits returning `X-RateLimit-*` + `Retry-After` headers, enforced monthly request quota (`402 plan_limit_reached`, exempting `usage:read`/`billing:read`/`billing:manage`), and added `RateLimitAndUsageMiddleware` recording `api_requests` and `api_errors` (`>= 400`).
  - `app/core/usage_metering.py`, `app/services/project_service.py`, `app/services/task_service.py`: Recorded `projects_created` and `tasks_created` counters; updated `/projects` and `/tasks` creation routes to inject Redis.
- **Usage, Limits, Billing & Worker Crons (Endpoints 70–77):**
  - Added `app/schemas/usage.py`, `app/repositories/usage_repository.py`, `app/services/usage_service.py`, and `app/api/v1/usage.py` (`GET /usage`, `GET /usage/daily`, `GET /usage/by-api-key`, `GET /limits` with `allow_api_key=True`, combining persisted DB rows with unflushed Redis buckets).
  - Added `app/schemas/billing.py`, `app/services/billing_service.py`, and `app/api/v1/billing.py` (`GET /subscription`, `PUT /subscription` with `409` `violations` downgrade check and `plan_changed` email, `POST /subscription/cancel`, `POST /subscription/resume`). Mounted both routers in `app/api/v1/router.py`.
  - `app/workers/tasks.py` & `app/workers/settings.py`: Added 1-minute `rollup_usage_counters` cron (`flush_usage_to_db` using `pop_dirty_usage_buckets` + `UPSERT` under RLS) and daily `00:05` `process_subscription_periods` cron (`roll_expired_subscriptions` using `admin_session_factory`).
- **Tests:**
  - Added `tests/unit/test_rate_limit_and_metering.py`, `tests/integration/test_usage_and_billing.py`, and expanded `tests/security/test_tenant_isolation.py` with `usage_daily` RLS and cross-tenant `404` checks for `/usage*`, `/limits`, and `/subscription*`.
- **Checkpoint verification:**
  - `make migrate`: Applied `0009_usage_daily` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .` (126 files), and `mypy app` (101 source files) passed with 0 issues.
  - `uv run pytest -v --cov=app --cov-report=term-missing`: 76 passed in 97.70s, 92% total coverage.
- **Git / GitHub:**
  - Committed Phase 8 to `main`, tagged `v0.8`, and pushed to `origin`.

### 2026-12-08 — Phase 9: Audit Logs, Outbox, and Webhooks (Completed)
- **Database, Models, Security, SSRF & ADR:**
  - `app/db/migrations/versions/0010_create_audit_logs.py` (`0010_audit_logs`): Created append-only `audit_logs` table with `SELECT, INSERT` grants for `tf_app`, `ENABLE` + `FORCE ROW LEVEL SECURITY` (`tenant_isolation` allowing platform-level `org_id IS NULL` inserts), and `trg_audit_logs_append_only` (`tf_prevent_audit_log_mutation`) blocking `UPDATE` and unauthorized `DELETE`.
  - `app/db/migrations/versions/0011_create_outbox_and_webhooks.py` (`0011_outbox_webhooks`): Created `outbox_events` (unprocessed partial index), `webhook_endpoints` (with `(org_id, id)` unique constraint + RLS), and `webhook_deliveries` (composite FK `(org_id, endpoint_id)` + due-retry index + RLS).
  - Added `AuditLog`, `OutboxEvent`, `WebhookEndpoint`, `WebhookDelivery` models (exported in `app/models/__init__.py`) and `app/integrations/templates/webhook_disabled.{html,txt}.j2` templates.
  - `app/core/security.py`, `app/core/ssrf.py`, `docs/decisions/0004-outbox-for-webhooks.md`: Added Fernet encryption (`encrypt_secret`/`decrypt_secret`), HMAC-SHA256 signing & 5-minute replay verification (`compute_webhook_signature`/`verify_webhook_signature`), SSRF validation (`validate_webhook_url` blocking loopback/private/link-local IPs & non-HTTPS outside dev/test), and ADR 0004.
- **Audit Logging, Outbox & Webhooks (Endpoints 78–89):**
  - `app/services/audit_service.py`, `app/repositories/audit_repository.py`, `app/api/v1/audit_logs.py`: Added `record_audit_event` (with recursive secret redaction), `record_outbox_event`, and endpoints `GET /audit-logs` (#78), `GET /audit-logs/{log_id}` (#79), and streaming CSV `GET /audit-logs/export` (#80).
  - Wired `record_audit_event` and `record_outbox_event` into `AuthService`, `OrganizationService`, `MemberService`, `RoleService`, `InvitationService`, `ApiKeyService` (+ `deps.py` new-IP detection), `ProjectService`, `TaskService`, `BillingService`, and `WebhookService`.
  - `app/services/webhook_service.py`, `app/repositories/webhook_repository.py`, `app/api/v1/webhooks.py`: Implemented endpoints #81–89 (`POST /webhooks` with plan limit & SSRF check, `GET`, `GET /{id}` with health summary, `PATCH`, `DELETE`, `POST /test`, `POST /rotate-secret`, `GET /deliveries`, `POST /deliveries/{delivery_id}/redeliver`).
  - `app/workers/tasks.py` & `app/workers/settings.py`: Added `process_outbox_events` (10s cron), `deliver_webhook_task` (HMAC signing, `follow_redirects=False`, 10s timeout, retry schedule `1m/5m/30m/2h/12h`, auto-disable + owner email at 20 failures), `process_due_webhook_retries`, and nightly `purge_expired_audit_logs` cron.
- **Receiver Script, Docs & Tests:**
  - Added `scripts/webhook_receiver.py` and Python/Node signature verification examples in `README.md`.
  - Added `tests/unit/test_webhooks_and_audit.py`, `tests/integration/test_audit_and_webhooks.py`, and expanded `tests/security/test_tenant_isolation.py` (`audit_logs`, `webhook_endpoints`, `webhook_deliveries` RLS, cross-tenant `404`s, and `UPDATE`/`DELETE` rejection on `audit_logs`).
- **Checkpoint verification:**
  - `make migrate`: Applied `0010_audit_logs` and `0011_outbox_webhooks` cleanly.
  - `make lint`: `ruff check .`, `ruff format --check .` (146 files), and `mypy app` (117 source files) passed with 0 issues.
  - `uv run pytest -v --cov=app --cov-report=term-missing`: 98 passed in 100.36s, 91% total coverage.
- **Git / GitHub:**
  - Committed Phase 9 to `main`, tagged `v0.9`, and pushed to `origin`.
