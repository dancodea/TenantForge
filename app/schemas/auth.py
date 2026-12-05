import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RegisterRequest(BaseModel):
    """POST /api/v1/auth/register payload."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    full_name: str = Field(min_length=1, max_length=120)


class RegisterResponse(BaseModel):
    """POST /api/v1/auth/register response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    email_verified: bool
    created_at: datetime


class LoginRequest(BaseModel):
    """POST /api/v1/auth/login payload."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenPairResponse(BaseModel):
    """Access + refresh token response matching section 9.4."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class RefreshRequest(BaseModel):
    """POST /api/v1/auth/refresh payload."""

    refresh_token: str = Field(min_length=1)


class VerifyEmailRequest(BaseModel):
    """POST /api/v1/auth/verify-email payload."""

    token: str = Field(min_length=1)


class ForgotPasswordRequest(BaseModel):
    """POST /api/v1/auth/forgot-password payload."""

    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """POST /api/v1/auth/reset-password payload."""

    token: str = Field(min_length=1)
    new_password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    """POST /api/v1/auth/change-password payload."""

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class MessageResponse(BaseModel):
    """Generic message response payload."""

    message: str
