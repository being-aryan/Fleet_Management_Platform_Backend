from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ReviewCreate(BaseModel):
    booking_id: UUID
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=4000)

    @field_validator("comment")
    @classmethod
    def normalize_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class ReviewUpdate(BaseModel):
    rating: int | None = Field(default=None, ge=1, le=5)
    comment: str | None = Field(default=None, max_length=4000)
    is_visible: bool | None = None

    @field_validator("comment")
    @classmethod
    def normalize_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def validate_fields(self) -> ReviewUpdate:
        if not self.model_fields_set:
            raise ValueError("At least one review field must be supplied")
        if "rating" in self.model_fields_set and self.rating is None:
            raise ValueError("rating cannot be null")
        if "is_visible" in self.model_fields_set and self.is_visible is None:
            raise ValueError("is_visible cannot be null")
        return self


class ReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    booking_id: UUID
    customer_id: UUID
    vehicle_id: UUID
    rating: int
    comment: str | None
    is_visible: bool
    created_at: datetime
    updated_at: datetime


class ReviewPage(BaseModel):
    items: list[ReviewResponse]
    total: int
    page: int
    page_size: int
    average_rating: float | None
    rating_breakdown: dict[int, int]
