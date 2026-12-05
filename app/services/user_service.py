import uuid
from datetime import UTC, datetime, timedelta

from arq import ArqRedis
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.security import generate_refresh_token, hash_token
from app.models.email_token import EmailToken
from app.models.user import User
from app.repositories.email_token_repository import EmailTokenRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.user import (
    SessionListResponse,
    SessionResponse,
    UpdateProfileRequest,
    UserOrganizationListResponse,
    UserOrganizationResponse,
    UserProfileResponse,
)
from app.services.auth_service import VERIFY_TOKEN_EXPIRE_HOURS, sid_denylist_key


class UserService:
    """Business logic for current user profile and session management."""

    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        settings: Settings,
        arq_pool: ArqRedis | None = None,
    ) -> None:
        self._session = session
        self._redis = redis
        self._settings = settings
        self._arq_pool = arq_pool
        self._users = UserRepository(session)
        self._tokens = RefreshTokenRepository(session)
        self._email_tokens = EmailTokenRepository(session)
        self._orgs = OrganizationRepository(session)

    @staticmethod
    def to_profile_response(user: User) -> UserProfileResponse:
        """Convert User ORM instance to public profile schema."""
        return UserProfileResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            email_verified=user.email_verified_at is not None,
            email_verified_at=user.email_verified_at,
            mfa_enabled=user.mfa_enabled,
            is_platform_admin=user.is_platform_admin,
            status=user.status,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )

    async def update_profile(
        self,
        user: User,
        payload: UpdateProfileRequest,
    ) -> UserProfileResponse:
        """Update user name and/or email (email change triggers re-verification)."""
        if payload.full_name is not None:
            cleaned_name = payload.full_name.strip()
            if not cleaned_name:
                raise ValidationError(
                    "Full name must not be blank.",
                    details={"field": "full_name"},
                )
            user.full_name = cleaned_name

        raw_verify_token: str | None = None
        if payload.email is not None:
            new_email = str(payload.email).strip().lower()
            if new_email != user.email.lower():
                existing = await self._users.get_by_email(new_email)
                if existing is not None and existing.id != user.id:
                    raise ConflictError("An account with this email already exists.")
                now = datetime.now(UTC)
                user.email = new_email
                user.email_verified_at = None
                await self._email_tokens.invalidate_active_for_user(user.id, "verify", now)
                raw_verify_token = generate_refresh_token()
                await self._email_tokens.create(
                    EmailToken(
                        user_id=user.id,
                        purpose="verify",
                        token_hash=hash_token(raw_verify_token),
                        expires_at=now + timedelta(hours=VERIFY_TOKEN_EXPIRE_HOURS),
                    )
                )

        await self._session.commit()

        if raw_verify_token is not None and self._arq_pool is not None:
            verify_url = f"{self._settings.app_base_url}/verify-email?token={raw_verify_token}"
            await self._arq_pool.enqueue_job(
                "send_email_task",
                to_email=user.email,
                subject="Verify your TenantForge email",
                template_name="verify_email",
                context={
                    "full_name": user.full_name,
                    "token": raw_verify_token,
                    "verify_url": verify_url,
                },
            )

        return self.to_profile_response(user)

    async def list_sessions(
        self,
        user: User,
        current_session_id: uuid.UUID,
    ) -> SessionListResponse:
        """List active sessions for the current user."""
        now = datetime.now(UTC)
        rows = await self._tokens.list_active_sessions(user.id, now)
        seen_families: set[uuid.UUID] = set()
        sessions: list[SessionResponse] = []
        for row in rows:
            if row.family_id in seen_families:
                continue
            seen_families.add(row.family_id)
            sessions.append(
                SessionResponse(
                    session_id=row.family_id,
                    user_agent=row.user_agent,
                    ip_address=row.ip_address,
                    last_used_at=row.last_used_at,
                    created_at=row.created_at,
                    expires_at=row.expires_at,
                    is_current=row.family_id == current_session_id,
                )
            )
        return SessionListResponse(data=sessions)

    async def revoke_session(self, user: User, session_id: uuid.UUID) -> None:
        """Revoke one active session belonging to the user."""
        now = datetime.now(UTC)
        revoked = await self._tokens.revoke_user_session(user.id, session_id, now)
        if not revoked:
            raise NotFoundError("Session not found.")
        ttl_seconds = self._settings.access_token_expire_minutes * 60
        await self._redis.set(sid_denylist_key(session_id), "1", ex=ttl_seconds)

    async def list_organizations(self, user: User) -> UserOrganizationListResponse:
        """List non-deleted organizations the user belongs to along with their role."""
        rows = await self._orgs.list_for_user(user.id)
        return UserOrganizationListResponse(
            data=[UserOrganizationResponse.model_validate(row) for row in rows]
        )

    async def delete_account(self, user: User) -> None:
        """Soft-delete and anonymize user account unless they still own an organization."""
        if await self._orgs.user_owns_active_org(user.id):
            raise ConflictError(
                "Transfer ownership or delete your organizations before deleting your account."
            )

        now = datetime.now(UTC)
        user.email = f"deleted-{user.id}@deleted.tenantforge.invalid"
        user.full_name = "Deleted User"
        user.password_hash = "!"
        user.status = "deleted"
        user.email_verified_at = None
        user.mfa_enabled = False
        user.mfa_secret_encrypted = None

        family_ids = await self._tokens.revoke_all_for_user(user.id, now)
        ttl_seconds = self._settings.access_token_expire_minutes * 60
        for family_id in family_ids:
            await self._redis.set(sid_denylist_key(family_id), "1", ex=ttl_seconds)

        await self._session.flush()
