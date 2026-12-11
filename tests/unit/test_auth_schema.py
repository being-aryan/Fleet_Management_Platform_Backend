from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.auth_schema import (
    LoginRequest,
    RegisterRequest,
    ResetPasswordRequest,
    UserSessionResponse,
)


def test_registration_normalizes_email_and_names() -> None:
    payload = RegisterRequest(
        first_name=" Aryan ",
        last_name=" Tiwari ",
        email="Aryan.Tiwari@example.com",
        password="long-and-strong-password",
    )

    assert payload.first_name == "Aryan"
    assert payload.last_name == "Tiwari"
    assert payload.email == "aryan.tiwari@example.com"


def test_registration_rejects_invalid_email_and_short_password() -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(
            first_name="A",
            last_name="B",
            email="not-an-email",
            password="short",
        )


def test_login_normalizes_email() -> None:
    payload = LoginRequest(email="USER@example.com", password="secret")

    assert payload.email == "user@example.com"


def test_password_reset_requires_six_digit_code_and_long_password() -> None:
    payload = ResetPasswordRequest(
        email="USER@example.com",
        code="012345",
        new_password="a-long-new-password",
    )

    assert payload.email == "user@example.com"
    with pytest.raises(ValidationError):
        ResetPasswordRequest(
            email="user@example.com",
            code="123",
            new_password="short",
        )


def test_user_session_response_serializes_ipaddress_objects() -> None:
    now = datetime.now(UTC)
    for raw_ip, expected in [
        (IPv4Address("127.0.0.1"), "127.0.0.1"),
        (IPv6Address("::1"), "::1"),
        (None, None),
    ]:
        session = UserSessionResponse.model_validate(
            {
                "id": uuid4(),
                "device_name": "Postman",
                "ip_address": raw_ip,
                "expires_at": now,
                "revoked_at": None,
                "created_at": now,
                "is_current": True,
            }
        )
        assert session.ip_address == expected
