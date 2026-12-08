"""Create usage_daily table with NULLS NOT DISTINCT unique index and RLS.

Revision ID: 0009_usage_daily
Revises: 0008_api_keys
Create Date: 2026-12-07 15:44:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_usage_daily"
down_revision: str | Sequence[str] | None = "0008_api_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "usage_daily",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("metric", sa.String(length=64), nullable=False),
        sa.Column(
            "count",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("api_key_id", postgresql.UUID(as_uuid=True), nullable=True),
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
            ["api_key_id"],
            ["api_keys.id"],
            name=op.f("fk_usage_daily_api_key_id_api_keys"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_usage_daily_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_daily")),
    )

    op.create_index("ix_usage_daily_org_id_day", "usage_daily", ["org_id", sa.text("day DESC")])
    op.create_index("ix_usage_daily_api_key_id", "usage_daily", ["api_key_id"])
    op.execute(
        sa.text(
            "ALTER TABLE usage_daily ADD CONSTRAINT uq_usage_daily_bucket "
            "UNIQUE NULLS NOT DISTINCT (org_id, day, metric, api_key_id)"
        )
    )

    op.execute(sa.text("ALTER TABLE usage_daily OWNER TO tf_migrator"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE usage_daily TO tf_app"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE usage_daily TO tf_admin"))

    op.execute(sa.text("ALTER TABLE usage_daily ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE usage_daily FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            """
            CREATE POLICY tenant_isolation ON usage_daily
              USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
              WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP POLICY IF EXISTS tenant_isolation ON usage_daily"))
    op.execute(sa.text("ALTER TABLE usage_daily DISABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE usage_daily DROP CONSTRAINT IF EXISTS uq_usage_daily_bucket"))
    op.drop_index("ix_usage_daily_api_key_id", table_name="usage_daily")
    op.drop_index("ix_usage_daily_org_id_day", table_name="usage_daily")
    op.drop_table("usage_daily")
