"""Create plans table and seed default plans.

Revision ID: 0002_create_plans_and_seed
Revises: 0001_create_database_roles
Create Date: 2026-12-05 11:16:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_create_plans_and_seed"
down_revision: str | Sequence[str] | None = "0001_create_database_roles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "plans",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("price_cents", sa.Integer(), nullable=False),
        sa.Column("limits", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plans")),
        sa.UniqueConstraint("code", name=op.f("uq_plans_code")),
    )

    op.execute(sa.text("ALTER TABLE plans OWNER TO tf_migrator"))
    op.execute(sa.text("GRANT SELECT ON TABLE plans TO tf_app"))

    plans_table = sa.table(
        "plans",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("code", sa.String),
        sa.column("name", sa.String),
        sa.column("price_cents", sa.Integer),
        sa.column("limits", postgresql.JSONB),
    )

    op.bulk_insert(
        plans_table,
        [
            {
                "id": "0193a000-0000-7000-8000-000000000001",
                "code": "free",
                "name": "Free",
                "price_cents": 0,
                "limits": {
                    "members": 3,
                    "projects": 3,
                    "api_keys": 1,
                    "requests_per_minute": 60,
                    "requests_per_month": 10000,
                    "webhook_endpoints": 1,
                    "audit_log_retention_days": 7,
                },
            },
            {
                "id": "0193a000-0000-7000-8000-000000000002",
                "code": "pro",
                "name": "Pro",
                "price_cents": 2900,
                "limits": {
                    "members": 25,
                    "projects": 100,
                    "api_keys": 10,
                    "requests_per_minute": 600,
                    "requests_per_month": 500000,
                    "webhook_endpoints": 5,
                    "audit_log_retention_days": 90,
                },
            },
            {
                "id": "0193a000-0000-7000-8000-000000000003",
                "code": "business",
                "name": "Business",
                "price_cents": 9900,
                "limits": {
                    "members": 200,
                    "projects": 1000,
                    "api_keys": 50,
                    "requests_per_minute": 3000,
                    "requests_per_month": 5000000,
                    "webhook_endpoints": 10,
                    "audit_log_retention_days": 365,
                },
            },
        ],
    )


def downgrade() -> None:
    op.drop_table("plans")
