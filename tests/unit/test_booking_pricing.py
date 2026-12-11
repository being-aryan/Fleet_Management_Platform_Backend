from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.common.utils.pricing import (
    calculate_booking_price,
    calculate_extension_price,
    calculate_late_return_fee,
    resolve_booking_addons,
)
from app.models.booking_model import RentalType
from app.models.fleet_model import Vehicle, VehicleOperationalStatus
from app.schemas.booking_schema import BookingAddonSelection, BookingQuoteRequest


def make_vehicle() -> Vehicle:
    return Vehicle(
        id=uuid4(),
        branch_id=uuid4(),
        category_id=uuid4(),
        registration_number="TEST-001",
        brand="Test",
        model="Car",
        manufacturing_year=2025,
        fuel_type="Petrol",
        transmission="Automatic",
        seating_capacity=5,
        price_per_hour=Decimal("200.00"),
        price_per_day=Decimal("3000.00"),
        security_deposit=Decimal("5000.00"),
        operational_status=VehicleOperationalStatus.AVAILABLE,
        odometer_reading=0,
    )


def test_pricing_uses_hourly_rate_for_rentals_up_to_one_day() -> None:
    start = datetime.now(UTC) + timedelta(days=2)
    price = calculate_booking_price(
        vehicle=make_vehicle(),
        rental_type=RentalType.SELF_DRIVE,
        start_datetime=start,
        end_datetime=start + timedelta(hours=2, minutes=10),
        tax_rate=Decimal("0.18"),
        chauffeur_fee_per_hour=Decimal("0"),
    )
    assert price.billable_units == 3
    assert price.billing_unit == "hour"
    assert price.rental_amount == Decimal("600.00")
    assert price.tax_amount == Decimal("108.00")
    assert price.security_deposit_amount == Decimal("5000.00")
    assert price.total_amount == Decimal("5708.00")


def test_pricing_uses_rounded_up_daily_rate_after_24_hours() -> None:
    start = datetime.now(UTC) + timedelta(days=2)
    price = calculate_booking_price(
        vehicle=make_vehicle(),
        rental_type=RentalType.CHAUFFEUR,
        start_datetime=start,
        end_datetime=start + timedelta(hours=25),
        tax_rate=Decimal("0"),
        chauffeur_fee_per_hour=Decimal("100.00"),
    )
    assert price.billable_units == 2
    assert price.billing_unit == "day"
    assert price.rental_amount == Decimal("6000.00")
    assert price.driver_fee_amount == Decimal("2500.00")
    assert price.total_amount == Decimal("13500.00")


def test_quote_request_requires_timezone_aware_datetimes() -> None:
    with pytest.raises(ValueError, match="include a timezone"):
        BookingQuoteRequest(
            vehicle_id=uuid4(),
            pickup_branch_id=uuid4(),
            dropoff_branch_id=uuid4(),
            rental_type=RentalType.SELF_DRIVE,
            start_datetime=datetime(2027, 1, 1),
            end_datetime=datetime(2027, 1, 2),
        )


def test_booking_addons_extension_and_late_fee_calculations() -> None:
    vehicle = make_vehicle()
    addons = resolve_booking_addons([("gps_navigation", 1), ("child_seat", 2)])
    start = datetime.now(UTC) + timedelta(days=1)
    price = calculate_booking_price(
        vehicle=vehicle,
        rental_type=RentalType.SELF_DRIVE,
        start_datetime=start,
        end_datetime=start + timedelta(hours=2),
        tax_rate=Decimal("0.10"),
        chauffeur_fee_per_hour=Decimal("0"),
        addon_lines=addons,
    )
    assert price.addons_amount == Decimal("800.00")
    assert price.tax_amount == Decimal("120.00")
    assert price.total_amount == Decimal("6320.00")

    with pytest.raises(ValueError, match="Unknown booking add-on"):
        resolve_booking_addons([("PARACHUTE", 1)])

    with pytest.raises(ValueError, match="Duplicate add-on code"):
        BookingQuoteRequest(
            vehicle_id=uuid4(),
            pickup_branch_id=uuid4(),
            dropoff_branch_id=uuid4(),
            rental_type=RentalType.SELF_DRIVE,
            start_datetime=start,
            end_datetime=start + timedelta(hours=3),
            addons=[
                BookingAddonSelection(addon_code="GPS_NAVIGATION", quantity=1),
                BookingAddonSelection(addon_code="gps_navigation", quantity=2),
            ],
        )

    extension = calculate_extension_price(
        vehicle=vehicle,
        rental_type=RentalType.SELF_DRIVE,
        previous_end=start + timedelta(hours=2),
        new_end=start + timedelta(hours=5),
        tax_rate=Decimal("0.10"),
        chauffeur_fee_per_hour=Decimal("0"),
    )
    assert extension.extra_hours == 3
    assert extension.rental_amount == Decimal("600.00")
    assert extension.tax_amount == Decimal("60.00")
    assert extension.total_amount == Decimal("660.00")

    assert (
        calculate_late_return_fee(
            vehicle=vehicle,
            scheduled_end=start,
            actual_return=start + timedelta(minutes=10),
            tax_rate=Decimal("0.10"),
            late_fee_hourly_multiplier=Decimal("1.50"),
        )
        is None
    )
    late = calculate_late_return_fee(
        vehicle=vehicle,
        scheduled_end=start,
        actual_return=start + timedelta(minutes=75),
        tax_rate=Decimal("0.10"),
        late_fee_hourly_multiplier=Decimal("1.50"),
    )
    assert late is not None
    assert late.late_hours == 2
    assert late.fee_amount == Decimal("600.00")
    assert late.total_amount == Decimal("660.00")
