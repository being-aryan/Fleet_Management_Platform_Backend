from __future__ import annotations

import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.support_model import TicketCategory, TicketPriority, TicketStatus

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _strip_required(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    return cleaned


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip() or None


def _normalize_category(value: str) -> str:
    return _strip_required(value, "category").upper()


def _normalize_slug(value: str) -> str:
    cleaned = value.strip().lower()
    if not SLUG_PATTERN.fullmatch(cleaned):
        raise ValueError("slug must be lowercase kebab-case (a-z, 0-9, single hyphens)")
    return cleaned


class SupportTicketCreate(BaseModel):
    booking_id: UUID | None = None
    category: TicketCategory = TicketCategory.GENERAL
    priority: TicketPriority = TicketPriority.MEDIUM
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5, max_length=5000)

    @field_validator("subject")
    @classmethod
    def validate_subject(cls, value: str) -> str:
        return _strip_required(value, "subject")

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        return _strip_required(value, "description")


class SupportTicketMessageCreate(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    is_internal_note: bool = False

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        return _strip_required(value, "message")


class SupportTicketUpdate(BaseModel):
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assigned_to: UUID | None = None
    resolution_note: str | None = Field(default=None, max_length=4000)

    @field_validator("resolution_note")
    @classmethod
    def normalize_resolution_note(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @model_validator(mode="after")
    def validate_fields(self) -> SupportTicketUpdate:
        if not self.model_fields_set:
            raise ValueError("At least one ticket field must be supplied")
        for non_nullable in ("status", "priority"):
            if non_nullable in self.model_fields_set and getattr(self, non_nullable) is None:
                raise ValueError(f"{non_nullable} cannot be null")
        return self


class SupportTicketMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_id: UUID
    sender_id: UUID
    sender_role: str
    message: str
    is_internal_note: bool
    created_at: datetime


class SupportTicketResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_number: str
    user_id: UUID | None
    guest_name: str | None = None
    guest_email: str | None = None
    booking_id: UUID | None
    assigned_to: UUID | None
    category: TicketCategory
    priority: TicketPriority
    status: TicketStatus
    subject: str
    description: str
    resolution_note: str | None
    resolved_at: datetime | None
    closed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SupportTicketDetailResponse(SupportTicketResponse):
    messages: list[SupportTicketMessageResponse]


class SupportTicketPage(BaseModel):
    items: list[SupportTicketResponse]
    total: int
    page: int
    page_size: int


class FaqCreate(BaseModel):
    category: str = Field(default="GENERAL", min_length=2, max_length=80)
    question: str = Field(min_length=5, max_length=300)
    answer: str = Field(min_length=2, max_length=8000)
    display_order: int = Field(default=0, ge=0)
    is_published: bool = True

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str) -> str:
        return _normalize_category(value)

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        return _strip_required(value, "question")

    @field_validator("answer")
    @classmethod
    def validate_answer(cls, value: str) -> str:
        return _strip_required(value, "answer")


class FaqUpdate(BaseModel):
    category: str | None = Field(default=None, min_length=2, max_length=80)
    question: str | None = Field(default=None, min_length=5, max_length=300)
    answer: str | None = Field(default=None, min_length=2, max_length=8000)
    display_order: int | None = Field(default=None, ge=0)
    is_published: bool | None = None

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str | None) -> str | None:
        return None if value is None else _normalize_category(value)

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value, "question")

    @field_validator("answer")
    @classmethod
    def validate_answer(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value, "answer")

    @model_validator(mode="after")
    def validate_fields(self) -> FaqUpdate:
        if not self.model_fields_set:
            raise ValueError("At least one FAQ field must be supplied")
        for non_nullable in ("category", "question", "answer", "display_order", "is_published"):
            if non_nullable in self.model_fields_set and getattr(self, non_nullable) is None:
                raise ValueError(f"{non_nullable} cannot be null")
        return self


class FaqResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    category: str
    question: str
    answer: str
    display_order: int
    is_published: bool
    created_by: UUID | None
    updated_by: UUID | None
    created_at: datetime
    updated_at: datetime


class FaqPage(BaseModel):
    items: list[FaqResponse]
    total: int
    page: int
    page_size: int


class StaticContentCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=100)
    title: str = Field(min_length=2, max_length=200)
    summary: str | None = Field(default=None, max_length=500)
    content: str = Field(min_length=1, max_length=50000)
    is_published: bool = True

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str) -> str:
        return _normalize_slug(value)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _strip_required(value, "title")

    @field_validator("summary")
    @classmethod
    def normalize_summary(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        return _strip_required(value, "content")


class StaticContentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    summary: str | None = Field(default=None, max_length=500)
    content: str | None = Field(default=None, min_length=1, max_length=50000)
    is_published: bool | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value, "title")

    @field_validator("summary")
    @classmethod
    def normalize_summary(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str | None) -> str | None:
        return None if value is None else _strip_required(value, "content")

    @model_validator(mode="after")
    def validate_fields(self) -> StaticContentUpdate:
        if not self.model_fields_set:
            raise ValueError("At least one static content field must be supplied")
        for non_nullable in ("title", "content", "is_published"):
            if non_nullable in self.model_fields_set and getattr(self, non_nullable) is None:
                raise ValueError(f"{non_nullable} cannot be null")
        return self


class StaticContentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    slug: str
    title: str
    summary: str | None
    content: str
    version: int
    is_published: bool
    updated_by: UUID | None
    created_at: datetime
    updated_at: datetime


class StaticContentPage(BaseModel):
    items: list[StaticContentResponse]
    total: int
    page: int
    page_size: int
