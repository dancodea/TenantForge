import os
from collections.abc import AsyncGenerator, Iterator
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

import pytest
from alembic import command
from alembic.config import Config
from arq import ArqRedis, create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.main import create_app


@dataclass(frozen=True)
class DatabaseURLs:
    migration_url: str
    app_url: str


def _build_tf_app_url(migration_url: str, tf_app_password: str) -> str:
    parsed = urlparse(migration_url)
    host = parsed.hostname or "localhost"
    port = f":{parsed.port}" if parsed.port else ""
    netloc = f"tf_app:{tf_app_password}@{host}{port}"
    return urlunparse(parsed._replace(netloc=netloc))


@pytest.fixture(scope="session")
def test_settings_base() -> Settings:
    """Base settings used for the test session."""
    return Settings(
        app_env="test",
        debug=False,
        log_level="WARNING",
        metrics_token="test-metrics-token",
        jwt_secret_key="test-jwt-secret-key-at-least-32-characters-long",
        encryption_key="dGVzdC1lbmNyeXB0aW9uLWtleS0zMi1ieXRlcy1sb25nPQ==",
        email_provider="console",
    )


@pytest.fixture(scope="session")
def db_urls(test_settings_base: Settings) -> Iterator[DatabaseURLs]:
    """Start Postgres 16 via testcontainers (unless overridden by CI env) and run migrations."""
    env_migration_url = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if env_migration_url:
        _run_migrations(env_migration_url)
        yield DatabaseURLs(
            migration_url=env_migration_url,
            app_url=_build_tf_app_url(env_migration_url, test_settings_base.tf_app_db_password),
        )
        return

    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as postgres:
        migration_url = postgres.get_connection_url(driver="asyncpg")
        _run_migrations(migration_url)
        yield DatabaseURLs(
            migration_url=migration_url,
            app_url=_build_tf_app_url(migration_url, test_settings_base.tf_app_db_password),
        )


def _run_migrations(migration_url: str) -> None:
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", migration_url)
    alembic_cfg.attributes["use_config_url"] = True
    command.upgrade(alembic_cfg, "head")


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    """Start Redis 7 via testcontainers (unless overridden by CI env)."""
    env_redis_url = os.getenv("TEST_REDIS_URL")
    if env_redis_url:
        yield env_redis_url
        return

    with RedisContainer("redis:7-alpine") as redis_container:
        host = redis_container.get_container_host_ip()
        port = redis_container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


@pytest.fixture(scope="session")
def test_settings(
    test_settings_base: Settings,
    db_urls: DatabaseURLs,
    redis_url: str,
) -> Settings:
    """Session settings pointing to ephemeral test Postgres (tf_app) and Redis."""
    return test_settings_base.model_copy(
        update={
            "database_url": db_urls.app_url,
            "migration_database_url": db_urls.migration_url,
            "admin_database_url": db_urls.migration_url,
            "redis_url": redis_url,
        }
    )


@pytest.fixture(scope="session")
async def db_engine(test_settings: Settings) -> AsyncGenerator[AsyncEngine, None]:
    """Session-scoped async SQLAlchemy engine using the tf_app role."""
    engine = create_async_engine(test_settings.database_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
async def redis_client(test_settings: Settings) -> AsyncGenerator[Redis, None]:
    """Session-scoped async Redis client."""
    client = Redis.from_url(test_settings.redis_url, decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture(scope="session")
async def arq_pool(test_settings: Settings) -> AsyncGenerator[ArqRedis, None]:
    """Session-scoped ARQ Redis pool connected to the test Redis instance."""
    pool = await create_pool(RedisSettings.from_dsn(test_settings.redis_url))
    try:
        yield pool
    finally:
        await pool.aclose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    """Transactional session rolled back at the end of each test."""
    async with db_engine.connect() as conn:
        outer_tx = await conn.begin()
        session = AsyncSession(
            bind=conn,
            expire_on_commit=False,
            autoflush=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            await session.close()
            await outer_tx.rollback()


@pytest.fixture
async def app(
    test_settings: Settings,
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    redis_client: Redis,
    arq_pool: ArqRedis,
) -> AsyncGenerator[FastAPI, None]:
    """FastAPI application configured with per-test rolled-back DB session and flushed Redis."""
    application = create_app(test_settings)
    application.state.settings = test_settings
    application.state.db_engine = db_engine
    application.state.db_session_factory = async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    application.state.redis = redis_client
    application.state.arq_pool = arq_pool

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        try:
            yield db_session
            await db_session.commit()
        except Exception:
            await db_session.rollback()
            raise

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_settings] = lambda: test_settings

    await redis_client.flushdb()
    try:
        yield application
    finally:
        application.dependency_overrides.clear()
        await redis_client.flushdb()


@pytest.fixture
async def client(app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    """HTTPX AsyncClient bound to the test FastAPI application."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client
