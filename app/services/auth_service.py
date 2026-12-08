import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from arq import ArqRedis
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    AuthenticationError,
    ConflictError,
    RateLimitedError,
    ValidationError,
)
from app.core.logging import get_logger
from app.core.metrics import LOGIN_FAILURES
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_token,
    validate_password_policy,
    verify_password,
)
from app.db.base import uuid7
from app.models.email_token import EmailToken
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.email_token_repository import EmailTokenRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    RegisterRequest,
    RegisterResponse,
    ResetPasswordRequest,
    TokenPairResponse,
    VerifyEmailRequest,
)
from app.services.audit_service import record_audit_event

logger = get_logger(__name__)

LOCKOUT_MAX_FAILURES = 5
LOCKOUT_WINDOW_SECONDS = 15 * 60
RESEND_VERIFY_MAX = 3
RESEND_VERIFY_WINDOW_SECONDS = 15 * 60
VERIFY_TOKEN_EXPIRE_HOURS = 24
RESET_TOKEN_EXPIRE_MINUTES = 30


def _lockout_email_key(email: str) -> str:
    return f"auth:lockout:email:{email}"


def _lockout_ip_key(ip_address: str) -> str:
    return f"auth:lockout:ip:{ip_address}"


def _resend_verify_key(user_id: uuid.UUID) -> str:
    return f"auth:resend_verify:{user_id}"


def sid_denylist_key(session_id: uuid.UUID) -> str:
    """Return Redis key for a revoked session's access token denylist entry."""
    return f"auth:denylist:sid:{session_id}"


class AuthService:
    """Business logic for registration, login, refresh rotation, logout, and email flows."""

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

    async def _enqueue_email(
        self,
        *,
        to_email: str,
        subject: str,
        template_name: str,
        context: dict[str, Any],
    ) -> None:
        if self._arq_pool is None:
            return
        await self._arq_pool.enqueue_job(
            "send_email_task",
            to_email=to_email,
            subject=subject,
            template_name=template_name,
            context=context,
        )

    async def _issue_verification_token(self, user: User) -> str:
        now = datetime.now(UTC)
        await self._email_tokens.invalidate_active_for_user(user.id, "verify", now)
        raw_token = generate_refresh_token()
        token_record = EmailToken(
            user_id=user.id,
            purpose="verify",
            token_hash=hash_token(raw_token),
            expires_at=now + timedelta(hours=VERIFY_TOKEN_EXPIRE_HOURS),
        )
        await self._email_tokens.create(token_record)
        return raw_token

    async def register(self, payload: RegisterRequest) -> RegisterResponse:
        """Create a new user account and queue an email verification message."""
        email = str(payload.email).strip().lower()
        full_name = payload.full_name.strip()
        if not full_name:
            raise ValidationError(
                "Full name must not be blank.",
                details={"field": "full_name"},
            )

        validate_password_policy(payload.password, email)

        existing = await self._users.get_by_email(email)
        if existing is not None:
            raise ConflictError("An account with this email already exists.")

        user = User(
            email=email,
            password_hash=hash_password(payload.password),
            full_name=full_name,
        )
        try:
            await self._users.create(user)
        except IntegrityError as exc:
            raise ConflictError("An account with this email already exists.") from exc

        raw_verify_token = await self._issue_verification_token(user)
        await record_audit_event(
            self._session,
            org_id=None,
            actor_type="user",
            actor_id=user.id,
            action="user.registered",
            resource_type="user",
            resource_id=user.id,
            metadata={"email": user.email},
        )
        await self._session.commit()

        verify_url = f"{self._settings.app_base_url}/verify-email?token={raw_verify_token}"
        await self._enqueue_email(
            to_email=user.email,
            subject="Verify your TenantForge email",
            template_name="verify_email",
            context={
                "full_name": user.full_name,
                "token": raw_verify_token,
                "verify_url": verify_url,
            },
        )

        return RegisterResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            email_verified=user.email_verified_at is not None,
            created_at=user.created_at,
        )

    async def verify_email(self, payload: VerifyEmailRequest) -> MessageResponse:
        """Consume a single-use verification token and queue a welcome email."""
        token_digest = hash_token(payload.token)
        stored = await self._email_tokens.get_by_token_hash_for_update(token_digest, "verify")
        if stored is None or stored.used_at is not None:
            raise AuthenticationError(
                "Invalid or already used verification token.",
                code="invalid_credentials",
            )

        now = datetime.now(UTC)
        if stored.expires_at <= now:
            raise AuthenticationError(
                "Verification token has expired.",
                code="token_expired",
            )

        user = await self._users.get_by_id(stored.user_id)
        if user is None or user.status != "active":
            raise AuthenticationError(
                "Invalid verification token.",
                code="invalid_credentials",
            )

        stored.used_at = now
        if user.email_verified_at is None:
            user.email_verified_at = now
        await self._session.commit()

        await self._enqueue_email(
            to_email=user.email,
            subject="Welcome to TenantForge",
            template_name="welcome",
            context={"full_name": user.full_name},
        )
        return MessageResponse(message="Email verified successfully.")

    async def resend_verification(self, user: User) -> MessageResponse:
        """Issue and queue a fresh email verification message (rate limited)."""
        if user.email_verified_at is not None:
            raise ConflictError("Email address is already verified.")

        key = _resend_verify_key(user.id)
        count = await self._redis.incr(key)
        if count == 1:
            await self._redis.expire(key, RESEND_VERIFY_WINDOW_SECONDS)
        if count > RESEND_VERIFY_MAX:
            ttl = await self._redis.ttl(key)
            retry_after = ttl if ttl and ttl > 0 else RESEND_VERIFY_WINDOW_SECONDS
            raise RateLimitedError(
                "Too many verification email requests. Try again later.",
                retry_after=retry_after,
            )

        raw_verify_token = await self._issue_verification_token(user)
        await record_audit_event(
            self._session,
            org_id=None,
            actor_type="user",
            actor_id=user.id,
            action="user.registered",
            resource_type="user",
            resource_id=user.id,
            metadata={"email": user.email},
        )
        await self._session.commit()

        verify_url = f"{self._settings.app_base_url}/verify-email?token={raw_verify_token}"
        await self._enqueue_email(
            to_email=user.email,
            subject="Verify your TenantForge email",
            template_name="verify_email",
            context={
                "full_name": user.full_name,
                "token": raw_verify_token,
                "verify_url": verify_url,
            },
        )
        return MessageResponse(message="Verification email queued.")

    async def forgot_password(self, payload: ForgotPasswordRequest) -> MessageResponse:
        """Queue a password reset email if the account exists, with enumeration safety."""
        email = str(payload.email).strip().lower()
        user = await self._users.get_by_email(email)

        # Generate and hash token unconditionally for uniform timing class.
        raw_reset_token = generate_refresh_token()
        token_digest = hash_token(raw_reset_token)

        if user is not None and user.status == "active":
            now = datetime.now(UTC)
            await self._email_tokens.invalidate_active_for_user(user.id, "reset", now)
            reset_record = EmailToken(
                user_id=user.id,
                purpose="reset",
                token_hash=token_digest,
                expires_at=now + timedelta(minutes=RESET_TOKEN_EXPIRE_MINUTES),
            )
            await self._email_tokens.create(reset_record)
            await self._session.commit()

            reset_url = f"{self._settings.app_base_url}/reset-password?token={raw_reset_token}"
            await self._enqueue_email(
                to_email=user.email,
                subject="Reset your TenantForge password",
                template_name="password_reset",
                context={
                    "full_name": user.full_name,
                    "token": raw_reset_token,
                    "reset_url": reset_url,
                },
            )

        return MessageResponse(
            message="If an account with that email exists, a password reset email has been sent."
        )

    async def reset_password(self, payload: ResetPasswordRequest) -> MessageResponse:
        """Reset password using a single-use reset token and revoke all sessions."""
        token_digest = hash_token(payload.token)
        stored = await self._email_tokens.get_by_token_hash_for_update(token_digest, "reset")
        if stored is None or stored.used_at is not None:
            raise AuthenticationError(
                "Invalid or already used reset token.",
                code="invalid_credentials",
            )

        now = datetime.now(UTC)
        if stored.expires_at <= now:
            raise AuthenticationError(
                "Reset token has expired.",
                code="token_expired",
            )

        user = await self._users.get_by_id(stored.user_id)
        if user is None or user.status != "active":
            raise AuthenticationError(
                "Invalid reset token.",
                code="invalid_credentials",
            )

        validate_password_policy(payload.new_password, user.email)

        user.password_hash = hash_password(payload.new_password)
        stored.used_at = now
        family_ids = await self._tokens.revoke_all_for_user(user.id, now)
        for family_id in family_ids:
            await self._denylist_session(family_id)
        await record_audit_event(
            self._session,
            org_id=None,
            actor_type="user",
            actor_id=user.id,
            action="auth.password.reset",
            resource_type="user",
            resource_id=user.id,
        )
        await self._session.commit()

        await self._enqueue_email(
            to_email=user.email,
            subject="Your TenantForge password was changed",
            template_name="password_changed",
            context={"full_name": user.full_name},
        )
        return MessageResponse(message="Password has been reset successfully.")

    async def change_password(
        self,
        user: User,
        current_session_id: uuid.UUID,
        payload: ChangePasswordRequest,
    ) -> MessageResponse:
        """Change authenticated user's password and revoke all other sessions."""
        if not verify_password(payload.current_password, user.password_hash):
            raise AuthenticationError(
                "Current password is incorrect.",
                code="invalid_credentials",
            )

        validate_password_policy(payload.new_password, user.email)
        if payload.new_password == payload.current_password:
            raise ValidationError(
                "New password must be different from your current password.",
                details={"field": "new_password", "rule": "different_password"},
            )

        now = datetime.now(UTC)
        user.password_hash = hash_password(payload.new_password)
        other_families = await self._tokens.revoke_other_sessions_for_user(
            user.id,
            current_session_id,
            now,
        )
        for family_id in other_families:
            await self._denylist_session(family_id)
        await record_audit_event(
            self._session,
            org_id=None,
            actor_type="user",
            actor_id=user.id,
            action="auth.password.changed",
            resource_type="user",
            resource_id=user.id,
        )
        await self._session.commit()

        await self._enqueue_email(
            to_email=user.email,
            subject="Your TenantForge password was changed",
            template_name="password_changed",
            context={"full_name": user.full_name},
        )
        return MessageResponse(message="Password changed successfully.")

    async def _check_lockout(self, email: str, ip_address: str | None) -> None:
        keys = [_lockout_email_key(email)]
        if ip_address:
            keys.append(_lockout_ip_key(ip_address))

        for key in keys:
            raw_count = await self._redis.get(key)
            if raw_count is not None and int(raw_count) >= LOCKOUT_MAX_FAILURES:
                ttl = await self._redis.ttl(key)
                retry_after = ttl if ttl and ttl > 0 else LOCKOUT_WINDOW_SECONDS
                raise RateLimitedError(
                    "Too many failed login attempts. Try again later.",
                    retry_after=retry_after,
                )

    async def _record_login_failure(self, email: str, ip_address: str | None) -> None:
        keys = [_lockout_email_key(email)]
        if ip_address:
            keys.append(_lockout_ip_key(ip_address))

        for key in keys:
            count = await self._redis.incr(key)
            if count == 1:
                await self._redis.expire(key, LOCKOUT_WINDOW_SECONDS)

    async def login(
        self,
        payload: LoginRequest,
        *,
        ip_address: str | None,
        user_agent: str | None,
    ) -> TokenPairResponse:
        """Authenticate credentials with lockout protection and issue a token pair."""
        email = str(payload.email).strip().lower()
        await self._check_lockout(email, ip_address)

        user = await self._users.get_by_email(email)
        candidate_hash = user.password_hash if user is not None else DUMMY_PASSWORD_HASH
        password_valid = verify_password(payload.password, candidate_hash)

        if user is None or not password_valid or user.status != "active":
            LOGIN_FAILURES.inc()
            await self._record_login_failure(email, ip_address)
            await record_audit_event(
                self._session,
                org_id=None,
                actor_type="user",
                actor_id=user.id if user is not None else None,
                action="auth.login.failed",
                resource_type="session",
                metadata={"email": email},
                ip_address=ip_address,
            )
            await self._session.commit()
            raise AuthenticationError(
                "Invalid email or password.",
                code="invalid_credentials",
            )

        await self._redis.delete(_lockout_email_key(email))

        now = datetime.now(UTC)
        family_id = uuid7()
        raw_refresh = generate_refresh_token()

        refresh_record = RefreshToken(
            user_id=user.id,
            token_hash=hash_token(raw_refresh),
            family_id=family_id,
            expires_at=now + timedelta(days=self._settings.refresh_token_expire_days),
            user_agent=user_agent[:512] if user_agent else None,
            ip_address=ip_address[:45] if ip_address else None,
            last_used_at=now,
        )
        await self._tokens.create(refresh_record)
        user.last_login_at = now
        await record_audit_event(
            self._session,
            org_id=None,
            actor_type="user",
            actor_id=user.id,
            action="auth.login.succeeded",
            resource_type="session",
            resource_id=family_id,
            ip_address=ip_address,
        )

        access_token = create_access_token(
            user_id=user.id,
            session_id=family_id,
            is_platform_admin=user.is_platform_admin,
            settings=self._settings,
        )
        return TokenPairResponse(
            access_token=access_token,
            refresh_token=raw_refresh,
            expires_in=self._settings.access_token_expire_minutes * 60,
        )

    async def refresh(
        self,
        payload: RefreshRequest,
        *,
        ip_address: str | None,
        user_agent: str | None,
    ) -> TokenPairResponse:
        """Rotate a refresh token and revoke the whole family if reuse is detected."""
        token_digest = hash_token(payload.refresh_token)
        stored = await self._tokens.get_by_token_hash_for_update(token_digest)
        if stored is None:
            raise AuthenticationError(
                "Invalid refresh token.",
                code="invalid_credentials",
            )

        now = datetime.now(UTC)
        if stored.revoked_at is not None or stored.replaced_by_id is not None:
            await self._tokens.revoke_family(stored.family_id, now)
            await self._denylist_session(stored.family_id)
            await record_audit_event(
                self._session,
                org_id=None,
                actor_type="user",
                actor_id=stored.user_id,
                action="auth.refresh_token.reuse_detected",
                resource_type="session",
                resource_id=stored.family_id,
                metadata={"token_id": str(stored.id)},
                ip_address=ip_address,
            )
            await self._session.commit()
            logger.warning(
                "refresh_token_reuse_detected",
                user_id=str(stored.user_id),
                family_id=str(stored.family_id),
                token_id=str(stored.id),
            )
            raise AuthenticationError(
                "Refresh token reuse detected. Session revoked.",
                code="unauthenticated",
            )

        if stored.expires_at <= now:
            stored.revoked_at = now
            await self._session.commit()
            raise AuthenticationError(
                "Refresh token has expired.",
                code="token_expired",
            )

        user = await self._users.get_by_id(stored.user_id)
        if user is None or user.status != "active":
            await self._tokens.revoke_family(stored.family_id, now)
            await self._denylist_session(stored.family_id)
            await self._session.commit()
            raise AuthenticationError(
                "Invalid refresh token.",
                code="unauthenticated",
            )

        new_raw_refresh = generate_refresh_token()
        new_token_id = uuid7()
        replacement = RefreshToken(
            id=new_token_id,
            user_id=user.id,
            token_hash=hash_token(new_raw_refresh),
            family_id=stored.family_id,
            parent_id=stored.id,
            expires_at=now + timedelta(days=self._settings.refresh_token_expire_days),
            user_agent=(user_agent[:512] if user_agent else stored.user_agent),
            ip_address=(ip_address[:45] if ip_address else stored.ip_address),
            last_used_at=now,
        )
        await self._tokens.create(replacement)
        stored.revoked_at = now
        stored.replaced_by_id = new_token_id
        stored.last_used_at = now

        access_token = create_access_token(
            user_id=user.id,
            session_id=stored.family_id,
            is_platform_admin=user.is_platform_admin,
            settings=self._settings,
        )
        return TokenPairResponse(
            access_token=access_token,
            refresh_token=new_raw_refresh,
            expires_in=self._settings.access_token_expire_minutes * 60,
        )

    async def logout(self, *, session_id: uuid.UUID, user_id: uuid.UUID | None = None) -> None:
        """Revoke the current session family and denylist its sid in Redis."""
        now = datetime.now(UTC)
        await self._tokens.revoke_family(session_id, now)
        await self._denylist_session(session_id)
        await record_audit_event(
            self._session,
            org_id=None,
            actor_type="user",
            actor_id=user_id,
            action="auth.logout",
            resource_type="session",
            resource_id=session_id,
        )

    async def logout_all(self, *, user_id: uuid.UUID) -> None:
        """Revoke every active session family for the user and denylist their sids."""
        now = datetime.now(UTC)
        family_ids = await self._tokens.revoke_all_for_user(user_id, now)
        for family_id in family_ids:
            await self._denylist_session(family_id)
        await record_audit_event(
            self._session,
            org_id=None,
            actor_type="user",
            actor_id=user_id,
            action="auth.logout_all",
            resource_type="user",
            resource_id=user_id,
            metadata={"revoked_sessions": len(family_ids)},
        )

    async def _denylist_session(self, session_id: uuid.UUID) -> None:
        ttl_seconds = self._settings.access_token_expire_minutes * 60
        await self._redis.set(sid_denylist_key(session_id), "1", ex=ttl_seconds)
