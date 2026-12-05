import uuid
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.models.user import User
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.user import (
    SessionListResponse,
    SessionResponse,
    UpdateProfileRequest,
    UserProfileResponse,
)
from app.services.auth_service import sid_denylist_key


class UserService:
    """Business logic for current user profile and session management."""

    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        settings: Settings,
    ) -> None:
        self._session = session
        self._redis = redis
        self._settings = settings
        self._users = UserRepository(session)
        self._tokens = RefreshTokenRepository(session)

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
        """Update user name and/or email (email change clears verification status)."""
        if payload.full_name is not None:
            cleaned_name = payload.full_name.strip()
            if not cleaned_name:
                raise ValidationError(
                    "Full name must not be blank.",
                    details={"field": "full_name"},
                )
            user.full_name = cleaned_name

        if payload.email is not None:
            new_email = str(payload.email).strip().lower()
            if new_email != user.email.lower():
                existing = await self._users.get_by_email(new_email)
                if existing is not None and existing.id != user.id:
                    raise ConflictError("An account with this email already exists.")
                user.email = new_email
                user.email_verified_at = None

        await self._session.flush()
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
