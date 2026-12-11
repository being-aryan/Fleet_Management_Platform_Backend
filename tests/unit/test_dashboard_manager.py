from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.exceptions import InvalidRequestException
from app.managers.dashboard_manager import DashboardManager
from app.routers.dashboard_router import router as dashboard_router


def test_datetime_window_is_normalized_to_utc() -> None:
    start = datetime(2026, 12, 1, 8, tzinfo=UTC)
    end = start + timedelta(hours=2)

    resolved_start, resolved_end = DashboardManager._resolve_datetime_window(start, end)

    assert resolved_start == start
    assert resolved_end == end


def test_datetime_window_rejects_naive_values() -> None:
    with pytest.raises(InvalidRequestException):
        DashboardManager._resolve_datetime_window(
            datetime(2026, 12, 1, 8), datetime(2026, 12, 1, 9)
        )


def test_date_window_rejects_partial_and_reversed_ranges() -> None:
    with pytest.raises(InvalidRequestException):
        DashboardManager._resolve_date_window(date(2026, 12, 1), None, default_days=30)
    with pytest.raises(InvalidRequestException):
        DashboardManager._resolve_date_window(date(2026, 12, 2), date(2026, 12, 1), default_days=30)


@pytest.mark.asyncio
async def test_revenue_response_labels_booking_value_before_refunds() -> None:
    manager = DashboardManager(Mock())
    manager.repository.revenue = AsyncMock(
        return_value=(
            [
                {
                    "currency": "INR",
                    "paid_booking_value_before_refunds": Decimal("200.00"),
                    "average_paid_booking_value": Decimal("200.00"),
                }
            ],
            [
                {
                    "month": datetime(2026, 12, 1, tzinfo=UTC),
                    "currency": "INR",
                    "paid_booking_value_before_refunds": Decimal("200.00"),
                }
            ],
            Decimal("50.00"),
        )
    )

    result = await manager.revenue(start_date=date(2026, 12, 1), end_date=date(2026, 12, 31))

    assert result.calculation_basis == "paid_booking_value_before_refunds"
    assert result.currency_summaries[0].paid_booking_value_before_refunds == Decimal("200.00")
    assert result.monthly_values[0].month == date(2026, 12, 1)
    assert result.maintenance_expenses_inr == Decimal("50.00")


@pytest.mark.asyncio
async def test_summary_combines_all_dashboard_sections_with_default_windows() -> None:
    manager = DashboardManager(Mock())
    now = datetime.now(UTC)
    manager.repository.overview = AsyncMock(
        return_value={
            "total_vehicles": 5,
            "available_vehicles": 4,
            "currently_rented_vehicles": 1,
            "total_active_customers": 3,
            "total_bookings": 2,
            "cancelled_bookings": 0,
            "pending_payments": 1,
            "customer_booking_conversion_percent": Decimal("66.67"),
            "availability_window_start": now,
            "availability_window_end": now + timedelta(microseconds=1),
        }
    )
    manager.repository.booking_status_breakdown = AsyncMock(
        return_value=[{"status": "ACTIVE", "count": 1}]
    )
    manager.repository.booking_trend = AsyncMock(return_value=[{"date": now.date(), "bookings": 2}])
    manager.repository.vehicles = AsyncMock(
        return_value={
            "total_vehicles": 5,
            "status_breakdown": [{"status": "AVAILABLE", "count": 4}],
            "category_breakdown": [],
        }
    )
    manager.repository.most_rented = AsyncMock(return_value=([], 0))
    manager.repository.city_distribution = AsyncMock(
        return_value=[{"city": "Bengaluru", "vehicle_count": 5, "booking_count": 2}]
    )
    manager.repository.utilization = AsyncMock(return_value=[])
    manager.repository.revenue = AsyncMock(return_value=([], [], Decimal("100.00")))

    result = await manager.summary()

    assert result.overview.total_vehicles == 5
    assert result.vehicles.total_vehicles == 5
    assert result.city_distribution[0].city == "Bengaluru"
    assert result.revenue.maintenance_expenses_inr == Decimal("100.00")
    assert (result.revenue.end_date - result.revenue.start_date).days == 29
    assert result.utilization.start_datetime.date() == result.revenue.start_date
    manager.repository.most_rented.assert_awaited_once_with(
        page=1, page_size=10, start_date=None, end_date=None
    )


@pytest.mark.asyncio
async def test_summary_forwards_explicit_window_and_date_filters() -> None:
    manager = DashboardManager(Mock())
    window_start = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    window_end = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
    start_date = date(2026, 12, 1)
    end_date = date(2026, 12, 10)
    manager.repository.overview = AsyncMock(
        return_value={
            "total_vehicles": 1,
            "available_vehicles": 1,
            "currently_rented_vehicles": 0,
            "total_active_customers": 1,
            "total_bookings": 0,
            "cancelled_bookings": 0,
            "pending_payments": 0,
            "customer_booking_conversion_percent": Decimal("0.00"),
            "availability_window_start": window_start,
            "availability_window_end": window_end,
        }
    )
    manager.repository.booking_status_breakdown = AsyncMock(return_value=[])
    manager.repository.booking_trend = AsyncMock(return_value=[])
    manager.repository.vehicles = AsyncMock(
        return_value={"total_vehicles": 1, "status_breakdown": [], "category_breakdown": []}
    )
    manager.repository.most_rented = AsyncMock(return_value=([], 0))
    manager.repository.city_distribution = AsyncMock(return_value=[])
    manager.repository.utilization = AsyncMock(return_value=[])
    manager.repository.revenue = AsyncMock(return_value=([], [], Decimal("0")))

    result = await manager.summary(
        start_date=start_date,
        end_date=end_date,
        window_start=window_start,
        window_end=window_end,
        most_rented_page=2,
        most_rented_page_size=5,
    )

    assert result.utilization.start_datetime == window_start
    assert result.utilization.end_datetime == window_end
    manager.repository.most_rented.assert_awaited_once_with(
        page=2, page_size=5, start_date=start_date, end_date=end_date
    )
    manager.repository.city_distribution.assert_awaited_once_with(
        start_date=start_date, end_date=end_date
    )


def test_dashboard_router_exposes_single_endpoint() -> None:
    paths = [getattr(route, "path", None) for route in dashboard_router.routes]
    assert paths == ["/dashboard"]
