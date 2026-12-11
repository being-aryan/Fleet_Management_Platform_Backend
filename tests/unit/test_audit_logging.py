from typing import cast
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.audit import (
    capture_audit_changes,
    reset_audit_request_context,
    set_audit_request_context,
)
from app.models.audit_model import AuditLog
from app.models.identity_model import User


def test_new_identity_changes_are_recorded_with_redacted_secrets() -> None:
    user = User(
        first_name="Ariya",
        last_name="Tiwari",
        email="ariya@example.com",
        password_hash="secret-password-hash",
    )
    actor_id = uuid4()
    session = Mock()
    session.new = {user}
    session.dirty = set()
    session.deleted = set()
    session.info = {"audit_actor_user_id": actor_id}
    token = set_audit_request_context(request_id="request-123", ip_address="127.0.0.1")

    try:
        capture_audit_changes(cast(Session, session), None, None)
    finally:
        reset_audit_request_context(token)

    audit = session.add.call_args.args[0]
    assert isinstance(audit, AuditLog)
    assert audit.actor_user_id == actor_id
    assert audit.action == "users.created"
    assert audit.resource_id == user.id
    assert audit.new_values["password_hash"] == "[REDACTED]"
    assert audit.request_id == "request-123"
    assert audit.ip_address == "127.0.0.1"
