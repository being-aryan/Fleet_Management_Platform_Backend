from __future__ import annotations

from contextvars import ContextVar, Token
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.models.booking_model import Booking, DriverAssignment
from app.models.fleet_model import (
    Branch,
    Driver,
    Vehicle,
    VehicleCategory,
    VehicleDocument,
    VehicleImage,
    VehicleRentalOption,
)
from app.models.identity_model import (
    OtpVerification,
    Role,
    RolePermission,
    User,
    UserRole,
    UserSession,
)
from app.models.inspection_model import VehicleInspection
from app.models.invoice_model import Invoice
from app.models.maintenance_model import MaintenanceRecord
from app.models.payment_method_model import PaymentMethod
from app.models.payment_model import CustomerSubscription, PaymentTransaction, SubscriptionPlan
from app.models.review_model import Review
from app.models.support_model import FaqItem, StaticContent, SupportTicket

AuditRequestContext = dict[str, str | None]
_request_context: ContextVar[AuditRequestContext | None] = ContextVar(
    "audit_request_context", default=None
)
_sensitive_markers = (
    "password",
    "token",
    "otp",
    "secret",
    "signature",
    "authorization",
    "ip_address",
    "email",
    "phone",
    "license",
    "document_number",
    "address",
    "first_name",
    "last_name",
)
_audited_models = (
    Branch,
    Booking,
    CustomerSubscription,
    Driver,
    DriverAssignment,
    FaqItem,
    Invoice,
    MaintenanceRecord,
    OtpVerification,
    PaymentMethod,
    PaymentTransaction,
    Review,
    Role,
    RolePermission,
    StaticContent,
    SubscriptionPlan,
    SupportTicket,
    User,
    UserRole,
    UserSession,
    Vehicle,
    VehicleCategory,
    VehicleDocument,
    VehicleImage,
    VehicleInspection,
    VehicleRentalOption,
)


def set_audit_request_context(
    *, request_id: str, ip_address: str | None
) -> Token[AuditRequestContext | None]:
    return _request_context.set({"request_id": request_id, "ip_address": ip_address})


def reset_audit_request_context(token: Token[AuditRequestContext | None]) -> None:
    _request_context.reset(token)


def set_audit_actor(session: Any, actor_user_id: UUID | None) -> None:
    session.sync_session.info["audit_actor_user_id"] = actor_user_id


def _json_value(value: Any, *, field_name: str | None = None) -> Any:
    if field_name and any(marker in field_name.casefold() for marker in _sensitive_markers):
        return "[REDACTED]"
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_value(item, field_name=str(key)) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_value(item) for item in value]
    return str(value)


def _all_values(instance: object) -> dict[str, Any]:
    state = inspect(instance)
    return {
        attribute.key: _json_value(getattr(instance, attribute.key), field_name=attribute.key)
        for attribute in state.mapper.column_attrs
    }


def _changed_values(instance: object) -> tuple[dict[str, Any], dict[str, Any]]:
    state = inspect(instance)
    old_values: dict[str, Any] = {}
    new_values: dict[str, Any] = {}
    for attribute in state.mapper.column_attrs:
        history = state.attrs[attribute.key].history
        if not history.has_changes():
            continue
        old_value = history.deleted[0] if history.deleted else None
        new_value = getattr(instance, attribute.key)
        old_values[attribute.key] = _json_value(old_value, field_name=attribute.key)
        new_values[attribute.key] = _json_value(new_value, field_name=attribute.key)
    return old_values, new_values


@event.listens_for(Session, "before_flush")
def capture_audit_changes(session: Session, flush_context: object, instances: object) -> None:
    if session.info.get("audit_disabled"):
        return
    request_context = _request_context.get() or {"request_id": None, "ip_address": None}
    actor_user_id = session.info.get("audit_actor_user_id")
    from app.models.audit_model import AuditLog

    for instance in tuple(session.new):
        if not isinstance(instance, _audited_models):
            continue
        resource_id = getattr(instance, "id", None)
        if resource_id is None:
            resource_id = uuid4()
            instance.id = resource_id
        session.add(
            AuditLog(
                actor_user_id=actor_user_id,
                action=f"{instance.__tablename__}.created",
                resource_type=instance.__tablename__,
                resource_id=resource_id,
                old_values=None,
                new_values=_all_values(instance),
                ip_address=request_context["ip_address"],
                request_id=request_context["request_id"],
            )
        )
    for instance in tuple(session.dirty):
        if not isinstance(instance, _audited_models) or not session.is_modified(
            instance, include_collections=False
        ):
            continue
        old_values, new_values = _changed_values(instance)
        if not new_values:
            continue
        session.add(
            AuditLog(
                actor_user_id=actor_user_id,
                action=f"{instance.__tablename__}.updated",
                resource_type=instance.__tablename__,
                resource_id=getattr(instance, "id", None),
                old_values=old_values,
                new_values=new_values,
                ip_address=request_context["ip_address"],
                request_id=request_context["request_id"],
            )
        )
    for instance in tuple(session.deleted):
        if not isinstance(instance, _audited_models):
            continue
        session.add(
            AuditLog(
                actor_user_id=actor_user_id,
                action=f"{instance.__tablename__}.deleted",
                resource_type=instance.__tablename__,
                resource_id=getattr(instance, "id", None),
                old_values=_all_values(instance),
                new_values=None,
                ip_address=request_context["ip_address"],
                request_id=request_context["request_id"],
            )
        )
