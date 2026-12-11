import re
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class PaymentMethodCreate(BaseModel):
    code: str = Field(min_length=2, max_length=40)
    display_name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        code = value.strip().upper()
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,39}", code) is None:
            raise ValueError(
                "Code must start with a letter and contain only letters, digits, or '_'"
            )
        return code

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str) -> str:
        display_name = value.strip()
        if not display_name:
            raise ValueError("Display name cannot be blank")
        return display_name

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        description = value.strip()
        return description or None


class PaymentMethodUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=2, max_length=40)
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def require_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be supplied")
        for field in ("code", "display_name"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self

    @field_validator("code")
    @classmethod
    def normalize_optional_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.strip().upper()
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,39}", code) is None:
            raise ValueError(
                "Code must start with a letter and contain only letters, digits, or '_'"
            )
        return code

    @field_validator("display_name")
    @classmethod
    def normalize_optional_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        display_name = value.strip()
        if not display_name:
            raise ValueError("Display name cannot be blank")
        return display_name

    @field_validator("description")
    @classmethod
    def normalize_optional_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        description = value.strip()
        return description or None


class PaymentMethodStatusUpdate(BaseModel):
    is_active: bool


class PaymentMethodResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    display_name: str
    description: str | None
    is_active: bool
