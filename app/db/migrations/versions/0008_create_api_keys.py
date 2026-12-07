"""Create api_keys table with RLS and prefix lookup function.

Revision ID: 0008_api_keys
Revises: 0007_projects_tasks
Create Date: 2026-12-07 15:28:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_api_keys"
down_revision: str | Sequence[str] | None = "0007_projects_tasks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("prefix", sa.String(length=8), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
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
            ["created_by"],
            ["users.id"],
            name=op.f("fk_api_keys_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_api_keys_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_keys")),
        sa.UniqueConstraint("key_hash", name=op.f("uq_api_keys_key_hash")),
        sa.UniqueConstraint("prefix", name=op.f("uq_api_keys_prefix")),
    )

    op.create_index(
        "ix_api_keys_org_id_created_at_id",
        "api_keys",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index("ix_api_keys_created_by", "api_keys", ["created_by"])
    op.create_index(
        "ix_api_keys_active_prefix",
        "api_keys",
        ["prefix"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index(
        "ix_api_keys_active_org",
        "api_keys",
        ["org_id", sa.text("created_at DESC")],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.execute(sa.text("ALTER TABLE api_keys OWNER TO tf_migrator"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE api_keys TO tf_app"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE api_keys TO tf_admin"))

    op.execute(sa.text("ALTER TABLE api_keys ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE api_keys FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            """
            CREATE POLICY tenant_isolation ON api_keys
              USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
              WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
            """
        )
    )

    # Narrow SECURITY DEFINER lookup by prefix so tf_app cannot scan api_keys without org context.
    op.execute(
        sa.text(
            """
            CREATE FUNCTION tf_lookup_api_key_by_prefix(p_prefix varchar)
            RETURNS TABLE (
                id uuid,
                org_id uuid,
                name varchar,
                prefix varchar,
                key_hash varchar,
                scopes text[],
                created_by uuid,
                last_used_at timestamptz,
                expires_at timestamptz,
                revoked_at timestamptz
            )
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT
                    k.id,
                    k.org_id,
                    k.name,
                    k.prefix,
                    k.key_hash,
                    k.scopes,
                    k.created_by,
                    k.last_used_at,
                    k.expires_at,
                    k.revoked_at
                FROM api_keys k
                WHERE k.prefix = p_prefix
                LIMIT 1
            $$
            """
        )
    )
    op.execute(sa.text("ALTER FUNCTION tf_lookup_api_key_by_prefix(varchar) OWNER TO tf_admin"))
    op.execute(sa.text("REVOKE ALL ON FUNCTION tf_lookup_api_key_by_prefix(varchar) FROM PUBLIC"))
    op.execute(sa.text("GRANT EXECUTE ON FUNCTION tf_lookup_api_key_by_prefix(varchar) TO tf_app"))


def downgrade() -> None:
    op.execute(sa.text("DROP FUNCTION IF EXISTS tf_lookup_api_key_by_prefix(varchar)"))
    op.execute(sa.text("DROP POLICY IF EXISTS tenant_isolation ON api_keys"))
    op.execute(sa.text("ALTER TABLE api_keys DISABLE ROW LEVEL SECURITY"))

    op.drop_index("ix_api_keys_active_org", table_name="api_keys")
    op.drop_index("ix_api_keys_active_prefix", table_name="api_keys")
    op.drop_index("ix_api_keys_created_by", table_name="api_keys")
    op.drop_index("ix_api_keys_org_id_created_at_id", table_name="api_keys")
    op.drop_table("api_keys")
