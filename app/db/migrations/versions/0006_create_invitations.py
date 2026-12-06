"""Create invitations table with RLS and lookup functions.

Revision ID: 0006_invitations
Revises: 0005_orgs_rls
Create Date: 2026-12-06 14:35:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_invitations"
down_revision: str | Sequence[str] | None = "0005_orgs_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "invitations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("role_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("invited_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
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
            ["invited_by"],
            ["users.id"],
            name=op.f("fk_invitations_invited_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_invitations_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invitations")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_invitations_token_hash")),
    )

    op.create_index("ix_invitations_org_id_email", "invitations", ["org_id", "email"])
    op.create_index("ix_invitations_org_id_role_id", "invitations", ["org_id", "role_id"])
    op.execute(
        sa.text(
            "ALTER TABLE invitations ADD CONSTRAINT fk_invitations_org_id_role_id_roles "
            "FOREIGN KEY (org_id, role_id) REFERENCES roles (org_id, id) "
            "ON DELETE SET NULL (role_id)"
        )
    )
    op.create_index("ix_invitations_invited_by", "invitations", ["invited_by"])
    op.create_index(
        "uq_invitations_active_org_email",
        "invitations",
        ["org_id", "email"],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"),
    )

    op.execute(sa.text("ALTER TABLE invitations OWNER TO tf_migrator"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE invitations TO tf_app"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE invitations TO tf_admin"))

    op.execute(sa.text("ALTER TABLE invitations ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.text("ALTER TABLE invitations FORCE ROW LEVEL SECURITY"))
    op.execute(
        sa.text(
            """
            CREATE POLICY tenant_isolation ON invitations
              USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
              WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)
            """
        )
    )

    # Narrow SECURITY DEFINER helpers for token preview/accept and user pending invitations
    # without granting tf_app BYPASSRLS on invitations.
    op.execute(
        sa.text(
            """
            CREATE FUNCTION tf_get_invitation_by_token_hash(p_token_hash varchar)
            RETURNS TABLE (
                id uuid,
                org_id uuid,
                org_name varchar,
                org_slug varchar,
                org_status varchar,
                email citext,
                role_id uuid,
                role_name varchar,
                expires_at timestamptz,
                accepted_at timestamptz,
                revoked_at timestamptz,
                created_at timestamptz
            )
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT
                    i.id,
                    i.org_id,
                    o.name AS org_name,
                    o.slug AS org_slug,
                    o.status AS org_status,
                    i.email,
                    i.role_id,
                    COALESCE(r.name, 'deleted-role') AS role_name,
                    i.expires_at,
                    i.accepted_at,
                    i.revoked_at,
                    i.created_at
                FROM invitations i
                JOIN organizations o ON o.id = i.org_id
                LEFT JOIN roles r ON r.org_id = i.org_id AND r.id = i.role_id
                WHERE i.token_hash = p_token_hash
                LIMIT 1
            $$
            """
        )
    )
    op.execute(sa.text("ALTER FUNCTION tf_get_invitation_by_token_hash(varchar) OWNER TO tf_admin"))
    op.execute(
        sa.text("REVOKE ALL ON FUNCTION tf_get_invitation_by_token_hash(varchar) FROM PUBLIC")
    )
    op.execute(
        sa.text("GRANT EXECUTE ON FUNCTION tf_get_invitation_by_token_hash(varchar) TO tf_app")
    )

    op.execute(
        sa.text(
            """
            CREATE FUNCTION tf_list_user_invitations(p_email citext)
            RETURNS TABLE (
                id uuid,
                org_id uuid,
                org_name varchar,
                org_slug varchar,
                email citext,
                role_id uuid,
                role_name varchar,
                expires_at timestamptz,
                created_at timestamptz
            )
            LANGUAGE sql
            STABLE
            SECURITY DEFINER
            SET search_path = public, pg_temp
            AS $$
                SELECT
                    i.id,
                    i.org_id,
                    o.name AS org_name,
                    o.slug AS org_slug,
                    i.email,
                    i.role_id,
                    r.name AS role_name,
                    i.expires_at,
                    i.created_at
                FROM invitations i
                JOIN organizations o ON o.id = i.org_id
                JOIN roles r ON r.org_id = i.org_id AND r.id = i.role_id
                WHERE i.email = p_email
                  AND i.accepted_at IS NULL
                  AND i.revoked_at IS NULL
                  AND i.expires_at > now()
                  AND o.status = 'active'
                ORDER BY i.created_at DESC
            $$
            """
        )
    )
    op.execute(sa.text("ALTER FUNCTION tf_list_user_invitations(citext) OWNER TO tf_admin"))
    op.execute(sa.text("REVOKE ALL ON FUNCTION tf_list_user_invitations(citext) FROM PUBLIC"))
    op.execute(sa.text("GRANT EXECUTE ON FUNCTION tf_list_user_invitations(citext) TO tf_app"))


def downgrade() -> None:
    op.execute(sa.text("DROP FUNCTION IF EXISTS tf_list_user_invitations(citext)"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS tf_get_invitation_by_token_hash(varchar)"))
    op.execute(sa.text("DROP POLICY IF EXISTS tenant_isolation ON invitations"))
    op.execute(sa.text("ALTER TABLE invitations DISABLE ROW LEVEL SECURITY"))

    op.drop_index("uq_invitations_active_org_email", table_name="invitations")
    op.drop_index("ix_invitations_invited_by", table_name="invitations")
    op.drop_index("ix_invitations_org_id_role_id", table_name="invitations")
    op.drop_index("ix_invitations_org_id_email", table_name="invitations")
    op.drop_table("invitations")
