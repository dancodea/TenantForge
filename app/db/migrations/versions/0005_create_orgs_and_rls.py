"""Create organizations, roles, memberships, subscriptions with RLS policies.

Revision ID: 0005_orgs_rls
Revises: 0004_email_tokens
Create Date: 2026-12-05 12:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.core.config import get_settings

revision: str = "0005_orgs_rls"
down_revision: str | Sequence[str] | None = "0004_email_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pg_escape_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _enable_rls(table_name: str) -> None:
    op.execute(sa.text(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            f"""
            CREATE POLICY tenant_isolation ON {table_name}
              USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
              WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
            """
        )
    )


def upgrade() -> None:
    settings = get_settings()
    migrator_pw = _pg_escape_literal(settings.tf_migrator_db_password)

    # Create dedicated platform admin role (BYPASSRLS, NOSUPERUSER) for cross-tenant queries
    # and SECURITY DEFINER membership lookup functions.
    op.execute(
        sa.text(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tf_admin') THEN
                    EXECUTE format(
                        'CREATE ROLE tf_admin WITH LOGIN PASSWORD %L '
                        'NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS',
                        {migrator_pw}
                    );
                END IF;
            END
            $$;
            """
        )
    )
    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                db_name text := current_database();
            BEGIN
                EXECUTE format('GRANT CONNECT ON DATABASE %I TO tf_admin', db_name);
            END
            $$;
            """
        )
    )
    op.execute(sa.text("GRANT USAGE ON SCHEMA public TO tf_admin"))

    op.create_table(
        "organizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_organizations_owner_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["plans.id"],
            name=op.f("fk_organizations_plan_id_plans"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
        sa.UniqueConstraint("slug", name=op.f("uq_organizations_slug")),
    )
    op.create_index(op.f("ix_organizations_owner_id"), "organizations", ["owner_id"])
    op.create_index(op.f("ix_organizations_plan_id"), "organizations", ["plan_id"])

    op.create_table(
        "roles",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column(
            "description",
            sa.String(length=255),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("permissions", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column(
            "is_system",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_roles_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_roles")),
        sa.UniqueConstraint("org_id", "name", name="uq_roles_org_id_name"),
        sa.UniqueConstraint("org_id", "id", name="uq_roles_org_id_id"),
    )
    op.create_index("ix_roles_org_id", "roles", ["org_id"])

    op.create_table(
        "memberships",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_memberships_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "role_id"],
            ["roles.org_id", "roles.id"],
            name="fk_memberships_org_id_role_id_roles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_memberships_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memberships")),
        sa.UniqueConstraint("org_id", "user_id", name="uq_memberships_org_id_user_id"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])
    op.create_index("ix_memberships_org_id_role_id", "memberships", ["org_id", "role_id"])

    op.create_table(
        "subscriptions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "cancel_at_period_end",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_subscriptions_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["plans.id"],
            name=op.f("fk_subscriptions_plan_id_plans"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscriptions")),
    )
    op.create_index("ix_subscriptions_org_id_status", "subscriptions", ["org_id", "status"])
    op.create_index("ix_subscriptions_plan_id", "subscriptions", ["plan_id"])
    op.create_index(
        "uq_subscriptions_one_active_per_org",
        "subscriptions",
        ["org_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    for tbl in ("organizations", "roles", "memberships", "subscriptions"):
        op.execute(sa.text(f"ALTER TABLE {tbl} OWNER TO tf_migrator"))
        op.execute(sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {tbl} TO tf_app"))
        op.execute(sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {tbl} TO tf_admin"))

    op.execute(sa.text("GRANT SELECT ON TABLE plans, users TO tf_admin"))

    _enable_rls("roles")
    _enable_rls("memberships")
    _enable_rls("subscriptions")

    # Narrow SECURITY DEFINER function owned by tf_admin so tf_app can list a user's
    # organizations without granting tf_app BYPASSRLS on memberships/roles.
    op.execute(
        sa.text(
            """
            CREATE FUNCTION tf_list_user_organizations(p_user_id uuid)
            RETURNS TABLE (
                org_id uuid,
                name varchar,
                slug varchar,
                status varchar,
                plan_code varchar,
                plan_name varchar,
                role_id uuid,
                role_name varchar,
                joined_at timestamptz
            )
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT
                    o.id AS org_id,
                    o.name,
                    o.slug,
                    o.status,
                    p.code AS plan_code,
                    p.name AS plan_name,
                    r.id AS role_id,
                    r.name AS role_name,
                    m.joined_at
                FROM memberships m
                JOIN organizations o ON o.id = m.org_id
                JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id
                JOIN plans p ON p.id = o.plan_id
                WHERE m.user_id = p_user_id
                  AND m.status = 'active'
                  AND o.status <> 'deleted'
                ORDER BY o.created_at ASC
            $$
            """
        )
    )
    op.execute(sa.text("ALTER FUNCTION tf_list_user_organizations(uuid) OWNER TO tf_admin"))
    op.execute(sa.text("REVOKE ALL ON FUNCTION tf_list_user_organizations(uuid) FROM PUBLIC"))
    op.execute(sa.text("GRANT EXECUTE ON FUNCTION tf_list_user_organizations(uuid) TO tf_app"))


def downgrade() -> None:
    op.execute(sa.text("DROP FUNCTION IF EXISTS tf_list_user_organizations(uuid)"))

    for tbl in ("subscriptions", "memberships", "roles"):
        op.execute(sa.text(f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}"))
        op.execute(sa.text(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY"))

    op.drop_index("uq_subscriptions_one_active_per_org", table_name="subscriptions")
    op.drop_index("ix_subscriptions_plan_id", table_name="subscriptions")
    op.drop_index("ix_subscriptions_org_id_status", table_name="subscriptions")
    op.drop_table("subscriptions")

    op.drop_index("ix_memberships_org_id_role_id", table_name="memberships")
    op.drop_index("ix_memberships_user_id", table_name="memberships")
    op.drop_table("memberships")

    op.drop_index("ix_roles_org_id", table_name="roles")
    op.drop_table("roles")

    op.drop_index(op.f("ix_organizations_plan_id"), table_name="organizations")
    op.drop_index(op.f("ix_organizations_owner_id"), table_name="organizations")
    op.drop_table("organizations")

    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                db_name text := current_database();
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tf_admin') THEN
                    EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM tf_admin', db_name);
                    REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM tf_admin;
                    REVOKE ALL PRIVILEGES ON SCHEMA public FROM tf_admin;
                    DROP ROLE tf_admin;
                END IF;
            END
            $$;
            """
        )
    )
