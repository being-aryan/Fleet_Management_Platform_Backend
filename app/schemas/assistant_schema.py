from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.assistant_model import AssistantSender
from app.models.support_model import TicketCategory, TicketPriority, TicketStatus

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _strip_required(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    return cleaned


class AssistantQuickOption(BaseModel):
    code: str
    label: str
    description: str
    category: str | None = None
    requires_auth: bool = False
    is_other: bool = False


class AssistantStaticPageSummary(BaseModel):
    slug: str
    title: str


class AssistantMenuResponse(BaseModel):
    greeting: str
    restricted_scope_notice: str
    faq_categories: list[str]
    static_pages: list[AssistantStaticPageSummary]
    preset_questions: list[AssistantQuickOption]
    live_actions: list[AssistantQuickOption]
    other_option: AssistantQuickOption


class AssistantChatRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "message": "how to book a car",
                "channel": "WEB",
            }
        }
    )

    session_id: UUID | None = None
    message: str = Field(min_length=1, max_length=2000)
    action_code: str | None = Field(default=None, max_length=64)
    booking_id: UUID | None = None
    channel: str = Field(default="WEB", min_length=2, max_length=32)

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        return _strip_required(value, "message")

    @field_validator("action_code")
    @classmethod
    def normalize_action_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper()
        return cleaned or None

    @field_validator("channel")
    @classmethod
    def normalize_channel(cls, value: str) -> str:
        return _strip_required(value, "channel").upper()


class AssistantActionCard(BaseModel):
    type: str
    label: str
    endpoint: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class AssistantFaqMatch(BaseModel):
    id: UUID
    category: str
    question: str
    answer: str


class AssistantVehicleRecommendation(BaseModel):
    id: UUID
    brand: str
    model: str
    fuel_type: str
    transmission: str
    seating_capacity: int
    price_per_hour: Decimal
    price_per_day: Decimal
    security_deposit: Decimal


class AssistantChatResponse(BaseModel):
    session_id: UUID
    reply: str
    intent: str
    was_answered: bool
    can_escalate: bool
    suggested_category: TicketCategory | None = None
    suggested_priority: TicketPriority | None = None
    matched_faqs: list[AssistantFaqMatch] = Field(default_factory=list)
    recommended_vehicles: list[AssistantVehicleRecommendation] = Field(default_factory=list)
    suggested_actions: list[AssistantActionCard] = Field(default_factory=list)
    follow_up_options: list[AssistantQuickOption] = Field(default_factory=list)


class AssistantEscalateRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "question": "My Fastag toll was charged twice after trip completion",
                "guest_name": "Aryan Tiwari",
                "guest_email": "aryan@example.com",
            }
        }
    )

    session_id: UUID | None = None
    question: str = Field(min_length=5, max_length=4000)
    subject: str | None = Field(default=None, min_length=3, max_length=200)
    category: TicketCategory | None = None
    priority: TicketPriority | None = None
    booking_id: UUID | None = None
    guest_name: str | None = Field(default=None, min_length=2, max_length=120)
    guest_email: str | None = Field(default=None, min_length=3, max_length=320)

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        return _strip_required(value, "question")

    @field_validator("subject")
    @classmethod
    def normalize_subject(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("guest_name")
    @classmethod
    def normalize_guest_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("guest_name cannot be blank")
        return cleaned

    @field_validator("guest_email")
    @classmethod
    def normalize_guest_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().casefold()
        if not _EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized

    @model_validator(mode="after")
    def validate_guest_fields(self) -> AssistantEscalateRequest:
        if self.guest_name is not None and self.guest_email is None:
            raise ValueError("guest_email is required when guest_name is supplied")
        return self


class AssistantEscalateResponse(BaseModel):
    ticket_id: UUID
    ticket_number: str
    category: TicketCategory
    priority: TicketPriority
    status: TicketStatus
    subject: str
    message: str


class AssistantMessageRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    sender: AssistantSender
    action_code: str | None
    message: str
    was_answered: bool
    escalated_ticket_id: UUID | None
    created_at: datetime


class AssistantUnresolvedQueryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    action_code: str | None
    message: str
    escalated_ticket_id: UUID | None
    created_at: datetime


class AssistantInsightsResponse(BaseModel):
    unresolved_total: int
    escalated_total: int
    items: list[AssistantUnresolvedQueryItem]
