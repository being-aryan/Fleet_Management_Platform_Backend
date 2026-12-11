from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.main import app
from app.managers.booking_manager import BookingManager
from app.managers.fleet_asset_manager import DriverManager
from app.managers.notification_manager import NotificationManager
from app.managers.payment_method_manager import PaymentMethodManager
from app.models.booking_model import BookingStatus
from app.repositories.audit_repository import AuditRepository
from app.repositories.branch_repository import BranchRepository
from app.repositories.maintenance_repository import MaintenanceRepository
from app.repositories.review_repository import ReviewRepository
from app.repositories.vehicle_repository import VehicleRepository
from app.schemas.fleet_asset_schema import DriverVerificationStatus


class ResultRows:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def all(self) -> list[object]:
        return self.rows


def make_query_capture_session() -> Mock:
    session = Mock()
    session.scalar = AsyncMock(return_value=0)
    session.scalars = AsyncMock(side_effect=lambda *args, **kwargs: ResultRows([]))
    session.execute = AsyncMock(side_effect=lambda *args, **kwargs: ResultRows([]))
    return session


def compiled_sql(statement: object) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))  # type: ignore[attr-defined]


def test_all_list_endpoints_expose_search_query_parameter() -> None:
    paths = app.openapi()["paths"]
    list_routes = [
        "/api/v1/vehicles",
        "/api/v1/vehicles/categories",
        "/api/v1/branches",
        "/api/v1/drivers",
        "/api/v1/bookings",
        "/api/v1/bookings/my",
        "/api/v1/maintenance",
        "/api/v1/payment-methods",
        "/api/v1/notifications",
        "/api/v1/audit-logs",
        "/api/v1/vehicles/{vehicle_id}/reviews",
        "/api/v1/users",
    ]
    for route in list_routes:
        params = {item["name"] for item in paths[route]["get"].get("parameters", [])}
        assert "search" in params, f"Missing search query parameter on {route}"


async def test_driver_and_booking_search_join_related_entities() -> None:
    driver_session = make_query_capture_session()
    drivers, total = await DriverManager(driver_session).list_drivers(
        page=1,
        page_size=20,
        search="bengaluru",
        verification_status=DriverVerificationStatus.VERIFIED,
    )
    assert drivers == []
    assert total == 0
    driver_sql = compiled_sql(driver_session.scalars.call_args.args[0])
    assert "JOIN users" in driver_sql
    assert "JOIN branches" in driver_sql
    assert "users.email ILIKE" in driver_sql
    assert "branches.city ILIKE" in driver_sql

    booking_session = make_query_capture_session()
    bookings, b_total = await BookingManager(booking_session).list_bookings(
        customer_id=None,
        offset=0,
        limit=20,
        search="VR-123",
        booking_status=BookingStatus.PENDING,
    )
    assert bookings == []
    assert b_total == 0
    booking_sql = compiled_sql(booking_session.scalars.call_args.args[0])
    assert "bookings.booking_reference ILIKE" in booking_sql
    assert "vehicles.registration_number ILIKE" in booking_sql
    assert "users.email ILIKE" in booking_sql


async def test_remaining_list_repositories_and_managers_apply_search_filters() -> None:
    vehicle_session = make_query_capture_session()
    await VehicleRepository(vehicle_session).list_categories(search="suv")
    assert "vehicle_categories.name ILIKE" in compiled_sql(
        vehicle_session.scalars.call_args.args[0]
    )

    branch_session = make_query_capture_session()
    await BranchRepository(branch_session).list_active(search="airport")
    assert "branches.address ILIKE" in compiled_sql(branch_session.scalars.call_args.args[0])

    maint_session = make_query_capture_session()
    await MaintenanceRepository(maint_session).list_records(
        page=1, page_size=10, vehicle_id=None, status=None, search="KA01"
    )
    maint_sql = compiled_sql(maint_session.scalars.call_args.args[0])
    assert "maintenance_records.service_provider ILIKE" in maint_sql
    assert "vehicles.registration_number ILIKE" in maint_sql

    pm_session = make_query_capture_session()
    await PaymentMethodManager(pm_session).list_active(search="upi")
    assert "payment_methods.code ILIKE" in compiled_sql(pm_session.scalars.call_args.args[0])

    notif_session = make_query_capture_session()
    await NotificationManager(notif_session).list_for_user(
        user_id=uuid4(), offset=0, limit=10, search="pickup", unread_only=True
    )
    notif_sql = compiled_sql(notif_session.scalars.call_args.args[0])
    assert "notifications.title ILIKE" in notif_sql
    assert "notifications.is_read IS false" in notif_sql

    audit_session = make_query_capture_session()
    await AuditRepository(audit_session).list_logs(
        offset=0,
        limit=20,
        actor_user_id=None,
        resource_type=None,
        resource_id=None,
        action=None,
        created_after=None,
        created_before=None,
        search="bookings.",
    )
    assert "audit_logs.action ILIKE" in compiled_sql(audit_session.scalars.call_args.args[0])

    review_session = make_query_capture_session()
    await ReviewRepository(review_session).list_visible_for_vehicle(
        vehicle_id=uuid4(), offset=0, limit=10, search="clean", rating=5
    )
    review_sql = compiled_sql(review_session.scalars.call_args.args[0])
    assert "reviews.comment ILIKE" in review_sql
    assert "reviews.rating =" in review_sql
