"""Create append-only audit_logs table with RLS, minimal grants, and mutation trigger.

Revision ID: 0010_audit_logs
Revises: 0009_usage_daily
Create Date: 2026-12-08 11:05:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_audit_logs"
down_revision: str | Sequence[str] | None = "0009_usage_daily"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_audit_logs_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
    )

    op.create_index(
        "ix_audit_logs_org_id_created_at_id",
        "audit_logs",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index("ix_audit_logs_org_id_action", "audit_logs", ["org_id", "action"])
    op.create_index("ix_audit_logs_org_id_actor_id", "audit_logs", ["org_id", "actor_id"])
    op.create_index(
        "ix_audit_logs_org_id_resource",
        "audit_logs",
        ["org_id", "resource_type", "resource_id"],
    )

    op.execute(sa.text("ALTER TABLE audit_logs OWNER TO tf_migrator"))
    op.execute(sa.text("REVOKE ALL ON TABLE audit_logs FROM PUBLIC"))
    op.execute(sa.text("GRANT SELECT, INSERT ON TABLE audit_logs TO tf_app"))
    op.execute(sa.text("GRANT SELECT, INSERT, DELETE ON TABLE audit_logs TO tf_admin"))

    op.execute(sa.text("ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE audit_logs FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            """
            CREATE POLICY tenant_isolation ON audit_logs
              USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
              WITH CHECK (
                org_id IS NULL
                OR org_id = NULLIF(current_setting('app.current_org', true), '')::uuid
              )
            """
        )
    )

    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION tf_prevent_audit_log_mutation()
            RETURNS TRIGGER
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF TG_OP = 'UPDATE' THEN
                    RAISE EXCEPTION 'audit_logs is append-only; UPDATE is prohibited';
                END IF;
                IF TG_OP = 'DELETE' THEN
                    IF current_user = 'tf_app'
                       OR current_setting('app.audit_retention_purge', true) IS DISTINCT FROM 'on'
                    THEN
                        RAISE EXCEPTION 'audit_logs is append-only; DELETE is prohibited';
                    END IF;
                    RETURN OLD;
                END IF;
                RETURN NULL;
            END;
            $$
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_audit_logs_append_only
              BEFORE UPDATE OR DELETE ON audit_logs
              FOR EACH ROW
              EXECUTE FUNCTION tf_prevent_audit_log_mutation()
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_logs_append_only ON audit_logs"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS tf_prevent_audit_log_mutation()"))
    op.execute(sa.text("DROP POLICY IF EXISTS tenant_isolation ON audit_logs"))
    op.drop_table("audit_logs")
