import uuid
from datetime import UTC, datetime, timedelta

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
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    RegisterResponse,
    TokenPairResponse,
)

logger = get_logger(__name__)

LOCKOUT_MAX_FAILURES = 5
LOCKOUT_WINDOW_SECONDS = 15 * 60


def _lockout_email_key(email: str) -> str:
    return f"auth:lockout:email:{email}"


def _lockout_ip_key(ip_address: str) -> str:
    return f"auth:lockout:ip:{ip_address}"


def sid_denylist_key(session_id: uuid.UUID) -> str:
    """Return Redis key for a revoked session's access token denylist entry."""
    return f"auth:denylist:sid:{session_id}"


class AuthService:
    """Business logic for user registration, login, refresh rotation, and logout."""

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

    async def register(self, payload: RegisterRequest) -> RegisterResponse:
        """Create a new user account after validating email and password policy."""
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

        return RegisterResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            email_verified=user.email_verified_at is not None,
            created_at=user.created_at,
        )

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
            await self._record_login_failure(email, ip_address)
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

    async def logout(self, *, session_id: uuid.UUID) -> None:
        """Revoke the current session family and denylist its sid in Redis."""
        now = datetime.now(UTC)
        await self._tokens.revoke_family(session_id, now)
        await self._denylist_session(session_id)

    async def logout_all(self, *, user_id: uuid.UUID) -> None:
        """Revoke every active session family for the user and denylist their sids."""
        now = datetime.now(UTC)
        family_ids = await self._tokens.revoke_all_for_user(user_id, now)
        for family_id in family_ids:
            await self._denylist_session(family_id)

    async def _denylist_session(self, session_id: uuid.UUID) -> None:
        ttl_seconds = self._settings.access_token_expire_minutes * 60
        await self._redis.set(sid_denylist_key(session_id), "1", ex=ttl_seconds)
