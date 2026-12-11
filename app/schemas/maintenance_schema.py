from datetime import datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.maintenance_model import MaintenanceStatus


class MaintenanceCreate(BaseModel):
    vehicle_id: UUID
    maintenance_type: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=4000)
    scheduled_at: datetime
    scheduled_end_at: datetime
    service_provider: str | None = Field(default=None, max_length=160)

    @field_validator("maintenance_type", "description")
    @classmethod
    def require_nonblank_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be blank")
        return normalized

    @field_validator("service_provider")
    @classmethod
    def normalize_service_provider(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def validate_schedule(self) -> Self:
        if self.scheduled_at.tzinfo is None or self.scheduled_end_at.tzinfo is None:
            raise ValueError("Maintenance schedule times must include a timezone")
        if self.scheduled_at >= self.scheduled_end_at:
            raise ValueError("scheduled_end_at must be after scheduled_at")
        return self


class MaintenanceUpdate(BaseModel):
    maintenance_type: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, min_length=1, max_length=4000)
    scheduled_at: datetime | None = None
    scheduled_end_at: datetime | None = None
    service_provider: str | None = Field(default=None, max_length=160)
    status: MaintenanceStatus | None = None

    @field_validator("maintenance_type", "description")
    @classmethod
    def normalize_required_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be blank")
        return normalized

    @field_validator("service_provider")
    @classmethod
    def normalize_optional_service_provider(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be supplied")
        for field in (
            "maintenance_type",
            "description",
            "scheduled_at",
            "scheduled_end_at",
            "status",
        ):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        for field in ("scheduled_at", "scheduled_end_at"):
            value = getattr(self, field)
            if value is not None and value.tzinfo is None:
                raise ValueError("Maintenance schedule times must include a timezone")
        if (
            self.scheduled_at is not None
            and self.scheduled_end_at is not None
            and self.scheduled_at >= self.scheduled_end_at
        ):
            raise ValueError("scheduled_end_at must be after scheduled_at")
        return self


class MaintenanceComplete(BaseModel):
    cost: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)


class MaintenanceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vehicle_id: UUID
    maintenance_type: str
    description: str
    scheduled_at: datetime
    scheduled_end_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    service_provider: str | None
    cost: Decimal | None
    status: MaintenanceStatus


class MaintenancePage(BaseModel):
    items: list[MaintenanceResponse]
    total: int
    page: int
    page_size: int
