from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "TenantForge"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_version: str = "0.1.0"
    debug: bool = False
    log_level: str = "INFO"
    app_base_url: str = "http://localhost:8000"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    # Database
    database_url: str = "postgresql+asyncpg://tf_app:tf_app_dev_password@localhost:5434/tenantforge"
    migration_database_url: str = (
        "postgresql+asyncpg://tenantforge:tenantforge@localhost:5434/tenantforge"
    )
    admin_database_url: str = (
        "postgresql+asyncpg://tf_migrator:tf_migrator_dev_password@localhost:5434/tenantforge"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # Role passwords used during initial role bootstrap migration
    tf_app_db_password: str = "tf_app_dev_password"
    tf_migrator_db_password: str = "tf_migrator_dev_password"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Security & Authentication
    jwt_secret_key: str = "dev-insecure-jwt-secret-change-in-production-32chars"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30
    encryption_key: str = "dev-insecure-encryption-key-change-in-production"
    metrics_token: str = "dev-metrics-token"

    # Email
    email_provider: Literal["smtp", "resend", "console"] = "smtp"
    email_from: str = "noreply@tenantforge.local"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = False
    resend_api_key: str = ""


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
