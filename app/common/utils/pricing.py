from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from app.models.booking_model import BookingStatus, RentalType
from app.models.fleet_model import Vehicle

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class AddonCatalogEntry:
    code: str
    name: str
    description: str
    unit_price: Decimal


@dataclass(frozen=True)
class AddonLine:
    code: str
    name: str
    quantity: int
    unit_price: Decimal
    total_price: Decimal


BOOKING_ADDON_CATALOG: dict[str, AddonCatalogEntry] = {
    "GPS_NAVIGATION": AddonCatalogEntry(
        code="GPS_NAVIGATION",
        name="GPS Navigation",
        description="Dedicated turn-by-turn GPS navigation unit",
        unit_price=Decimal("300.00"),
    ),
    "CHILD_SEAT": AddonCatalogEntry(
        code="CHILD_SEAT",
        name="Child Safety Seat",
        description="ISOFIX-compatible child safety seat",
        unit_price=Decimal("250.00"),
    ),
    "ROADSIDE_ASSISTANCE": AddonCatalogEntry(
        code="ROADSIDE_ASSISTANCE",
        name="24x7 Roadside Assistance",
        description="Priority towing and emergency roadside support",
        unit_price=Decimal("200.00"),
    ),
    "EXTRA_DRIVER": AddonCatalogEntry(
        code="EXTRA_DRIVER",
        name="Additional Driver Coverage",
        description="Coverage for one verified secondary driver",
        unit_price=Decimal("500.00"),
    ),
}


def resolve_booking_addons(selections: Sequence[tuple[str, int]]) -> tuple[AddonLine, ...]:
    lines: list[AddonLine] = []
    seen_codes: set[str] = set()
    for raw_code, quantity in selections:
        code = raw_code.strip().upper()
        if code in seen_codes:
            raise ValueError(f"Duplicate add-on code: {code}")
        entry = BOOKING_ADDON_CATALOG.get(code)
        if entry is None:
            raise ValueError(f"Unknown booking add-on: {raw_code}")
        if quantity < 1:
            raise ValueError(f"Add-on quantity must be at least 1 for {code}")
        seen_codes.add(code)
        lines.append(
            AddonLine(
                code=entry.code,
                name=entry.name,
                quantity=quantity,
                unit_price=entry.unit_price,
                total_price=money(entry.unit_price * quantity),
            )
        )
    return tuple(lines)


@dataclass(frozen=True)
class PricingBreakdown:
    billing_unit: str
    billable_units: int
    rental_amount: Decimal
    addons_amount: Decimal
    driver_fee_amount: Decimal
    discount_amount: Decimal
    tax_amount: Decimal
    security_deposit_amount: Decimal
    total_amount: Decimal
    snapshot: dict[str, str | int]
    addon_lines: tuple[AddonLine, ...] = ()


@dataclass(frozen=True)
class ExtensionBreakdown:
    extra_hours: int
    rental_amount: Decimal
    driver_fee_amount: Decimal
    tax_amount: Decimal
    total_amount: Decimal


@dataclass(frozen=True)
class LateReturnBreakdown:
    late_hours: int
    fee_amount: Decimal
    tax_amount: Decimal
    total_amount: Decimal


@dataclass(frozen=True)
class CancellationRefundBreakdown:
    total_paid: Decimal
    cancellation_fee_amount: Decimal
    refundable_amount: Decimal
    policy_applied: str
    hours_until_pickup: float


def _duration_rental_amount(vehicle: Vehicle, duration_hours: Decimal) -> tuple[str, int, Decimal]:
    billable_units = int(duration_hours)
    if billable_units <= 24:
        hourly_rate = (
            vehicle.price_per_hour
            if vehicle.price_per_hour > 0
            else money(vehicle.price_per_day / Decimal(24))
        )
        return "hour", billable_units, money(hourly_rate * billable_units)
    billable_days = int((duration_hours / Decimal(24)).to_integral_value(rounding=ROUND_CEILING))
    return "day", billable_days, money(vehicle.price_per_day * billable_days)


def calculate_booking_price(
    *,
    vehicle: Vehicle,
    rental_type: RentalType,
    start_datetime: datetime,
    end_datetime: datetime,
    tax_rate: Decimal,
    chauffeur_fee_per_hour: Decimal,
    addon_lines: Sequence[AddonLine] = (),
    discount_percent: Decimal = Decimal("0.00"),
    waive_security_deposit: bool = False,
    subscription_plan_code: str | None = None,
) -> PricingBreakdown:
    duration_seconds = Decimal(str((end_datetime - start_datetime).total_seconds()))
    duration_hours = (duration_seconds / Decimal(3600)).to_integral_value(rounding=ROUND_CEILING)
    billing_unit, billable_units, rental_amount = _duration_rental_amount(vehicle, duration_hours)

    driver_fee = (
        money(chauffeur_fee_per_hour * duration_hours)
        if rental_type == RentalType.CHAUFFEUR
        else Decimal("0.00")
    )
    addons = money(sum((line.total_price for line in addon_lines), Decimal("0.00")))
    gross_subtotal = rental_amount + driver_fee + addons
    clamped_discount = min(max(discount_percent, Decimal("0.00")), Decimal("100.00"))
    discount = (
        min(money(gross_subtotal * (clamped_discount / Decimal("100"))), gross_subtotal)
        if clamped_discount > 0
        else Decimal("0.00")
    )
    taxable_subtotal = gross_subtotal - discount
    tax = money(taxable_subtotal * tax_rate)
    deposit = Decimal("0.00") if waive_security_deposit else money(vehicle.security_deposit)
    total = money(taxable_subtotal + tax + deposit)
    snapshot: dict[str, str | int] = {
        "rental_type": rental_type.value,
        "start_datetime": start_datetime.isoformat(),
        "end_datetime": end_datetime.isoformat(),
        "duration_hours": int(duration_hours),
        "billing_unit": billing_unit,
        "billable_units": billable_units,
        "rental_unit_rate": str(
            vehicle.price_per_hour if duration_hours <= 24 else vehicle.price_per_day
        ),
        "rental_amount": str(rental_amount),
        "addons_amount": str(addons),
        "driver_fee_per_hour": str(chauffeur_fee_per_hour),
        "driver_fee_amount": str(driver_fee),
        "discount_percent": str(clamped_discount),
        "discount_amount": str(discount),
        "tax_rate": str(tax_rate),
        "tax_amount": str(tax),
        "security_deposit_amount": str(deposit),
        "total_amount": str(total),
        "currency": "INR",
    }
    if subscription_plan_code:
        snapshot["subscription_plan_code"] = subscription_plan_code
    return PricingBreakdown(
        billing_unit=billing_unit,
        billable_units=billable_units,
        rental_amount=rental_amount,
        addons_amount=addons,
        driver_fee_amount=driver_fee,
        discount_amount=discount,
        tax_amount=tax,
        security_deposit_amount=deposit,
        total_amount=total,
        snapshot=snapshot,
        addon_lines=tuple(addon_lines),
    )


def calculate_extension_price(
    *,
    vehicle: Vehicle,
    rental_type: RentalType,
    previous_end: datetime,
    new_end: datetime,
    tax_rate: Decimal,
    chauffeur_fee_per_hour: Decimal,
) -> ExtensionBreakdown:
    extra_seconds = Decimal(str((new_end - previous_end).total_seconds()))
    extra_hours = (extra_seconds / Decimal(3600)).to_integral_value(rounding=ROUND_CEILING)
    _, _, rental_amount = _duration_rental_amount(vehicle, extra_hours)
    driver_fee = (
        money(chauffeur_fee_per_hour * extra_hours)
        if rental_type == RentalType.CHAUFFEUR
        else Decimal("0.00")
    )
    tax = money((rental_amount + driver_fee) * tax_rate)
    total = money(rental_amount + driver_fee + tax)
    return ExtensionBreakdown(
        extra_hours=int(extra_hours),
        rental_amount=rental_amount,
        driver_fee_amount=driver_fee,
        tax_amount=tax,
        total_amount=total,
    )


def calculate_late_return_fee(
    *,
    vehicle: Vehicle,
    scheduled_end: datetime,
    actual_return: datetime,
    tax_rate: Decimal,
    late_fee_hourly_multiplier: Decimal,
    grace_minutes: int = 15,
) -> LateReturnBreakdown | None:
    if actual_return <= scheduled_end:
        return None
    late_seconds = Decimal(str((actual_return - scheduled_end).total_seconds()))
    if late_seconds <= Decimal(grace_minutes * 60):
        return None
    late_hours = int((late_seconds / Decimal(3600)).to_integral_value(rounding=ROUND_CEILING))
    hourly_base = (
        vehicle.price_per_hour
        if vehicle.price_per_hour > 0
        else money(vehicle.price_per_day / Decimal(24))
    )
    fee_amount = money(hourly_base * late_hours * late_fee_hourly_multiplier)
    if fee_amount <= 0:
        return None
    tax_amount = money(fee_amount * tax_rate)
    return LateReturnBreakdown(
        late_hours=late_hours,
        fee_amount=fee_amount,
        tax_amount=tax_amount,
        total_amount=money(fee_amount + tax_amount),
    )


def calculate_cancellation_refund(
    *,
    total_paid: Decimal,
    security_deposit_amount: Decimal,
    booking_status: BookingStatus,
    start_datetime: datetime,
    now: datetime,
    is_admin: bool,
    free_cancellation_hours: int,
    late_cancellation_fee_percent: Decimal,
) -> CancellationRefundBreakdown:
    settled = money(max(total_paid, Decimal("0.00")))
    hours_until_pickup = round((start_datetime - now).total_seconds() / 3600.0, 2)
    if settled <= Decimal("0.00"):
        return CancellationRefundBreakdown(
            total_paid=Decimal("0.00"),
            cancellation_fee_amount=Decimal("0.00"),
            refundable_amount=Decimal("0.00"),
            policy_applied="NO_PAYMENT",
            hours_until_pickup=hours_until_pickup,
        )
    if is_admin:
        return CancellationRefundBreakdown(
            total_paid=settled,
            cancellation_fee_amount=Decimal("0.00"),
            refundable_amount=settled,
            policy_applied="ADMIN_FULL_REFUND",
            hours_until_pickup=hours_until_pickup,
        )
    if booking_status == BookingStatus.PENDING:
        return CancellationRefundBreakdown(
            total_paid=settled,
            cancellation_fee_amount=Decimal("0.00"),
            refundable_amount=settled,
            policy_applied="PENDING_FULL_REFUND",
            hours_until_pickup=hours_until_pickup,
        )
    if hours_until_pickup >= free_cancellation_hours:
        return CancellationRefundBreakdown(
            total_paid=settled,
            cancellation_fee_amount=Decimal("0.00"),
            refundable_amount=settled,
            policy_applied="FREE_CANCELLATION_WINDOW",
            hours_until_pickup=hours_until_pickup,
        )
    # Penalty applies only to rental/fees paid, keeping the security deposit 100% refundable.
    non_deposit_paid = max(Decimal("0.00"), money(settled - money(security_deposit_amount)))
    fee = min(
        money(non_deposit_paid * (late_cancellation_fee_percent / Decimal("100"))),
        settled,
    )
    return CancellationRefundBreakdown(
        total_paid=settled,
        cancellation_fee_amount=fee,
        refundable_amount=money(settled - fee),
        policy_applied="LATE_CANCELLATION_FEE",
        hours_until_pickup=hours_until_pickup,
    )
