import re
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROLE_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{1,79}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
RESTRICTED_PERMISSIONS = frozenset({"*:*", "admins:manage", "roles:manage"})
NON_SUBADMIN_ROLES = frozenset({"SUPER_ADMIN", "CUSTOMER", "DRIVER"})
SYSTEM_ROLES = frozenset(
    {
        "SUPER_ADMIN",
        "ADMIN",
        "FLEET_MANAGER",
        "CUSTOMER_SUPPORT",
        "OPERATIONS_STAFF",
        "DRIVER",
        "CUSTOMER",
    }
)


def _normalize_permissions(value: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in value:
        perm = raw.strip().casefold()
        if not perm:
            raise ValueError("Permission name cannot be blank")
        if perm in RESTRICTED_PERMISSIONS:
            raise ValueError(f"Restricted permission cannot be assigned: {perm}")
        if perm in seen:
            raise ValueError("Permission names must be unique")
        seen.add(perm)
        normalized.append(perm)
    return normalized


def _normalize_subadmin_roles(value: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in value:
        role = raw.strip().upper()
        if not role:
            raise ValueError("Role name cannot be blank")
        if role in NON_SUBADMIN_ROLES:
            raise ValueError(f"Role {role} cannot be managed via sub-admin endpoints")
        if role in seen:
            raise ValueError("Role names must be unique")
        seen.add(role)
        normalized.append(role)
    return normalized


class PermissionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    resource: str
    action: str


class RoleDetailResponse(BaseModel):
    id: UUID
    name: str
    description: str | None
    is_system: bool
    permissions: list[str]


class RoleCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str | None = Field(default=None, max_length=255)
    permissions: list[str] = Field(min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not ROLE_NAME_PATTERN.fullmatch(normalized):
            raise ValueError(
                "Role name must start with A-Z and contain only A-Z, 0-9, or underscores"
            )
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("permissions")
    @classmethod
    def validate_permissions(cls, value: list[str]) -> list[str]:
        return _normalize_permissions(value)


class RoleUpdateRequest(BaseModel):
    description: str | None = Field(default=None, max_length=255)
    permissions: list[str] | None = Field(default=None, min_length=1, max_length=50)

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("permissions")
    @classmethod
    def validate_permissions(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_permissions(value)

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be supplied")
        if "permissions" in self.model_fields_set and self.permissions is None:
            raise ValueError("permissions cannot be null")
        return self


class SubAdminCreateRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=320)
    phone: str | None = Field(default=None, max_length=32)
    password: str = Field(min_length=12, max_length=128)
    roles: list[str] = Field(min_length=1, max_length=10)
    is_active: bool = True
    is_email_verified: bool = True

    @field_validator("first_name", "last_name")
    @classmethod
    def trim_name(cls, value: str) -> str:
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

    @field_validator("roles")
    @classmethod
    def validate_roles(cls, value: list[str]) -> list[str]:
        return _normalize_subadmin_roles(value)


class SubAdminUpdateRequest(BaseModel):
    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: str | None = Field(default=None, max_length=32)
    password: str | None = Field(default=None, min_length=12, max_length=128)
    roles: list[str] | None = Field(default=None, min_length=1, max_length=10)
    is_active: bool | None = None
    is_blocked: bool | None = None

    @field_validator("first_name", "last_name")
    @classmethod
    def trim_optional_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Name cannot be blank")
        return normalized

    @field_validator("phone")
    @classmethod
    def normalize_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("roles")
    @classmethod
    def validate_roles(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_subadmin_roles(value)

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be supplied")
        required_if_present = (
            "first_name",
            "last_name",
            "password",
            "roles",
            "is_active",
            "is_blocked",
        )
        for field in required_if_present:
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self
