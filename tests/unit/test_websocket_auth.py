from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.authorization import AuthenticatedPrincipal
from app.core.exceptions import AuthenticationException
from app.websocket.auth import (
    authorized_channels,
    negotiated_websocket_subprotocol,
    validate_websocket_origin,
    websocket_bearer_token,
)


def test_websocket_accepts_authorization_header_token() -> None:
    websocket = SimpleNamespace(
        headers={"authorization": "Bearer test-token"},
        scope={"subprotocols": []},
    )
    assert websocket_bearer_token(websocket) == "test-token"


def test_websocket_accepts_bearer_subprotocol_for_browser_clients() -> None:
    websocket = SimpleNamespace(
        headers={},
        scope={"subprotocols": ["vrp", "bearer.test-token"]},
    )
    assert websocket_bearer_token(websocket) == "test-token"


def test_websocket_channels_follow_user_permissions() -> None:
    principal = AuthenticatedPrincipal(
        user_id=uuid4(),
        permissions=frozenset({"bookings:manage"}),
    )
    channels = authorized_channels(principal)
    assert channels == [f"user:{principal.user_id}", "admin:bookings"]


def test_customer_cannot_subscribe_to_admin_channels() -> None:
    principal = AuthenticatedPrincipal(user_id=uuid4(), permissions=frozenset())
    assert authorized_channels(principal) == [f"user:{principal.user_id}"]


def test_websocket_negotiates_bearer_subprotocol_and_validates_origin(monkeypatch) -> None:
    ws_bearer = SimpleNamespace(headers={}, scope={"subprotocols": ["bearer.abc"]})
    assert negotiated_websocket_subprotocol(ws_bearer) == "bearer.abc"

    monkeypatch.setattr(
        "app.websocket.auth.get_settings",
        lambda: SimpleNamespace(cors_origins=["https://app.example.com"]),
    )
    validate_websocket_origin(SimpleNamespace(headers={"origin": "https://app.example.com"}))
    with pytest.raises(AuthenticationException, match="origin is not allowed"):
        validate_websocket_origin(SimpleNamespace(headers={"origin": "https://evil.example.com"}))
