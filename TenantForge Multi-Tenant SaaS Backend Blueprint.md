# TenantForge: Multi-Tenant SaaS Backend

Complete Project Blueprint, Architecture and Build Guide

Portfolio Project 1 of 2 | Stack: Python 3.12, FastAPI, PostgreSQL 16, Redis 7

## How to use this document

This is a finished set of decisions. Every technology, table, endpoint, rule and build step has already been chosen, so you never have to stop and wonder what to do next. Read Parts 1 to 7 once (about 45 minutes) to understand the whole system. Then go to Part 10, the Build Plan, and follow it phase by phase. Every phase ends with a checkpoint. Do not move to the next phase until the checkpoint passes. The checkpoints are what turn this from a pile of code into a solid portfolio project.

What is inside:

- Part 1: What you are building and why it impresses reviewers
- Part 2: Final technology decisions
- Part 3: Architecture and request lifecycle
- Part 4: Repository structure
- Part 5: Multi-tenancy design (the heart of the project)
- Part 6: Data model
- Part 7: Core subsystems (auth, RBAC, API keys, rate limiting, metering, audit, webhooks, billing)
- Part 8: Complete endpoint catalogue (70+ endpoints)
- Part 9: Request and response examples, conventions, error format
- Part 10: Step by step Build Plan with checkpoints
- Part 11: Security, testing, CI/CD, deployment, observability
- Part 12: README, portfolio presentation and interview talking points

## Part 1. What you are building

### 1.1 The one paragraph version

TenantForge is the backend platform that every B2B software company needs before it can sell to its first customer. Many separate organizations (tenants) use one shared system. Each organization has its own users, roles, API keys, data, usage limits, billing plan and audit trail, and no organization can ever see another organization's data. On top of that platform sits a deliberately simple sample product (projects and tasks) so that the platform features have something real to protect.

Think of it as a small mix of Auth0 (identity), Stripe (plans and usage metering), Datadog (audit and metrics) and a basic project management tool, built as one clean API.

### 1.2 Why this project and not another

Most junior backend portfolios contain a todo API with login. A reviewer can build that in an afternoon, so it proves nothing. TenantForge proves the things that companies actually struggle to hire for:

- You understand tenant isolation and can enforce it in the database itself, not only in application code.
- You can design authentication properly: short-lived access tokens, rotating refresh tokens, reuse detection, session management, optional two-factor authentication.
- You can design authorization properly: roles, permissions, custom roles per organization.
- You can build machine access: hashed API keys with scopes, rate limits and usage metering.
- You think about operations: audit logs, webhooks with retries and signatures, health checks, metrics, structured logs.
- You can ship: Docker, CI, migrations, tests, a live deployment.

### 1.3 The actors

| Actor | Description | Example actions |
| --- | --- | --- |
| Platform admin | You, the operator of the whole system. A flag on the user record. | Suspend an organization, view platform statistics |
| Owner | Creator of an organization. Exactly one per organization. | Delete the organization, transfer ownership, change plan |
| Admin | Manages people and settings. | Invite members, manage roles, create API keys |
| Member | Normal working user. | Create and edit projects and tasks |
| Viewer | Read-only user. | List and read projects and tasks |
| API client | A machine using an API key instead of a login. | Read and write projects within the key's scopes |

### 1.4 Sample product domain

The sample product is Projects and Tasks. A project belongs to an organization, and a task belongs to a project. This is intentionally boring. The goal is that a reviewer's attention goes to the platform features, not to a clever domain. Every business endpoint in the system goes through the same pipeline of authentication, tenant resolution, permission check, rate limit, metering and audit, so the sample domain also acts as the test bed for the whole platform.

### 1.5 Goals

1. At least 70 documented endpoints (the catalogue in Part 8 has 80).
2. Tenant isolation enforced by PostgreSQL Row Level Security, with automated tests that try to break it.
3. Authentication with access tokens (15 minutes), rotating refresh tokens (30 days) and reuse detection.
4. Custom roles and fine grained permissions per organization.
5. API keys with scopes, hashed at rest, rotatable.
6. Per organization rate limiting and usage metering backed by Redis.
7. Immutable audit log of every sensitive action.
8. Outbound webhooks with HMAC signatures, retries and delivery history.
9. Plans and limits (free, pro, business) enforced at request time.
10. Test coverage of at least 85 percent, CI on every push, a live deployment, a professional README.

### 1.6 Non goals (what you will not build)

- No frontend. The API and its Swagger documentation are the product. (An optional simple dashboard is listed at the end as a bonus.)
- No real payment processing. Billing is simulated with plans and subscription state. Real card handling would add risk without adding backend skill.
- No microservices. One modular monolith plus one worker process. This is the correct engineering choice at this scale and you will be able to defend it in interviews.
- No Kubernetes. Docker Compose locally, Fly.io in production.

### 1.7 Definition of success

A stranger can clone the repository, run one command, open the Swagger page, register, create an organization, invite a user, create an API key, call the API with it, hit a rate limit, see the usage count change, and read the audit log, all in under ten minutes without asking you anything. That experience is what the whole project is built around.

## Part 2. Final technology decisions

All choices below are final. The reason column is also your interview answer when someone asks why you chose it.

| Area | Decision | Reason |
| --- | --- | --- |
| Language | Python 3.12 | Fast to write, strong typing with type hints, same language as the RAG project so your depth shows |
| Web framework | FastAPI | Async, automatic OpenAPI docs, dependency injection fits tenant and permission checks perfectly |
| Validation | Pydantic v2 | Strict request and response schemas, fast, integrated with FastAPI |
| ORM | SQLAlchemy 2.0 (async) with asyncpg | Industry standard, full control over transactions and raw SQL when needed |
| Migrations | Alembic | Versioned schema changes, including RLS policies written as SQL |
| Database | PostgreSQL 16 | Row Level Security, JSONB, partial indexes, strong transactions |
| Cache, limits, queue | Redis 7 | Rate limiting, token blacklists, job queue, idempotency |
| Background jobs | ARQ | Async native job queue on Redis, simple to run and reason about |
| Password hashing | argon2-cffi (Argon2id) | Current best practice, resistant to GPU attacks |
| Tokens | PyJWT with HS256 for access tokens, random opaque strings for refresh tokens | Short lived stateless access, revocable stateful refresh |
| Two factor | pyotp (TOTP) | Standard authenticator app support |
| Email | Adapter interface; Mailpit locally, Resend in production | Real email flows without cost, swappable provider |
| Logging | structlog (JSON logs with request id) | Searchable logs, ready for any log platform |
| Metrics | prometheus-fastapi-instrumentator | Standard metrics endpoint |
| Packaging | uv with pyproject.toml | Fast, reproducible installs |
| Lint and types | ruff, mypy (strict on app code) | Quality gate in CI |
| Testing | pytest, pytest-asyncio, httpx AsyncClient, testcontainers | Real Postgres and Redis in tests, no fragile mocks |
| Containers | Docker multi stage, Docker Compose | One command setup |
| CI | GitHub Actions | Lint, type check, tests, build image, on every push |
| Hosting | Fly.io (API and worker), Neon (Postgres), Upstash (Redis) | Free or very cheap tiers that support everything needed |

### 2.1 Versioning and conventions

- All routes live under /api/v1. A future breaking change becomes /api/v2.
- IDs are UUIDv7 (time ordered) generated in the application, so they are index friendly and not guessable.
- All timestamps are timestamptz in UTC, serialized as ISO 8601.
- JSON field names use snake\_case.
- Money amounts (plan prices) are integers in the smallest currency unit.

## Part 3. Architecture

### 3.1 The shape of the system

The system is a modular monolith with two processes that share one codebase:

1. The API process (FastAPI under Uvicorn). Handles all HTTP requests.
2. The worker process (ARQ). Sends emails, delivers webhooks, rolls up usage, purges expired data on a schedule.

They share two stores: PostgreSQL (system of record) and Redis (fast state and the job queue).

### 3.2 Layers inside the code

Code is organised in four layers. A layer may only call the layer below it.

| Layer | Responsibility | Rule |
| --- | --- | --- |
| Routers | HTTP only: parse request, call a service, shape the response | No business logic, no SQL |
| Services | Business rules, permission checks beyond the basics, transactions, emitting audit events and webhooks | No HTTP objects |
| Repositories | Database queries for one aggregate | No business rules |
| Models and schemas | SQLAlchemy models and Pydantic schemas | No behaviour beyond validation |

This separation makes services testable without HTTP and keeps the router files short and readable.

### 3.3 Request lifecycle

Every authenticated request passes through the same ordered pipeline. Memorise this, it is the best diagram in your README.

1. Request ID middleware assigns or reads X-Request-ID and binds it to all log lines.
2. Access log middleware records method, path, status and duration when the response finishes.
3. Authentication dependency reads the Authorization header. A Bearer JWT identifies a user. An X-API-Key header identifies an API key. Either produces a Principal object (who, which organization if a key, which scopes).
4. Tenant resolution dependency reads org\_id from the path, loads the membership (or the API key's organization), and rejects the request if the principal does not belong to that organization or the organization is suspended.
5. Database session dependency opens a transaction and runs set\_config('app.current\_org', org\_id, true). From this moment the database itself only shows rows of this organization.
6. Permission dependency checks that the principal's role (or key scopes) includes the permission the route declares, for example projects:write.
7. Rate limit dependency checks the organization and principal counters in Redis and rejects with 429 and Retry-After when exceeded.
8. Plan limit check (only on create endpoints) compares current counts with the organization's plan limits and rejects with 402 or 403 when exceeded.
9. The handler runs through the service and repositories.
10. The service writes an audit log row in the same transaction and queues webhook events after commit.
11. A usage event is recorded in Redis counters (flushed to the database by the worker).
12. The response is serialized, with rate limit headers attached.

### 3.4 Transaction and failure rules

- One request equals one database transaction. Commit at the end, roll back on any exception.
- Webhooks and emails are enqueued only after the transaction commits, using an outbox style table so a crash between commit and enqueue never loses an event.
- All external effects are idempotent. A retried job must never send two emails or double charge usage.

## Part 4. Repository structure

Name the repository tenantforge. Use this exact layout from day one.

```
tenantforge/
  app/
    main.py                 # FastAPI app factory, middleware, router mounting
    core/
      config.py             # Settings from environment (pydantic-settings)
      security.py           # hashing, JWT, token generation
      logging.py            # structlog setup
      errors.py             # exception classes and handlers
      permissions.py        # permission constants and default role map
    db/
      base.py               # declarative base, UUID and timestamp mixins
      session.py            # engine, session factory, tenant context
      migrations/           # Alembic versions
    models/                 # SQLAlchemy models, one file per aggregate
    schemas/                # Pydantic request and response schemas
    repositories/           # DB access per aggregate
    services/               # business logic per aggregate
    api/
      deps.py               # auth, tenant, permission, rate limit dependencies
      v1/
        auth.py users.py organizations.py members.py invitations.py
        roles.py api_keys.py projects.py tasks.py usage.py billing.py
        audit.py webhooks.py admin.py health.py
    workers/
      settings.py           # ARQ worker settings and cron schedule
      tasks.py              # email, webhook delivery, usage rollup, cleanup
    integrations/
      email.py              # provider adapter
  tests/
    unit/ integration/ security/ conftest.py
  docs/
    architecture.md  decisions/ (ADR files)  postman_collection.json
  docker/ Dockerfile docker-compose.yml
  .github/workflows/ci.yml
  pyproject.toml  alembic.ini  Makefile  README.md
```

Also create a docs/decisions folder and write short Architecture Decision Records (one page each) for the five biggest choices: shared schema with RLS, refresh token rotation, outbox for webhooks, Redis rate limiting, ARQ over Celery. These ADRs are a strong signal of seniority.

## Part 5. Multi-tenancy design

This is the most important part of the project. Spend extra time here.

### 5.1 The three possible strategies

| Strategy | How it works | Pros | Cons |
| --- | --- | --- | --- |
| Database per tenant | Each organization gets its own database | Strongest isolation | Expensive, migrations across thousands of databases, hard to operate |
| Schema per tenant | One database, one schema per organization | Good isolation | Migrations multiply, connection and catalog bloat |
| Shared schema with tenant column | All tenants in the same tables, every row has org\_id | Cheapest, simplest migrations, scales to many small tenants | Isolation depends on discipline unless the database enforces it |

### 5.2 The decision

Shared schema with an org\_id column on every tenant owned table, enforced by PostgreSQL Row Level Security (RLS). This is how most real SaaS products start, and RLS removes the main weakness (a developer forgetting a WHERE clause) because the database refuses to return other tenants' rows even if the application code is wrong.

### 5.3 How RLS is wired in

1. Two database roles exist. tf\_migrator owns the tables and runs migrations. tf\_app is the role the API uses at runtime. tf\_app has no BYPASSRLS privilege and is not a superuser, so policies always apply to it.
2. Every tenant owned table gets ENABLE ROW LEVEL SECURITY and FORCE ROW LEVEL SECURITY.
3. Every such table gets a policy:

```
CREATE POLICY tenant_isolation ON projects
  USING (org_id = current_setting('app.current_org', true)::uuid)
  WITH CHECK (org_id = current_setting('app.current_org', true)::uuid);
```

4. At the start of every request transaction the session runs set\_config('app.current\_org', '\<org uuid>', true). The third argument true makes it local to the transaction, so a pooled connection can never leak one tenant's context into the next request.
5. If no organization is set, current\_setting returns null and the policy matches nothing. Forgetting to set context fails closed (returns no rows), never open.

### 5.4 Which tables are tenant owned

Tenant owned (RLS enabled): memberships, roles, invitations, api\_keys, projects, tasks, usage\_daily, audit\_logs, webhook\_endpoints, webhook\_deliveries, subscriptions.

Global (no RLS): users, refresh\_tokens, email\_tokens, plans, organizations (access controlled in code by membership), outbox\_events (system only).

### 5.5 Extra protections

- Composite foreign keys. Tasks reference projects with (org\_id, project\_id) so a task can never point at another tenant's project even through a bug.
- Every index on a tenant table starts with org\_id, which keeps per tenant queries fast and is also what the planner needs under RLS.
- Background jobs set the tenant context themselves at the start of each job. A job without context sees nothing.
- Cross tenant platform queries (admin endpoints) use a dedicated, audited code path with a separate connection role, never the normal request session.

### 5.6 Isolation test suite (mandatory)

Create tests/security/test\_tenant\_isolation.py containing at least these cases, each run against every tenant owned table and endpoint:

- User of organization A requests an object id belonging to organization B and receives 404 (not 403, so existence is not leaked).
- User of A lists a collection and sees zero items of B even when B has thousands.
- Direct SQL as tf\_app with context A cannot select B's rows.
- Direct SQL as tf\_app with no context returns zero rows.
- Inserting a row with a different org\_id than the context fails the WITH CHECK clause.
- An API key of A cannot be used on a path with B's org\_id.

The screenshot of this test file passing is the best single image you can put in your README.

## Part 6. Data model

The model below is final. Every table has id (UUIDv7 primary key), created\_at and updated\_at unless noted.

| Table | Key columns | Notes |
| --- | --- | --- |
| users | email (unique, citext), password\_hash, full\_name, email\_verified\_at, is\_platform\_admin, mfa\_secret\_encrypted, mfa\_enabled, status, last\_login\_at | Global. Soft delete by status = deleted plus anonymisation |
| refresh\_tokens | user\_id, token\_hash, family\_id, parent\_id, expires\_at, revoked\_at, replaced\_by\_id, user\_agent, ip\_address, last\_used\_at | One row per issued token. family\_id groups a rotation chain for reuse detection |
| email\_tokens | user\_id, purpose (verify, reset), token\_hash, expires\_at, used\_at | Single use, hashed |
| organizations | name, slug (unique), owner\_id, plan\_id, status (active, suspended, deleted), settings (jsonb), deleted\_at | Global table, access guarded by membership |
| memberships | org\_id, user\_id, role\_id, status, joined\_at | Unique (org\_id, user\_id) |
| roles | org\_id, name, description, permissions (text array), is\_system | System roles (owner, admin, member, viewer) are seeded per organization and cannot be deleted |
| invitations | org\_id, email, role\_id, token\_hash, invited\_by, expires\_at, accepted\_at, revoked\_at | 7 day expiry |
| api\_keys | org\_id, name, prefix, key\_hash, scopes (text array), created\_by, last\_used\_at, expires\_at, revoked\_at | Full key shown once. Format tf\_live\_<8 char prefix>\_<32 char secret> |
| projects | org\_id, name, description, status, created\_by, archived\_at | Index (org\_id, created\_at desc) |
| tasks | org\_id, project\_id, title, description, status, priority, assignee\_id, due\_date, created\_by | Composite FK to projects |
| plans | code (free, pro, business), name, price\_cents, limits (jsonb) | Global seed data |
| subscriptions | org\_id, plan\_id, status, current\_period\_start, current\_period\_end, cancel\_at\_period\_end | History kept, one active row |
| usage\_daily | org\_id, day, metric, count, api\_key\_id (nullable) | Unique (org\_id, day, metric, api\_key\_id) |
| audit\_logs | org\_id, actor\_type, actor\_id, action, resource\_type, resource\_id, metadata (jsonb), ip\_address, request\_id, created\_at | Append only. No update or delete grants for tf\_app |
| webhook\_endpoints | org\_id, url, secret\_encrypted, events (text array), is\_active | Max 10 per organization |
| webhook\_deliveries | org\_id, endpoint\_id, event\_type, payload (jsonb), status, attempts, next\_attempt\_at, response\_status, last\_error | Delivery history |
| outbox\_events | event\_type, payload, created\_at, processed\_at | Written in the same transaction as the change |

### 6.1 Plan limits (seed data)

| Limit | Free | Pro | Business |
| --- | --- | --- | --- |
| Members | 3 | 25 | 200 |
| Projects | 3 | 100 | 1000 |
| API keys | 1 | 10 | 50 |
| Requests per minute (per organization) | 60 | 600 | 3000 |
| Requests per month | 10,000 | 500,000 | 5,000,000 |
| Webhook endpoints | 1 | 5 | 10 |
| Audit log retention (days) | 7 | 90 | 365 |
| Price per month (cents) | 0 | 2900 | 9900 |

### 6.2 Indexing rules

- Every foreign key is indexed.
- Lists use keyset pagination, so index (org\_id, created\_at desc, id desc) on projects, tasks and audit\_logs.
- Partial indexes for active rows, for example api\_keys where revoked\_at is null.
- Unique constraints are real database constraints, never only application checks.

## Part 7. Core subsystems

Each subsystem below is specified precisely enough to implement without further decisions.

### 7.1 Authentication

**Registration.** Validate the email format, enforce a password policy (minimum 10 characters, not in a bundled list of the 1,000 most common passwords, not equal to the email). Hash with Argon2id. Create the user, create a hashed email verification token valid for 24 hours, and queue the verification email. A user may log in before verifying, but cannot create an organization or accept an invitation until the email is verified.

**Login.** Compare in constant time and always return the same generic error for a wrong email or wrong password. Count failures in Redis per email and per IP. After 5 failures in 15 minutes return 429 with a Retry-After header. On success, create a session and return an access token and a refresh token. If the user has two factor enabled, return mfa\_required with a short lived (5 minute) mfa\_token instead, and finish the login at POST /auth/mfa/login.

**Access token.** A JWT valid for 15 minutes. Claims: sub (user id), sid (session id), jti, iat, exp, adm (platform admin flag). Nothing about organizations or roles goes into the token, because roles change and must be read fresh from the database on each request.

**Refresh token.** A 256 bit random value, base64url encoded, shown once, stored only as a SHA-256 hash. Valid 30 days. Every use of a refresh token rotates it: the old one is marked revoked and replaced by a new one in the same family.

**Reuse detection.** If a refresh token that was already rotated is presented again, someone has stolen it. Revoke the entire family (the whole session), write a security audit event, and return 401. This is a famous production technique and an excellent interview topic.

**Logout.** Revokes the current family and adds the access token's sid to a Redis denylist for 15 minutes, so the access token stops working immediately instead of at expiry. Logout all revokes every family of the user.

**Password reset.** Forgot password always returns 202 regardless of whether the email exists (prevents account enumeration). The reset token lives 30 minutes, is single use, and on success all sessions of the user are revoked.

**Two factor (TOTP).** Setup generates a secret (stored encrypted with a key from the environment) and a provisioning URI for QR codes, plus 10 one time recovery codes (hashed). Confirm activates it after the user submits one valid code. Disable requires the password and a valid code.

**Sessions.** One refresh token family equals one session. Users can list sessions (device, IP, last used) and revoke any of them.

### 7.2 Authorization (RBAC)

Permissions are strings in the form resource:action. The full list is fixed in app/core/permissions.py:

org:read, org:update, org:delete, org:transfer, members:read, members:invite, members:update, members:remove, roles:read, roles:manage, apikeys:read, apikeys:manage, projects:read, projects:write, projects:delete, tasks:read, tasks:write, tasks:delete, usage:read, billing:read, billing:manage, audit:read, webhooks:read, webhooks:manage.

Four system roles are seeded for every new organization:

| Role | Permissions |
| --- | --- |
| owner | All permissions |
| admin | All except org:delete and org:transfer |
| member | org:read, members:read, roles:read, projects:read, projects:write, tasks:read, tasks:write, tasks:delete, usage:read |
| viewer | org:read, members:read, roles:read, projects:read, tasks:read |

Custom roles are created by anyone holding roles:manage. Hard rules the service layer must enforce:

- No privilege escalation. You can only grant permissions that you yourself hold.
- Custom roles can never contain org:delete or org:transfer.
- System roles cannot be edited or deleted.
- An organization always has exactly one owner. Ownership changes only through the transfer endpoint.
- A role in use by members cannot be deleted (409 with the member count).
- You cannot change your own role.

Routes declare their requirement with a dependency, for example Depends(require('projects:write')). The dependency receives the Principal, loads the permission set (cached in Redis for 60 seconds per membership, invalidated when a role or membership changes) and answers 403 with code permission\_denied when missing.

### 7.3 API keys

- Format: tf\_live\_ followed by an 8 character public prefix, an underscore, then a 32 character random secret. Example: tf\_live\_a1b2c3d4\_Zk3...
- The full key is returned exactly once at creation or rotation. The database stores the prefix (plain, indexed) and a SHA-256 hash of the full key. The secret has high entropy, so a fast hash is correct here, unlike passwords.
- Lookup: find by prefix, compare the hash with a constant time function.
- Scopes are a subset of the resource permissions only (projects:read, projects:write, projects:delete, tasks:read, tasks:write, tasks:delete, usage:read). Keys can never hold members, roles, apikeys, billing, audit or webhook permissions.
- Optional expiry date. Expired or revoked keys return 401.
- last\_used\_at is updated at most once a minute per key (Redis throttle) to avoid a write on every request.
- Rotation creates a new key and sets the old key to expire 24 hours later, giving clients a grace period.
- Usage is metered per key so the owner can see which integration is consuming quota.

### 7.4 Rate limiting

Rate limits use a token bucket implemented as a Lua script in Redis, so the check and update are atomic and safe across multiple API instances.

| Layer | Key | Limit |
| --- | --- | --- |
| Authentication endpoints | IP address | 10 requests per minute |
| Per API key | key id | Plan requests per minute divided by 2, so one key cannot starve the organization |
| Per organization | org id | Plan requests per minute |

Every response carries X-RateLimit-Limit, X-RateLimit-Remaining and X-RateLimit-Reset. A blocked request returns 429 with Retry-After. If Redis is unreachable, general endpoints fail open (log an error and increment a metric) while authentication endpoints fail closed.

### 7.5 Usage metering and plan enforcement

- Each request increments Redis counters keyed org:day:metric with HINCRBY. Metrics: api\_requests, api\_errors, projects\_created, tasks\_created.
- A worker cron job runs every minute and upserts the counters into usage\_daily, then resets the flushed values. Reads of current usage combine the database rows and the unflushed Redis values.
- Monthly request quota is checked from a Redis monthly counter. When exceeded, requests return 402 with code plan\_limit\_reached and an upgrade hint.
- Count limits (members, projects, API keys, webhook endpoints) are checked in the service layer on create. Exceeding them also returns 402 plan\_limit\_reached with the limit name and current value.

### 7.6 Audit logging

An audit row is written inside the same transaction as the change it describes, through one function: audit.record(actor, action, resource\_type, resource\_id, metadata).

Actions that must be recorded: user registered, login succeeded and failed (platform level), password changed, session revoked, refresh token reuse detected, organization created, updated and deleted, ownership transferred, member invited, joined, role changed and removed, role created, updated and deleted, API key created, rotated, revoked and used for the first time from a new IP, project and task create, update and delete, subscription changed, webhook created, updated and deleted, organization suspended.

Rules: append only (the tf\_app role has INSERT and SELECT only on the table, plus a trigger that rejects UPDATE and DELETE), secrets and tokens are never written into metadata, and the list endpoint supports filters by actor, action, resource and date range. Retention follows the plan and a nightly worker job purges older rows. Export streams a CSV so large logs never load fully into memory.

### 7.7 Webhooks

- Supported events: member.joined, member.removed, member.role\_changed, invitation.created, project.created, project.updated, project.deleted, task.created, task.updated, task.deleted, api\_key.created, api\_key.revoked, subscription.changed.
- Payload envelope: id, type, created\_at, org\_id, data.
- Signature header: X-TenantForge-Signature: t=\<unix time>,v1=\<hex HMAC-SHA256 of t + '.' + raw body using the endpoint secret>. Receivers reject timestamps older than 5 minutes (replay protection). Document this in the README with a short verification snippet in Python and Node.
- Delivery uses the outbox pattern: the outbox row is written in the business transaction, a worker converts outbox rows into webhook\_deliveries, then sends them.
- Retry schedule for non 2xx responses or timeouts (10 second timeout): after 1 minute, 5 minutes, 30 minutes, 2 hours, 12 hours, then marked failed. After 20 consecutive failures the endpoint is auto disabled and the owner receives an email.
- SSRF protection: resolve the hostname and refuse private, loopback and link local addresses; require https outside development; do not follow redirects.

### 7.8 Billing and subscriptions (simulated)

- New organizations start on the free plan.
- Upgrade is immediate. Downgrade first checks that current usage fits the target plan (members, projects, keys) and returns 409 with the list of violations otherwise.
- Cancel sets cancel\_at\_period\_end. Resume clears it. A daily worker job rolls periods forward and moves cancelled organizations to the free plan.
- Every change emits an audit entry and a subscription.changed webhook.

### 7.9 Invitations

An invitation holds an email, a role and a random token (stored hashed, valid 7 days). Flow: an admin creates the invitation, an email with a link is sent, the invitee opens GET /invitations/{token} to see the organization name and role, then POST /invitations/{token}/accept while logged in with the same email address. If the email has no account, the invitee registers first. Accepting creates the membership, marks the invitation used, writes audit and webhook events. Re-inviting the same email replaces the older invitation.

### 7.10 Organization deletion

The owner deletes the organization after confirming its slug in the request body. The organization becomes status deleted, all sessions of members to it are dropped from caches, and all API keys stop working immediately. A worker job hard deletes everything after 30 days. During the grace period the owner can restore it through support only, which is acceptable for this project.

### 7.11 Emails sent by the system

Verify email, welcome, password reset, password changed notice, invitation, ownership transferred, API key created, new device login, webhook endpoint disabled, plan changed. Templates are plain Jinja2 files under app/integrations/templates. In development they arrive in Mailpit at port 8025.

## Part 8. Complete endpoint catalogue

All paths below are relative to /api/v1. The final count is 94 endpoints, which supersedes the planning estimate of 80 in section 1.5. The column Perm lists the permission the caller needs inside the organization. Public means no authentication. User means any logged in user. Endpoints marked (key ok) accept an API key as well as a user token.

### 8.1 Health and meta (4)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 1 | GET | /health | Public | Liveness. Returns 200 and the app version |
| 2 | GET | /health/ready | Public | Readiness. Checks the database and Redis, returns 503 when either fails |
| 3 | GET | /metrics | Metrics token | Prometheus metrics, protected by a static token header |
| 4 | GET | /plans | Public | Lists plans with prices and limits |

### 8.2 Authentication (14)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 5 | POST | /auth/register | Public | Creates a user and sends the verification email. 201 |
| 6 | POST | /auth/login | Public | Returns tokens or mfa\_required. Lockout after repeated failures |
| 7 | POST | /auth/refresh | Public | Rotates the refresh token. Reuse revokes the family |
| 8 | POST | /auth/logout | User | Revokes the current session |
| 9 | POST | /auth/logout-all | User | Revokes every session of the user |
| 10 | POST | /auth/verify-email | Public | Consumes a verification token |
| 11 | POST | /auth/resend-verification | User | Sends a new verification email, rate limited |
| 12 | POST | /auth/forgot-password | Public | Always 202. Sends a reset email if the account exists |
| 13 | POST | /auth/reset-password | Public | Sets a new password using a reset token, revokes all sessions |
| 14 | POST | /auth/change-password | User | Requires the current password. Revokes other sessions |
| 15 | POST | /auth/mfa/setup | User | Generates the TOTP secret, URI and recovery codes |
| 16 | POST | /auth/mfa/confirm | User | Activates two factor after a valid code |
| 17 | POST | /auth/mfa/login | Public | Completes login using the mfa\_token and a code or recovery code |
| 18 | POST | /auth/mfa/disable | User | Requires password and a valid code |

### 8.3 Current user (7)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 19 | GET | /users/me | User | Profile and verification state |
| 20 | PATCH | /users/me | User | Update name. Changing the email triggers re-verification |
| 21 | DELETE | /users/me | User | Deletes the account. Blocked with 409 while the user owns an organization |
| 22 | GET | /users/me/sessions | User | Active sessions with device, IP and last used time |
| 23 | DELETE | /users/me/sessions/{session\_id} | User | Revokes one session |
| 24 | GET | /users/me/organizations | User | Organizations the user belongs to, with the role in each |
| 25 | GET | /users/me/invitations | User | Pending invitations addressed to the user's email |

### 8.4 Organizations (7)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 26 | POST | /organizations | User (verified) | Creates an organization, seeds system roles and the free subscription, makes the caller owner |
| 27 | GET | /organizations/{org\_id} | org:read | Organization details and plan |
| 28 | PATCH | /organizations/{org\_id} | org:update | Rename. Slug changes are validated for uniqueness |
| 29 | DELETE | /organizations/{org\_id} | org:delete | Starts the 30 day deletion. Body must repeat the slug |
| 30 | POST | /organizations/{org\_id}/transfer-ownership | org:transfer | Moves ownership to an existing member, requires password |
| 31 | GET | /organizations/{org\_id}/settings | org:read | Reads settings JSON (default role, allowed email domains, timezone) |
| 32 | PATCH | /organizations/{org\_id}/settings | org:update | Validates and updates settings |

### 8.5 Members (5)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 33 | GET | /organizations/{org\_id}/members | members:read | Paginated list with search and role filter |
| 34 | GET | /organizations/{org\_id}/members/{user\_id} | members:read | One member with role and join date |
| 35 | PATCH | /organizations/{org\_id}/members/{user\_id} | members:update | Changes role, with the escalation rules from 7.2 |
| 36 | DELETE | /organizations/{org\_id}/members/{user\_id} | members:remove | Removes a member, cannot remove the owner |
| 37 | POST | /organizations/{org\_id}/leave | org:read | Caller leaves the organization. Owner must transfer first |

### 8.6 Invitations (6)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 38 | POST | /organizations/{org\_id}/invitations | members:invite | Creates an invitation and sends the email |
| 39 | GET | /organizations/{org\_id}/invitations | members:invite | Lists pending and past invitations |
| 40 | DELETE | /organizations/{org\_id}/invitations/{invitation\_id} | members:invite | Revokes an invitation |
| 41 | POST | /organizations/{org\_id}/invitations/{invitation\_id}/resend | members:invite | Issues a fresh token and email |
| 42 | GET | /invitations/{token} | Public | Shows organization name and role for a token |
| 43 | POST | /invitations/{token}/accept | User (verified) | Accepts and creates the membership. Email must match |

### 8.7 Roles and permissions (6)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 44 | GET | /permissions | User | The fixed list of permissions with descriptions |
| 45 | GET | /organizations/{org\_id}/roles | roles:read | System and custom roles with member counts |
| 46 | POST | /organizations/{org\_id}/roles | roles:manage | Creates a custom role |
| 47 | GET | /organizations/{org\_id}/roles/{role\_id} | roles:read | One role |
| 48 | PATCH | /organizations/{org\_id}/roles/{role\_id} | roles:manage | Edits a custom role. Invalidates cached permissions |
| 49 | DELETE | /organizations/{org\_id}/roles/{role\_id} | roles:manage | Deletes an unused custom role |

### 8.8 API keys (6)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 50 | POST | /organizations/{org\_id}/api-keys | apikeys:manage | Creates a key. Full secret returned once |
| 51 | GET | /organizations/{org\_id}/api-keys | apikeys:read | Lists keys by prefix, never the secret |
| 52 | GET | /organizations/{org\_id}/api-keys/{key\_id} | apikeys:read | One key with last used time |
| 53 | PATCH | /organizations/{org\_id}/api-keys/{key\_id} | apikeys:manage | Rename, change scopes or expiry |
| 54 | POST | /organizations/{org\_id}/api-keys/{key\_id}/rotate | apikeys:manage | New secret, old key valid 24 more hours |
| 55 | DELETE | /organizations/{org\_id}/api-keys/{key\_id} | apikeys:manage | Revokes immediately |

### 8.9 Projects (7) (key ok)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 56 | POST | /organizations/{org\_id}/projects | projects:write | Creates a project, plan limit checked |
| 57 | GET | /organizations/{org\_id}/projects | projects:read | Keyset pagination, filters by status, search by name, sort |
| 58 | GET | /organizations/{org\_id}/projects/{project\_id} | projects:read | One project with task counts |
| 59 | PATCH | /organizations/{org\_id}/projects/{project\_id} | projects:write | Partial update |
| 60 | DELETE | /organizations/{org\_id}/projects/{project\_id} | projects:delete | Deletes the project and its tasks |
| 61 | POST | /organizations/{org\_id}/projects/{project\_id}/archive | projects:write | Archives, tasks become read only |
| 62 | POST | /organizations/{org\_id}/projects/{project\_id}/restore | projects:write | Restores an archived project |

### 8.10 Tasks (7) (key ok)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 63 | POST | /organizations/{org\_id}/projects/{project\_id}/tasks | tasks:write | Creates a task |
| 64 | GET | /organizations/{org\_id}/projects/{project\_id}/tasks | tasks:read | Tasks of a project with filters |
| 65 | GET | /organizations/{org\_id}/tasks | tasks:read | All tasks across projects, filters by assignee, status, due date |
| 66 | GET | /organizations/{org\_id}/tasks/{task\_id} | tasks:read | One task |
| 67 | PATCH | /organizations/{org\_id}/tasks/{task\_id} | tasks:write | Partial update including status transitions |
| 68 | DELETE | /organizations/{org\_id}/tasks/{task\_id} | tasks:delete | Deletes a task |
| 69 | POST | /organizations/{org\_id}/tasks/{task\_id}/assign | tasks:write | Assigns to a member of the same organization |

### 8.11 Usage and limits (4)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 70 | GET | /organizations/{org\_id}/usage | usage:read | Current month totals per metric |
| 71 | GET | /organizations/{org\_id}/usage/daily | usage:read | Daily series for a date range |
| 72 | GET | /organizations/{org\_id}/usage/by-api-key | usage:read | Consumption grouped by key |
| 73 | GET | /organizations/{org\_id}/limits | usage:read | Plan limits next to current consumption |

### 8.12 Billing (4)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 74 | GET | /organizations/{org\_id}/subscription | billing:read | Current plan and period |
| 75 | PUT | /organizations/{org\_id}/subscription | billing:manage | Changes plan, downgrade validation applies |
| 76 | POST | /organizations/{org\_id}/subscription/cancel | billing:manage | Cancels at period end |
| 77 | POST | /organizations/{org\_id}/subscription/resume | billing:manage | Reverts a pending cancellation |

### 8.13 Audit logs (3)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 78 | GET | /organizations/{org\_id}/audit-logs | audit:read | Filter by actor, action, resource, date range, keyset pagination |
| 79 | GET | /organizations/{org\_id}/audit-logs/{log\_id} | audit:read | One entry with full metadata |
| 80 | GET | /organizations/{org\_id}/audit-logs/export | audit:read | Streams a CSV for a date range |

### 8.14 Webhooks (9)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 81 | POST | /organizations/{org\_id}/webhooks | webhooks:manage | Creates an endpoint. Secret shown once |
| 82 | GET | /organizations/{org\_id}/webhooks | webhooks:read | Lists endpoints |
| 83 | GET | /organizations/{org\_id}/webhooks/{webhook\_id} | webhooks:read | One endpoint with health summary |
| 84 | PATCH | /organizations/{org\_id}/webhooks/{webhook\_id} | webhooks:manage | Change URL, events, active flag |
| 85 | DELETE | /organizations/{org\_id}/webhooks/{webhook\_id} | webhooks:manage | Deletes an endpoint |
| 86 | POST | /organizations/{org\_id}/webhooks/{webhook\_id}/test | webhooks:manage | Sends a signed ping event immediately |
| 87 | POST | /organizations/{org\_id}/webhooks/{webhook\_id}/rotate-secret | webhooks:manage | Generates a new signing secret |
| 88 | GET | /organizations/{org\_id}/webhooks/{webhook\_id}/deliveries | webhooks:read | Delivery history with status and attempts |
| 89 | POST | /organizations/{org\_id}/webhooks/{webhook\_id}/deliveries/{delivery\_id}/redeliver | webhooks:manage | Queues a manual retry |

### 8.15 Platform administration (5)

| # | Method | Path | Perm | Behaviour |
| --- | --- | --- | --- | --- |
| 90 | GET | /admin/organizations | Platform admin | Lists all organizations with plan and status |
| 91 | GET | /admin/organizations/{org\_id} | Platform admin | Organization with counts and usage |
| 92 | POST | /admin/organizations/{org\_id}/suspend | Platform admin | Suspends. All requests to it return 403 organization\_suspended |
| 93 | POST | /admin/organizations/{org\_id}/unsuspend | Platform admin | Reactivates |
| 94 | GET | /admin/stats | Platform admin | Totals of users, organizations, requests and plan distribution |

## Part 9. API conventions and worked examples

### 9.1 Error format

Every error, from every endpoint, has the same JSON shape:

```
{
  'error': {
    'code': 'permission_denied',
    'message': 'You do not have permission to perform this action.',
    'details': { 'required': 'projects:write' },
    'request_id': '018f5c2e-7a1b-7c3d-9e10-4b6a2f8d1c55'
  }
}
```

| HTTP | Code | When |
| --- | --- | --- |
| 400 | validation\_error | Body or query fails schema validation (details lists fields) |
| 401 | unauthenticated, token\_expired, invalid\_credentials | Missing, bad or expired credentials |
| 402 | plan\_limit\_reached | Count limit or monthly quota exceeded |
| 403 | permission\_denied, organization\_suspended, email\_not\_verified | Authenticated but not allowed |
| 404 | not\_found | Missing or belongs to another tenant (never distinguish) |
| 409 | conflict | Duplicate slug, role in use, last owner, downgrade does not fit |
| 422 | unprocessable | Semantically invalid, for example assigning a task to a non member |
| 429 | rate\_limited | Includes Retry-After |
| 500 | internal\_error | Unexpected. Details are logged, never returned |

### 9.2 Pagination, filtering and sorting

All list endpoints use keyset (cursor) pagination because offset pagination gets slower on big tables and returns duplicates when rows are inserted during paging.

- Request: GET /organizations/{org\_id}/projects?limit=25&cursor=\<opaque>&status=active&q=website&sort=-created\_at
- Response: { 'data': \[ ... \], 'next\_cursor': 'eyJ...', 'has\_more': true }
- limit defaults to 25 and is capped at 100. The cursor is base64 of the last row's sort key and id.
- Filters are plain query parameters. Unknown parameters return 400 so typos are noticed.

### 9.3 Idempotency

All POST endpoints that create resources accept an optional Idempotency-Key header. The first response is stored in Redis for 24 hours under the key plus principal. A repeat with the same key and body returns the stored response; a repeat with the same key and a different body returns 409. This is how payment APIs behave and it shows production thinking.

### 9.4 Example: log in

Request:

```
POST /api/v1/auth/login
{ 'email': 'ada@example.com', 'password': 'correct-horse-battery' }
```

Response 200:

```
{
  'access_token': 'eyJhbGciOi...',
  'refresh_token': 'f3Jk0w...',
  'token_type': 'bearer',
  'expires_in': 900
}
```

### 9.5 Example: create an API key and use it

```
POST /api/v1/organizations/{org_id}/api-keys
{ 'name': 'CI integration', 'scopes': ['projects:read', 'tasks:write'], 'expires_at': '2027-06-01T00:00:00Z' }
```

Response 201 (the only time the secret is visible):

```
{
  'id': '018f5c...',
  'name': 'CI integration',
  'prefix': 'a1b2c3d4',
  'key': 'tf_live_a1b2c3d4_Zk3m...',
  'scopes': ['projects:read', 'tasks:write']
}
```

Using it:

```
GET /api/v1/organizations/{org_id}/projects
X-API-Key: tf_live_a1b2c3d4_Zk3m...
```

### 9.6 Example: rate limited and over quota

```
HTTP/1.1 429 Too Many Requests
Retry-After: 12
X-RateLimit-Limit: 60
X-RateLimit-Remaining: 0
X-RateLimit-Reset: 1767225600

{ 'error': { 'code': 'rate_limited', 'message': 'Too many requests.', 'request_id': '...' } }
```

```
HTTP/1.1 402 Payment Required
{ 'error': { 'code': 'plan_limit_reached', 'message': 'Your plan allows 3 projects.', 'details': { 'limit': 'projects', 'current': 3, 'max': 3, 'upgrade_to': 'pro' }, 'request_id': '...' } }
```

## Part 10. Build Plan: from the first command to the live demo

This is the part you follow every day. The plan assumes about 2 to 3 focused hours per day, which finishes in roughly 9 weeks. If you work full time on it, expect about 5 weeks. Commit at the end of every step with a clear message. Never carry a failing test across a phase boundary.

Work rules for the whole project:

1. Write the migration first, then the model, then the repository, then the service, then the router, then tests. In that order, every time.
2. Write the isolation test for every new tenant table the same day you create it.
3. After every phase, update the README progress checklist and tag the commit (v0.1, v0.2 and so on).

### Phase 0. Project setup (days 1 and 2)

Goal: an empty but professional repository that runs.

1. Create the GitHub repository tenantforge with a Python .gitignore, MIT license and an empty README.
2. Install Python 3.12 and uv. Run uv init and add dependencies: fastapi, uvicorn, sqlalchemy\[asyncio\], asyncpg, alembic, pydantic-settings, argon2-cffi, pyjwt, redis, arq, structlog, pyotp, httpx, jinja2, prometheus-fastapi-instrumentator. Dev group: pytest, pytest-asyncio, pytest-cov, testcontainers, ruff, mypy, faker.
3. Create the folder structure from Part 4 with empty **init**.py files.
4. Write docker-compose.yml with services: postgres:16, redis:7, mailpit. Add a Makefile with targets up, down, migrate, test, lint, run.
5. Add ruff and mypy configuration in pyproject.toml. Add pre-commit hooks.
6. Create .env.example listing every setting (database URL, redis URL, JWT secret, encryption key, email settings).

Checkpoint: make up starts all three services, make lint and make test run (even with zero tests).

### Phase 1. Foundations (days 3 to 5)

Goal: app skeleton with cross cutting concerns in place before any feature exists.

1. core/config.py with pydantic-settings, loading from environment.
2. core/logging.py with structlog JSON output, and a request ID middleware that binds request\_id to every log line.
3. core/errors.py with an AppError base class, subclasses per HTTP status and one handler that renders the error format from section 9.1. Also convert Pydantic validation errors to the same shape.
4. db/session.py with the async engine, a session factory and a get\_db dependency that opens a transaction.
5. db/base.py with the declarative base, a UUIDv7 id mixin and created\_at and updated\_at mixins.
6. Alembic setup (async) and the first migration creating the two database roles tf\_migrator and tf\_app with correct grants.
7. main.py as an app factory. Mount /api/v1 router.
8. Endpoints 1 to 4: health, ready, metrics, plans (plans table and seed data migration).
9. GitHub Actions workflow: install, ruff, mypy, pytest with Postgres and Redis service containers.
10. conftest.py that spins a real Postgres with testcontainers, runs migrations once per session and rolls back each test.

Checkpoint: endpoints 1 to 4 work, CI is green, a failing validation request returns the standard error format with a request\_id. Tag v0.1.

### Phase 2. Identity core (days 6 to 11)

Goal: users can register, log in, stay logged in and log out safely.

1. Migration and models for users, refresh\_tokens.
2. core/security.py: Argon2 hash and verify, password policy check, JWT encode and decode, random token generator, SHA-256 helper.
3. Register (5) and login (6) with lockout counters in Redis.
4. Authentication dependency get\_current\_user: parse the Bearer token, verify signature and expiry, check the Redis sid denylist, load the user.
5. Refresh with rotation (7). Then implement reuse detection and prove it with a test that replays an old token and expects the whole family to die.
6. Logout (8) and logout-all (9).
7. Users endpoints 19, 20, 22, 23 (profile, update, list sessions, revoke session).
8. Unit tests for security helpers, integration tests for the full register, login, refresh, logout cycle, security test for reuse detection and lockout.

Checkpoint: endpoints 5 to 9, 19, 20, 22, 23 pass tests. You can log in from Swagger using the Authorize button. Tag v0.2.

### Phase 3. Email flows and the worker (days 12 to 14)

Goal: asynchronous infrastructure and every email based flow.

1. workers/settings.py with ARQ worker configuration and a docker-compose service for the worker.
2. integrations/email.py with a provider interface, an SMTP implementation for Mailpit and a console implementation for tests.
3. email\_tokens table. Verify email (10), resend verification (11), forgot password (12), reset password (13), change password (14).
4. Queue emails through the worker, never send inside the request.
5. Tests: expired token, used token, enumeration safety on forgot-password (identical response and timing class), all sessions revoked after reset.

Checkpoint: you receive the verification and reset emails in Mailpit and the flows complete. Tag v0.3.

### Phase 4. Organizations and the tenant wall (days 15 to 20)

Goal: the core of the project, with isolation proven.

1. Migrations for organizations, memberships, roles, subscriptions with FORCE ROW LEVEL SECURITY and policies from Part 5.
2. Seed the four system roles on organization creation (service method create\_organization does it in one transaction).
3. Implement db/session.py tenant context: a get\_tenant\_db dependency that sets app.current\_org with set\_config local to the transaction.
4. api/deps.py: Principal class, resolve\_membership dependency, require(permission) dependency factory with the 60 second Redis cache.
5. Endpoints 24, 26, 27, 28, 29, 31, 32 and 21.
6. Write tests/security/test\_tenant\_isolation.py with every case from section 5.6 for the tables that exist so far.
7. Add an ADR file explaining the RLS decision.

Checkpoint: you can create two organizations with two users and prove, in tests and in direct SQL, that neither can read the other's rows. Tag v0.4.

### Phase 5. Members, roles and invitations (days 21 to 27)

Goal: people management with safe authorization rules.

1. Roles endpoints 44 to 49 with the escalation rules from 7.2.
2. Members endpoints 33 to 37 and transfer-ownership (30).
3. Invitations table, invitation emails and endpoints 25, 38 to 43.
4. Plan limit check for member count.
5. Tests: escalation attempt blocked, last owner protection, role in use cannot be deleted, expired invitation, wrong email accepting an invitation, invited user ends with the correct role.

Checkpoint: a full journey works by Swagger: owner invites a user, user registers, verifies, accepts, appears in members with the right role. Tag v0.5.

### Phase 6. The sample product (days 28 to 31)

Goal: projects and tasks, which will exercise everything that follows.

1. Migrations with composite foreign keys, RLS policies and indexes (org\_id, created\_at desc, id desc).
2. Generic keyset pagination helper in repositories, reused everywhere.
3. Projects 56 to 62 and tasks 63 to 69.
4. Isolation tests for projects and tasks, plus a test that a task cannot be attached to another tenant's project.

Checkpoint: 20 request flow in Swagger works, list endpoints paginate correctly through 1,000 seeded rows. Tag v0.6.

### Phase 7. API keys and unified principals (days 32 to 35)

Goal: machines can use the API safely.

1. api\_keys table and endpoints 50 to 55.
2. Extend the authentication dependency to accept X-API-Key and build the same Principal object with scopes instead of a role.
3. Mark project and task routes as key ok. Leave management routes user only.
4. last\_used\_at throttle and key expiry.
5. Tests: revoked key rejected immediately, scope enforcement, key of A on B's path returns 403, rotation grace period.

Checkpoint: curl with an API key creates a task, the key shows a last used time. Tag v0.7.

### Phase 8. Rate limits, usage and billing (days 36 to 42)

1. Redis token bucket Lua script and the three limiting layers from 7.4, with response headers.
2. Usage counters, worker rollup cron, usage endpoints 70 to 73.
3. Plan limit helper used by create endpoints, monthly quota check.
4. Billing endpoints 74 to 77, downgrade validation and the daily period job.
5. Tests: burst test proving 429 appears at the right request, counters equal the number of calls made, downgrade blocked when over limit.

Checkpoint: a script making 100 calls shows exactly 60 successes then 429s on the free plan, and the usage endpoint reports the right totals. Tag v0.8.

### Phase 9. Audit logs, outbox and webhooks (days 43 to 50)

1. audit\_logs table with grants and the reject update and delete trigger. The audit.record helper and calls in every service that mutates data.
2. Endpoints 78 to 80 including CSV streaming export.
3. outbox\_events table, the publisher in services, and the worker that fans events out to webhook\_deliveries.
4. Webhook endpoints 81 to 89, HMAC signing, SSRF guard, retry schedule, auto disable.
5. Build a tiny receiver script in the repository (scripts/webhook\_receiver.py) that verifies signatures, for your demo.
6. Tests: signature verification, retry schedule with a fake clock, SSRF rejection of 127.0.0.1 and 169.254.169.254, an update attempt on audit\_logs fails.

Checkpoint: creating a project triggers a signed webhook to your receiver and an audit entry that you can export as CSV. Tag v0.9.

### Phase 10. Two factor, admin and polish (days 51 to 54)

1. MFA endpoints 15 to 18 with recovery codes and encrypted secret storage.
2. Admin endpoints 90 to 94 with a separate repository path that bypasses RLS through a dedicated role, plus audit entries for every admin action.
3. Endpoints 21 and 25 if not yet finished, new device login email.
4. Idempotency-Key support on the main create endpoints.

Checkpoint: all 94 endpoints exist and appear in Swagger with examples. Tag v0.10.

### Phase 11. Hardening and performance (days 55 to 58)

1. Run the security checklist in section 11.1 line by line and fix gaps.
2. Seed 100,000 projects and 500,000 tasks across 50 tenants, then run EXPLAIN ANALYZE on every list query. Fix missing indexes.
3. Write a Locust or k6 script and record: requests per second and p95 latency for list projects, create task and login on your machine. Put the table in the README.
4. Raise coverage to at least 85 percent and add a coverage badge.

Checkpoint: the README performance table exists and the p95 for list endpoints is under 150 ms locally. Tag v0.11.

### Phase 12. Deploy and present (days 59 to 62)

1. Multi stage Dockerfile (builder, slim runtime, non root user, healthcheck).
2. Provision Neon Postgres, Upstash Redis, then deploy the API and worker on Fly.io. Run migrations as a release command.
3. Set production secrets, enable https only, set CORS to a fixed list.
4. Export a Postman collection and commit it. Record a 2 minute demo video or GIF of the full journey.
5. Finish the README and the architecture document (Part 12).
6. Tag v1.0 and pin the repository on your GitHub profile.

Checkpoint: the public URL serves /docs, the full journey works against production, and you can send the link to a recruiter.

## Part 11. Security, testing, CI/CD and observability

### 11.1 Security checklist (run in Phase 11)

- Passwords hashed with Argon2id, never logged. Tokens and keys stored only as hashes.
- Constant time comparison for every secret comparison.
- Every route declares authentication and permission explicitly. A test iterates over the OpenAPI schema and fails if any route is neither marked public nor protected.
- 404 instead of 403 for objects of other tenants.
- No stack traces or SQL errors in responses.
- CORS allows only listed origins. Security headers set (X-Content-Type-Options, Strict-Transport-Security, Referrer-Policy).
- Request body size limit and pagination cap to avoid resource exhaustion.
- Dependency scanning with pip-audit and Dependabot in CI.
- Secrets only from environment. A secret scanning step (gitleaks) in CI.
- SQL only through the ORM or bound parameters.
- Webhook SSRF guard and signature verification documented.
- Refresh token reuse detection and lockout tested.

### 11.2 Testing strategy

| Level | What | Tools | Target |
| --- | --- | --- | --- |
| Unit | Security helpers, permission logic, token logic, pagination cursor, rate limit math | pytest | Fast, no IO |
| Integration | Every endpoint with a real Postgres and Redis | httpx AsyncClient, testcontainers | Every endpoint has a success test and at least two failure tests |
| Security | Tenant isolation, privilege escalation, reuse detection, SSRF, audit immutability | pytest | Mandatory, run on every push |
| Load | Throughput and latency | Locust or k6 | Results recorded in README |

Target at least 85 percent line coverage, with the CI job failing below 80. Use factory helpers (create\_user, create\_org, login\_as) so tests stay short and readable.

### 11.3 CI/CD pipeline

On every push and pull request: install with uv, ruff check, ruff format check, mypy, pytest with coverage, pip-audit, gitleaks, build the Docker image. On a version tag: build and push the image, then deploy to Fly.io. Protect the main branch so CI must pass before merging, and work through short feature branches with pull requests even though you are the only developer. The pull request history looks professional.

### 11.4 Observability

- Logs: JSON with request\_id, org\_id, principal id, route, status, duration.
- Metrics: request count and latency histogram by route, rate limit rejections, webhook delivery success and failure, queue depth, plan limit rejections, login failures.
- Health: separate liveness and readiness endpoints, and the worker publishes a heartbeat key in Redis that readiness checks.
- A small docs/runbook.md describing what to do when Redis is down, when the queue grows, when a tenant reports missing webhooks.

## Part 12. Presenting the project

### 12.1 README structure (use these headings)

1. Title, one line pitch, badges (CI, coverage, license), link to the live demo
2. Why this exists (3 sentences)
3. Feature list with checkmarks
4. Architecture diagram and the request lifecycle from section 3.3
5. Tenant isolation explained with the RLS snippet and a link to the isolation tests
6. Quick start: git clone, cp .env.example .env, make up, make migrate, open /docs
7. A 10 step walkthrough with curl commands for the full journey
8. Endpoint overview table (link to Part 8 as docs/endpoints.md)
9. Design decisions and trade-offs (link to the ADR files)
10. Performance results table
11. Testing and security notes
12. Roadmap (honest list of what you would do next)

### 12.2 Interview questions this project prepares you for

| Question | Your answer in one line |
| --- | --- |
| How did you isolate tenants? | Shared schema, org\_id on every table, PostgreSQL RLS with transaction local context, plus tests that attack the boundary |
| What happens if a developer forgets a WHERE clause? | RLS still filters. With no context set the query returns nothing |
| How do refresh tokens work? | Opaque, hashed, rotated on every use, family based reuse detection revokes a stolen session |
| Why not put roles in the JWT? | Roles change. A stale token would grant old rights. Permissions are read from a short TTL cache instead |
| How do you make webhooks reliable? | Outbox in the same transaction, signed payloads, exponential backoff, delivery history, auto disable |
| How does rate limiting stay correct across servers? | An atomic Lua token bucket in Redis |
| Why a modular monolith? | One team, one deploy, strong boundaries via layers. Microservices would add cost with no benefit at this size |
| What would you change at 1,000 times the scale? | Partition audit and usage tables by time, read replicas, move webhook delivery to a dedicated service, consider sharding large tenants |

### 12.3 Final definition of done

- All 94 endpoints implemented, documented in Swagger with examples and covered by tests
- Isolation, escalation, reuse detection and SSRF tests pass in CI
- Coverage at least 85 percent, CI green, no high severity audit findings
- Live deployment reachable, with the Postman collection and demo recording committed
- README complete with architecture, decisions, performance table and quick start
- Tagged release v1.0 and the repository pinned on your GitHub profile

Optional bonus once everything above is done: a small dashboard (React or plain HTML) that calls the API and shows usage charts, members and the audit log. It is not required and should never delay v1.0.
