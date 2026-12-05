"""Create database roles tf_migrator and tf_app with least-privilege grants.

Revision ID: 0001_create_database_roles
Revises:
Create Date: 2026-12-05 11:15:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.config import get_settings

revision: str = "0001_create_database_roles"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pg_escape_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def upgrade() -> None:
    settings = get_settings()
    migrator_pw = _pg_escape_literal(settings.tf_migrator_db_password)
    app_pw = _pg_escape_literal(settings.tf_app_db_password)

    op.execute(sa.text("CREATE EXTENSION IF NOT EXISTS citext"))

    op.execute(
        sa.text(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tf_migrator') THEN
                    EXECUTE format(
                        'CREATE ROLE tf_migrator WITH LOGIN PASSWORD %L '
                        'NOSUPERUSER NOCREATEDB NOCREATEROLE',
                        {migrator_pw}
                    );
                END IF;

                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tf_app') THEN
                    EXECUTE format(
                        'CREATE ROLE tf_app WITH LOGIN PASSWORD %L '
                        'NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
                        {app_pw}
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
                EXECUTE format('GRANT CONNECT ON DATABASE %I TO tf_migrator, tf_app', db_name);
            END
            $$;
            """
        )
    )

    op.execute(sa.text("GRANT USAGE, CREATE ON SCHEMA public TO tf_migrator"))
    op.execute(sa.text("GRANT USAGE ON SCHEMA public TO tf_app"))
    op.execute(
        sa.text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO tf_app"
        )
    )
    op.execute(
        sa.text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO tf_app"
        )
    )
    op.execute(
        sa.text(
            "ALTER DEFAULT PRIVILEGES FOR ROLE tf_migrator IN SCHEMA public "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO tf_app"
        )
    )
    op.execute(
        sa.text(
            "ALTER DEFAULT PRIVILEGES FOR ROLE tf_migrator IN SCHEMA public "
            "GRANT USAGE, SELECT ON SEQUENCES TO tf_app"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                db_name text := current_database();
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tf_app') THEN
                    EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM tf_app', db_name);
                    REVOKE ALL PRIVILEGES ON SCHEMA public FROM tf_app;
                    ALTER DEFAULT PRIVILEGES IN SCHEMA public
                        REVOKE ALL ON TABLES FROM tf_app;
                    ALTER DEFAULT PRIVILEGES IN SCHEMA public
                        REVOKE ALL ON SEQUENCES FROM tf_app;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tf_migrator') THEN
                        ALTER DEFAULT PRIVILEGES FOR ROLE tf_migrator IN SCHEMA public
                            REVOKE ALL ON TABLES FROM tf_app;
                        ALTER DEFAULT PRIVILEGES FOR ROLE tf_migrator IN SCHEMA public
                            REVOKE ALL ON SEQUENCES FROM tf_app;
                    END IF;
                    DROP ROLE tf_app;
                END IF;

                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tf_migrator') THEN
                    EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM tf_migrator', db_name);
                    REVOKE ALL PRIVILEGES ON SCHEMA public FROM tf_migrator;
                    DROP ROLE tf_migrator;
                END IF;
            END
            $$;
            """
        )
    )
