import json
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import (
    AuthenticationException,
    AuthorizationException,
    ConflictException,
)
from app.core.file_validation import InvalidFileException, sanitize_image, validate_pdf
from app.integrations.ai.llm_client import polish_assistant_reply
from app.managers.assistant_manager import _build_ticket_subject
from app.managers.auth_manager import AuthManager, _validated_inet_ip
from app.managers.fleet_asset_manager import FleetAssetManager
from app.managers.inspection_manager import InspectionManager
from app.managers.payment_manager import PaymentManager
from app.models.booking_model import BookingStatus
from app.models.fleet_model import RentalMode
from app.models.inspection_model import InspectionType
from app.repositories.dashboard_repository import DashboardRepository, end_of_day_exclusive
from app.schemas.inspection_schema import InspectionCreate
from app.websocket.auth import validate_websocket_origin
from tests.unit.test_payments_and_subscriptions import FakeGateway, _make_signed_event, make_session


class _Tx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


def _simple_session(
    *,
    scalar_results: list[object] | None = None,
    execute_results: list[object] | None = None,
) -> Mock:
    session = Mock()
    session.sync_session = SimpleNamespace(info={})
    session.begin.return_value = _Tx()
    session.scalar = AsyncMock(side_effect=scalar_results or [])
    default_scalars = Mock()
    default_scalars.all.return_value = []
    session.scalars = AsyncMock(return_value=default_scalars)
    session.execute = AsyncMock(side_effect=execute_results or [])
    session.add = Mock()
    session.add_all = Mock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    return session


def test_validated_inet_ip_rejects_malformed_values() -> None:
    assert _validated_inet_ip("192.0.2.10") == "192.0.2.10"
    assert _validated_inet_ip("2001:db8::1") == "2001:db8::1"
    assert _validated_inet_ip("unknown") is None
    assert _validated_inet_ip("not-an-ip; DROP TABLE users") is None


@pytest.mark.asyncio
async def test_non_super_admin_cannot_self_block_or_block_admin() -> None:
    admin_id = uuid4()
    other_admin_id = uuid4()
    target_user = SimpleNamespace(
        id=other_admin_id,
        is_blocked=False,
        token_version=1,
    )
    session = _simple_session(scalar_results=[target_user])
    manager = AuthManager(session, Mock())

    with pytest.raises(AuthorizationException, match="cannot block or unblock your own"):
        await manager.set_user_blocked(
            target_id=admin_id,
            is_blocked=True,
            actor_id=admin_id,
            actor_roles=frozenset({"ADMIN"}),
            actor_permissions=frozenset({"users:manage"}),
        )

    session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: ["ADMIN"]))
    with pytest.raises(AuthorizationException, match="Only super administrators"):
        await manager.set_user_blocked(
            target_id=other_admin_id,
            is_blocked=True,
            actor_id=admin_id,
            actor_roles=frozenset({"ADMIN"}),
            actor_permissions=frozenset({"users:manage"}),
        )


def test_jpeg_tail_and_pdf_hex_escape_sanitization() -> None:
    valid_jpeg_body = (
        b"\xff\xd8"
        b"\xff\xe1\x00\x06exif"
        b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
        b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
        b"\x11\x22"
        b"\xff\xd9"
        b"<script>evil()</script>"
    )
    cleaned, ext = sanitize_image(valid_jpeg_body, content_type="image/jpeg")
    assert ext == ".jpg"
    assert cleaned.endswith(b"\xff\xd9")
    assert b"<script>" not in cleaned
    assert b"exif" not in cleaned

    obfuscated_pdf = b"%PDF-1.4\n1 0 obj << /#4a#53 (alert(1)) >> endobj"
    with pytest.raises(InvalidFileException, match="embedded scripts"):
        validate_pdf(obfuscated_pdf, content_type="application/pdf")


def test_build_ticket_subject_handles_short_prefix_and_fallback() -> None:
    assert (
        _build_ticket_subject("Hi\nMy vehicle AC is not cooling")
        == "Hi My vehicle AC is not cooling"
    )
    assert _build_ticket_subject("Hi") == "Customer support request"
    assert _build_ticket_subject("?") == "Customer support request"


@pytest.mark.asyncio
async def test_llm_client_null_content_falls_back_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    class NullContentClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "NullContentClient":
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def post(self, *args: object, **kwargs: object) -> httpx.Response:
            return httpx.Response(
                200,
                content=json.dumps({"choices": [{"message": {"content": None}}]}).encode("utf-8"),
                request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"),
            )

    monkeypatch.setattr(
        "app.integrations.ai.llm_client.get_settings",
        lambda: SimpleNamespace(
            ai_provider="openai",
            ai_api_key="sk-test",
            ai_model="gpt-4o-mini",
            ai_timeout_seconds=5,
        ),
    )
    monkeypatch.setattr(httpx, "AsyncClient", NullContentClient)
    reply = await polish_assistant_reply(
        user_query="What are your hours?",
        grounded_facts=["Branches operate 08:00-20:00"],
        fallback_reply="Deterministic answer",
    )
    assert reply == "Deterministic answer"


@pytest.mark.asyncio
async def test_replace_rental_modes_flushes_and_invalidates_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vehicle = SimpleNamespace(id=uuid4(), deleted_at=None)
    existing_option = SimpleNamespace(id=uuid4(), rental_mode=RentalMode.SELF_DRIVE)
    session = _simple_session(scalar_results=[vehicle])
    call_order: list[str] = []
    session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [existing_option]))
    session.delete = AsyncMock(side_effect=lambda *_a, **_k: call_order.append("delete"))
    session.flush = AsyncMock(side_effect=lambda *_a, **_k: call_order.append("flush"))
    session.add_all = Mock(side_effect=lambda *_a, **_k: call_order.append("add_all"))
    invalidated = AsyncMock()
    monkeypatch.setattr("app.managers.fleet_asset_manager.invalidate_vehicle_search", invalidated)

    options = await FleetAssetManager(session).replace_rental_modes(
        vehicle_id=vehicle.id,
        modes=[RentalMode.SELF_DRIVE, RentalMode.CHAUFFEUR],
    )

    assert [o.rental_mode for o in options] == [RentalMode.SELF_DRIVE, RentalMode.CHAUFFEUR]
    assert call_order[:4] == ["delete", "flush", "add_all", "flush"]
    invalidated.assert_awaited_once()


@pytest.mark.asyncio
async def test_inspection_odometer_guard_and_released_driver_read() -> None:
    booking_id = uuid4()
    vehicle_id = uuid4()
    booking = SimpleNamespace(
        id=booking_id,
        vehicle_id=vehicle_id,
        booking_status=BookingStatus.ACTIVE,
    )
    vehicle = SimpleNamespace(id=vehicle_id, odometer_reading=12000)
    session = _simple_session(scalar_results=[booking, vehicle])

    with pytest.raises(ConflictException, match="lower than the vehicle's current odometer"):
        await InspectionManager(session).create(
            InspectionCreate(
                booking_id=booking_id,
                inspection_type=InspectionType.POST_RETURN,
                fuel_level=80,
                odometer_reading=11950,
            ),
            user_id=uuid4(),
            permissions=frozenset({"inspections:manage"}),
        )

    pre_pickup = SimpleNamespace(odometer_reading=12500)
    session_pre = _simple_session(scalar_results=[booking, vehicle, pre_pickup])
    with pytest.raises(ConflictException, match="lower than the pre-pickup odometer"):
        await InspectionManager(session_pre).create(
            InspectionCreate(
                booking_id=booking_id,
                inspection_type=InspectionType.POST_RETURN,
                fuel_level=80,
                odometer_reading=12400,
            ),
            user_id=uuid4(),
            permissions=frozenset({"inspections:manage"}),
        )

    inspection = SimpleNamespace(id=uuid4(), booking_id=booking_id, photos=[])
    driver_session = _simple_session(scalar_results=[inspection, uuid4(), uuid4()])
    result = await InspectionManager(driver_session).get(
        inspection.id,
        user_id=uuid4(),
        permissions=frozenset({"inspections:create_assigned"}),
    )
    assert result.id == inspection.id


@pytest.mark.asyncio
async def test_dashboard_date_max_and_utilization_capacity() -> None:
    assert end_of_day_exclusive(date.max) == datetime.combine(
        date.max, datetime.max.time(), tzinfo=UTC
    )
    summary_row = Mock()
    month_row = Mock()
    session = Mock()
    session.execute = AsyncMock(side_effect=[[summary_row], [month_row]])
    session.scalar = AsyncMock(return_value=Decimal("0"))
    summary_row._mapping = {
        "currency": "INR",
        "paid_booking_value_before_refunds": Decimal("100.00"),
        "average_paid_booking_value": Decimal("100.00"),
    }
    month_row._mapping = {
        "month": datetime(9999, 12, 1, tzinfo=UTC),
        "currency": "INR",
        "paid_booking_value_before_refunds": Decimal("100.00"),
    }
    await DashboardRepository(session).revenue(start_date=date(9999, 12, 1), end_date=date.max)
    sql = str(session.execute.await_args_list[0].args[0].compile(dialect=postgresql.dialect()))
    assert "PARTIALLY_REFUNDED" in sql or "IN (" in sql

    util_session = Mock()
    util_session.execute = AsyncMock(
        return_value=[
            (uuid4(), "BLR", uuid4(), "SUV", 2, Decimal("24.00"), Decimal("24.00")),
        ]
    )
    rows = await DashboardRepository(util_session).utilization(
        start_datetime=datetime(2026, 12, 1, 0, tzinfo=UTC),
        end_datetime=datetime(2026, 12, 2, 0, tzinfo=UTC),
    )
    assert rows[0]["utilization_percent"] == Decimal("50.00")


@pytest.mark.asyncio
async def test_webhook_dispatch_integrity_error_propagates_and_unpaid_sub_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = FakeGateway()
    payload, sig = _make_signed_event(
        event_id="evt_buggy_1",
        event_type="checkout.session.completed",
        data_object={"id": "cs_1", "mode": "payment", "payment_status": "paid"},
    )
    manager = PaymentManager(make_session(), gateway=gateway)
    monkeypatch.setattr(
        manager,
        "_dispatch_webhook_event",
        AsyncMock(side_effect=IntegrityError("stmt", "params", Exception("real bug"))),
    )
    with pytest.raises(IntegrityError):
        await manager.handle_webhook(payload=payload, signature_header=sig)

    unpaid_session = make_session()
    unpaid_manager = PaymentManager(unpaid_session, gateway=gateway)
    res = await unpaid_manager._on_checkout_completed(
        {
            "id": "cs_sub_unpaid",
            "mode": "subscription",
            "payment_status": "unpaid",
            "subscription": "sub_123",
        }
    )
    assert res is None
    unpaid_session.scalar.assert_not_called()


def test_websocket_origin_rejects_empty_allowlist_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.websocket.auth.get_settings",
        lambda: SimpleNamespace(cors_origins=[], environment="production"),
    )
    with pytest.raises(AuthenticationException, match="origin is not allowed"):
        validate_websocket_origin(SimpleNamespace(headers={"origin": "https://evil.example.com"}))
