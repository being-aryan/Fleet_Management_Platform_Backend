import re
from datetime import UTC, date, datetime
from ipaddress import IPv4Address, IPv6Address
from typing import Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from app.models.identity_model import LicenseVerificationStatus

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=320)
    phone: str | None = Field(default=None, max_length=32)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("first_name", "last_name")
    @classmethod
    def trim_names(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Name cannot be blank")
        return normalized

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized

    @field_validator("phone")
    @classmethod
    def normalize_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class VerifyEmailRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    code: str = Field(pattern=r"^\d{6}$")

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized


class ResendOtpRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized


class ForgotPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized


class ResetPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    code: str = Field(pattern=r"^\d{6}$")
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    first_name: str
    last_name: str
    email: str
    is_email_verified: bool


class TokenResponse(BaseModel):
    token_type: str = "bearer"
    access_token: str
    refresh_token: str
    access_expires_in: int
    user: UserSummary


class MfaChallengeResponse(BaseModel):
    mfa_required: Literal[True] = True
    mfa_token: str
    expires_in: int
    message: str = "A 6-digit verification code has been sent to your email"
    user: UserSummary


class Verify2FaRequest(BaseModel):
    mfa_token: str = Field(min_length=20, max_length=256)
    code: str = Field(pattern=r"^\d{6}$")


class Resend2FaRequest(BaseModel):
    mfa_token: str = Field(min_length=20, max_length=256)


class RegistrationResponse(BaseModel):
    user_id: UUID
    email: str
    verification_required: bool = True


class UserSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    device_name: str | None
    ip_address: str | None
    expires_at: datetime
    revoked_at: datetime | None
    created_at: datetime
    is_current: bool = False

    @field_validator("ip_address", mode="before")
    @classmethod
    def serialize_ip_address(cls, value: str | IPv4Address | IPv6Address | None) -> str | None:
        if isinstance(value, IPv4Address | IPv6Address):
            return str(value)
        return value


class UserSessionsResponse(BaseModel):
    items: list[UserSessionResponse]


class UserBlockRequest(BaseModel):
    is_blocked: bool


class UserStatusResponse(BaseModel):
    id: UUID
    is_blocked: bool
    token_version: int


class UserProfileResponse(UserSummary):
    phone: str | None = None
    driving_license_number: str | None = None
    driving_license_expiry: date | None = None
    license_verification_status: LicenseVerificationStatus = LicenseVerificationStatus.UNVERIFIED
    roles: list[str] = Field(default_factory=list)

    @field_serializer("driving_license_number")
    def mask_driving_license_number(self, value: str | None) -> str | None:
        return "••••" if value else None


class ProfileUpdateRequest(BaseModel):
    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: str | None = Field(default=None, max_length=32)

    @field_validator("first_name", "last_name")
    @classmethod
    def normalize_optional_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Name cannot be blank")
        return normalized

    @field_validator("phone")
    @classmethod
    def normalize_optional_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be supplied")
        for field in ("first_name", "last_name"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class DrivingLicenseSubmitRequest(BaseModel):
    license_number: str = Field(min_length=1, max_length=100)
    license_expiry_date: date

    @field_validator("license_number")
    @classmethod
    def normalize_license(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("License number cannot be blank")
        return normalized

    @field_validator("license_expiry_date")
    @classmethod
    def validate_expiry(cls, value: date) -> date:
        if value < datetime.now(UTC).date():
            raise ValueError("Driving license must not be expired")
        return value


class CustomerLicenseVerificationUpdate(BaseModel):
    verification_status: Literal[
        LicenseVerificationStatus.VERIFIED,
        LicenseVerificationStatus.REJECTED,
    ]


class UserRolesUpdateRequest(BaseModel):
    roles: list[str] = Field(min_length=1, max_length=10)

    @field_validator("roles")
    @classmethod
    def normalize_roles(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for role in value:
            name = role.strip().upper()
            if not name:
                raise ValueError("Role name cannot be blank")
            if name in seen:
                raise ValueError("Role names must be unique")
            seen.add(name)
            normalized.append(name)
        return normalized


class UserAdminResponse(UserProfileResponse):
    is_active: bool
    is_blocked: bool
    token_version: int
    created_at: datetime


class UserAdminPage(BaseModel):
    items: list[UserAdminResponse]
    total: int
    page: int
    page_size: int
