import uuid
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def create_db_engine(settings: Settings) -> AsyncEngine:
    """Create the async SQLAlchemy engine for runtime connections."""
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        echo=False,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory bound to the given engine."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


async def get_db(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """Yield a transactional AsyncSession (one request = one transaction)."""
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.db_session_factory
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def set_tenant_context(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Set transaction-local app.current_org for PostgreSQL RLS enforcement."""
    await session.execute(
        text("SELECT set_config('app.current_org', :org_id, true)"),
        {"org_id": str(org_id)},
    )


async def get_tenant_db(
    org_id: uuid.UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AsyncSession:
    """Set transaction-local tenant context for the path org_id and return the session."""
    await set_tenant_context(db, org_id)
    return db
