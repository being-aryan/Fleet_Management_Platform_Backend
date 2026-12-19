from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.utils.pricing import (
    PricingBreakdown,
    calculate_booking_price,
    calculate_extension_price,
    calculate_late_return_fee,
    resolve_booking_addons,
)
from app.config import get_settings
from app.core.exceptions import (
    ConflictException,
    InvalidRequestException,
    ResourceNotFoundException,
)
from app.models.booking_model import (
    Booking,
    BookingAddon,
    BookingPricingItem,
    BookingStatus,
    BookingStatusHistory,
    DriverAssignment,
    DriverAssignmentStatus,
    DriverTimeBlock,
    PaymentStatus,
    PricingItemType,
    RentalType,
    VehicleBlockType,
    VehicleTimeBlock,
)
from app.models.fleet_model import (
    Branch,
    Driver,
    RentalMode,
    Vehicle,
    VehicleOperationalStatus,
    VehicleRentalOption,
)
from app.models.identity_model import LicenseVerificationStatus, User
from app.models.inspection_model import InspectionType, VehicleInspection
from app.models.notification_model import OutboxEvent
from app.models.payment_method_model import PaymentMethod
from app.models.payment_model import SubscriptionPlan
from app.repositories.payment_repository import PaymentRepository
from app.schemas.booking_schema import BookingCreateRequest, BookingQuoteRequest


class BookingManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.settings = get_settings()

    async def quote(
        self, data: BookingQuoteRequest, *, customer_id: UUID | None = None
    ) -> PricingBreakdown:
        vehicle, _, _, _ = await self._validate_request(data)
        plan: SubscriptionPlan | None = None
        if customer_id is not None:
            active_sub = await PaymentRepository(self.session).get_active_subscription_with_plan(
                customer_id
            )
            if active_sub is not None:
                plan = active_sub[1]
        return self._price(data, vehicle, subscription_plan=plan)

    async def create(
        self, *, customer_id: UUID, data: BookingCreateRequest, idempotency_key: str
    ) -> tuple[Booking, bool]:
        idempotency_key = idempotency_key.strip()
        if len(idempotency_key) < 8:
            raise ConflictException("Idempotency-Key must contain at least 8 non-space characters")
        request_hash = sha256(data.model_dump_json().encode("utf-8")).hexdigest()
        try:
            async with self.session.begin():
                existing = await self.session.scalar(
                    select(Booking).where(
                        Booking.customer_id == customer_id,
                        Booking.idempotency_key == idempotency_key,
                    )
                )
                if existing is not None:
                    if existing.request_hash != request_hash:
                        raise ConflictException(
                            "This Idempotency-Key was already used with a different booking request"
                        )
                    return existing, False

                payment_method = await self.session.scalar(
                    select(PaymentMethod).where(
                        PaymentMethod.id == data.payment_method_id,
                        PaymentMethod.is_active.is_(True),
                    )
                )
                if payment_method is None:
                    raise ResourceNotFoundException("Active payment method was not found")

                vehicle, pickup_branch, dropoff_branch, slot_end = await self._validate_request(
                    data, lock_vehicle=True
                )
                active_sub = await PaymentRepository(
                    self.session
                ).get_active_subscription_with_plan(customer_id)
                price = self._price(
                    data,
                    vehicle,
                    subscription_plan=active_sub[1] if active_sub is not None else None,
                )
                now = datetime.now(UTC)
                booking = Booking(
                    booking_reference=f"VR-{uuid4().hex[:20].upper()}",
                    customer_id=customer_id,
                    vehicle_id=vehicle.id,
                    pickup_branch_id=pickup_branch.id,
                    dropoff_branch_id=dropoff_branch.id,
                    payment_method_id=payment_method.id,
                    rental_type=data.rental_type,
                    start_datetime=data.start_datetime,
                    end_datetime=data.end_datetime,
                    rental_amount=price.rental_amount,
                    addons_amount=price.addons_amount,
                    driver_fee_amount=price.driver_fee_amount,
                    discount_amount=price.discount_amount,
                    tax_amount=price.tax_amount,
                    security_deposit_amount=price.security_deposit_amount,
                    total_amount=price.total_amount,
                    pricing_snapshot=price.snapshot,
                    booking_status=BookingStatus.PENDING,
                    payment_status=PaymentStatus.UNPAID,
                    expires_at=now
                    + timedelta(minutes=self.settings.booking_pending_expiration_minutes),
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                self.session.add(booking)
                await self.session.flush()
                self.session.add(
                    BookingStatusHistory(
                        booking_id=booking.id,
                        old_status=None,
                        new_status=BookingStatus.PENDING,
                        changed_by=customer_id,
                        reason="Booking reservation created",
                    )
                )
                self.session.add(
                    VehicleTimeBlock(
                        vehicle_id=vehicle.id,
                        booking_id=booking.id,
                        block_type=VehicleBlockType.BOOKING_PENDING,
                        start_datetime=data.start_datetime,
                        end_datetime=slot_end,
                    )
                )
                for addon in price.addon_lines:
                    self.session.add(
                        BookingAddon(
                            booking_id=booking.id,
                            addon_name=addon.name,
                            quantity=addon.quantity,
                            unit_price=addon.unit_price,
                            total_price=addon.total_price,
                        )
                    )
                self._add_pricing_items(booking.id, price)
                self.session.add(
                    OutboxEvent(
                        aggregate_type="booking",
                        aggregate_id=booking.id,
                        event_type="booking.created",
                        payload={
                            "user_ids": [str(customer_id)],
                            "notification_type": "BOOKING_CREATED",
                            "title": "Booking reservation created",
                            "message": (
                                f"Reservation {booking.booking_reference} is pending payment."
                            ),
                            "reference_id": str(booking.id),
                            "admin_channels": ["admin:bookings"],
                        },
                    )
                )
                await self.session.flush()
                return booking, True
        except IntegrityError as error:
            raise ConflictException(
                "The vehicle or driver became unavailable for this time window"
            ) from error

    async def list_bookings(
        self,
        *,
        customer_id: UUID | None,
        assigned_driver_user_id: UUID | None = None,
        offset: int,
        limit: int,
        search: str | None = None,
        booking_status: BookingStatus | None = None,
    ) -> tuple[list[Booking], int]:
        conditions: list[ColumnElement[bool]] = []
        if customer_id is not None:
            conditions.append(Booking.customer_id == customer_id)
        if booking_status is not None:
            conditions.append(Booking.booking_status == booking_status)
        statement = select(Booking)
        count_statement = select(func.count(Booking.id)).select_from(Booking)
        if assigned_driver_user_id is not None:
            statement = statement.join(
                DriverAssignment, DriverAssignment.booking_id == Booking.id
            ).join(Driver, Driver.id == DriverAssignment.driver_id)
            count_statement = count_statement.join(
                DriverAssignment, DriverAssignment.booking_id == Booking.id
            ).join(Driver, Driver.id == DriverAssignment.driver_id)
            conditions.extend(
                [
                    Driver.user_id == assigned_driver_user_id,
                    Driver.is_active.is_(True),
                    DriverAssignment.assignment_status.in_(
                        (DriverAssignmentStatus.ASSIGNED, DriverAssignmentStatus.RELEASED)
                    ),
                ]
            )
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            statement = statement.join(Vehicle, Vehicle.id == Booking.vehicle_id).join(
                User, User.id == Booking.customer_id
            )
            count_statement = count_statement.join(Vehicle, Vehicle.id == Booking.vehicle_id).join(
                User, User.id == Booking.customer_id
            )
            conditions.append(
                or_(
                    Booking.booking_reference.ilike(pattern),
                    Vehicle.brand.ilike(pattern),
                    Vehicle.model.ilike(pattern),
                    Vehicle.registration_number.ilike(pattern),
                    User.first_name.ilike(pattern),
                    User.last_name.ilike(pattern),
                    User.email.ilike(pattern),
                )
            )
        rows = await self.session.scalars(
            statement.where(*conditions)
            .order_by(Booking.created_at.desc(), Booking.id)
            .offset(offset)
            .limit(limit)
        )
        total = await self.session.scalar(count_statement.where(*conditions))
        return list(rows.all()), int(total or 0)

    async def get_booking(
        self,
        booking_id: UUID,
        *,
        customer_id: UUID | None,
        assigned_driver_user_id: UUID | None = None,
    ) -> Booking:
        query = select(Booking).where(Booking.id == booking_id)
        if assigned_driver_user_id is not None:
            query = (
                query.join(DriverAssignment, DriverAssignment.booking_id == Booking.id)
                .join(Driver, Driver.id == DriverAssignment.driver_id)
                .where(
                    Driver.user_id == assigned_driver_user_id,
                    Driver.is_active.is_(True),
                    DriverAssignment.assignment_status.in_(
                        (DriverAssignmentStatus.ASSIGNED, DriverAssignmentStatus.RELEASED)
                    ),
                )
            )
        elif customer_id is not None:
            query = query.where(Booking.customer_id == customer_id)
        booking = await self.session.scalar(query)
        if booking is None:
            raise ResourceNotFoundException("Booking was not found")
        return booking

    async def get_history(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        assigned_driver_user_id: UUID | None = None,
    ) -> list[BookingStatusHistory]:
        await self.get_booking(
            booking_id,
            customer_id=customer_id,
            assigned_driver_user_id=assigned_driver_user_id,
        )
        rows = await self.session.scalars(
            select(BookingStatusHistory)
            .where(BookingStatusHistory.booking_id == booking_id)
            .order_by(BookingStatusHistory.created_at, BookingStatusHistory.id)
        )
        return list(rows.all())

    async def cancel(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        actor_id: UUID,
        reason: str | None,
        allow_confirmed_cancellation: bool = False,
    ) -> Booking:
        async with self.session.begin():
            conditions = [Booking.id == booking_id]
            if customer_id is not None:
                conditions.append(Booking.customer_id == customer_id)
            booking = await self.session.scalar(
                select(Booking).where(*conditions).with_for_update()
            )
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            allowed_statuses = {BookingStatus.PENDING}
            if allow_confirmed_cancellation:
                allowed_statuses.update({BookingStatus.CONFIRMED, BookingStatus.READY_FOR_PICKUP})
            if booking.booking_status not in allowed_statuses:
                raise ConflictException(
                    "Confirmed or active bookings cannot be cancelled without refund processing"
                )
            previous_status = booking.booking_status
            booking.booking_status = BookingStatus.CANCELLED
            booking.cancelled_at = datetime.now(UTC)
            booking.cancellation_reason = reason
            blocks = await self.session.scalars(
                select(VehicleTimeBlock).where(
                    VehicleTimeBlock.booking_id == booking.id,
                    VehicleTimeBlock.is_active.is_(True),
                )
            )
            for block in blocks.all():
                block.is_active = False
            driver_blocks = await self.session.scalars(
                select(DriverTimeBlock).where(
                    DriverTimeBlock.booking_id == booking.id,
                    DriverTimeBlock.is_active.is_(True),
                )
            )
            for driver_block in driver_blocks.all():
                driver_block.is_active = False
            assignments = await self.session.scalars(
                select(DriverAssignment).where(
                    DriverAssignment.booking_id == booking.id,
                    DriverAssignment.assignment_status == DriverAssignmentStatus.ASSIGNED,
                )
            )
            for assignment in assignments.all():
                assignment.assignment_status = DriverAssignmentStatus.CANCELLED
                assignment.released_at = datetime.now(UTC)
            self.session.add(
                BookingStatusHistory(
                    booking_id=booking.id,
                    old_status=previous_status,
                    new_status=BookingStatus.CANCELLED,
                    changed_by=actor_id,
                    reason=reason,
                )
            )
            self.session.add(
                OutboxEvent(
                    aggregate_type="booking",
                    aggregate_id=booking.id,
                    event_type="booking.cancelled",
                    payload={
                        "user_ids": [str(booking.customer_id)],
                        "notification_type": "BOOKING_CANCELLED",
                        "title": "Booking cancelled",
                        "message": f"Reservation {booking.booking_reference} was cancelled.",
                        "reference_id": str(booking.id),
                        "admin_channels": ["admin:bookings"],
                    },
                )
            )
            await self.session.flush()
            await self.session.refresh(booking)
            return booking

    async def assign_driver(self, *, booking_id: UUID, driver_id: UUID) -> DriverAssignment:
        try:
            async with self.session.begin():
                booking = await self.session.scalar(
                    select(Booking).where(Booking.id == booking_id).with_for_update()
                )
                if booking is None:
                    raise ResourceNotFoundException("Booking was not found")
                if booking.rental_type != RentalType.CHAUFFEUR:
                    raise ConflictException("A driver can only be assigned to chauffeur bookings")
                if booking.booking_status not in {
                    BookingStatus.PENDING,
                    BookingStatus.CONFIRMED,
                    BookingStatus.READY_FOR_PICKUP,
                }:
                    raise ConflictException("This booking cannot receive a driver assignment")
                previous_assignments = await self.session.scalars(
                    select(DriverAssignment)
                    .where(
                        DriverAssignment.booking_id == booking.id,
                        DriverAssignment.assignment_status == DriverAssignmentStatus.ASSIGNED,
                    )
                    .with_for_update()
                )
                for previous in previous_assignments.all():
                    previous.assignment_status = DriverAssignmentStatus.RELEASED
                    previous.released_at = datetime.now(UTC)
                    previous_blocks = await self.session.scalars(
                        select(DriverTimeBlock).where(
                            DriverTimeBlock.booking_id == booking.id,
                            DriverTimeBlock.driver_id == previous.driver_id,
                            DriverTimeBlock.is_active.is_(True),
                        )
                    )
                    for previous_block in previous_blocks.all():
                        previous_block.is_active = False
                await self.session.flush()
                driver = await self.session.scalar(
                    select(Driver)
                    .join(User, User.id == Driver.user_id)
                    .where(
                        Driver.id == driver_id,
                        Driver.is_active.is_(True),
                        User.deleted_at.is_(None),
                        User.is_active.is_(True),
                        User.is_blocked.is_(False),
                    )
                    .with_for_update()
                )
                if (
                    driver is None
                    or driver.verification_status != "VERIFIED"
                    or driver.license_expiry_date < booking.end_datetime.astimezone(UTC).date()
                ):
                    raise ResourceNotFoundException("Verified active driver was not found")
                assignment = DriverAssignment(
                    booking_id=booking.id,
                    driver_id=driver.id,
                    assignment_status=DriverAssignmentStatus.ASSIGNED,
                )
                self.session.add(assignment)
                await self.session.flush()
                self.session.add(
                    DriverTimeBlock(
                        driver_id=driver.id,
                        booking_id=booking.id,
                        block_type="CHAUFFEUR_BOOKING",
                        start_datetime=booking.start_datetime,
                        end_datetime=booking.end_datetime,
                    )
                )
                self.session.add(
                    OutboxEvent(
                        aggregate_type="booking",
                        aggregate_id=booking.id,
                        event_type="booking.driver_assigned",
                        payload={
                            "user_ids": [str(booking.customer_id), str(driver.user_id)],
                            "notification_type": "DRIVER_ASSIGNED",
                            "title": "Chauffeur assigned",
                            "message": (
                                "A chauffeur was assigned to reservation "
                                f"{booking.booking_reference}."
                            ),
                            "reference_id": str(booking.id),
                            "admin_channels": ["admin:bookings"],
                        },
                    )
                )
                await self.session.flush()
                return assignment
        except IntegrityError as error:
            raise ConflictException(
                "The driver is already assigned during this time window"
            ) from error

    async def pickup(self, *, booking_id: UUID, actor_id: UUID) -> Booking:
        async with self.session.begin():
            booking = await self.session.scalar(
                select(Booking).where(Booking.id == booking_id).with_for_update()
            )
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            if booking.booking_status not in {
                BookingStatus.CONFIRMED,
                BookingStatus.READY_FOR_PICKUP,
            }:
                raise ConflictException("Only confirmed bookings can be picked up")
            if getattr(booking, "payment_status", None) in {
                PaymentStatus.UNPAID,
                PaymentStatus.FAILED,
            }:
                raise ConflictException("Booking payment must be completed before pickup")
            if booking.rental_type == RentalType.SELF_DRIVE:
                customer = await self.session.scalar(
                    select(User).where(User.id == booking.customer_id).with_for_update()
                )
                if (
                    customer is None
                    or customer.license_verification_status != LicenseVerificationStatus.VERIFIED
                    or customer.driving_license_expiry is None
                    or customer.driving_license_expiry < datetime.now(UTC).date()
                ):
                    raise ConflictException("A current verified driving license is required")
            else:
                assignment_id = await self.session.scalar(
                    select(DriverAssignment.id)
                    .join(Driver, Driver.id == DriverAssignment.driver_id)
                    .join(User, User.id == Driver.user_id)
                    .where(
                        DriverAssignment.booking_id == booking.id,
                        DriverAssignment.assignment_status == DriverAssignmentStatus.ASSIGNED,
                        Driver.is_active.is_(True),
                        Driver.verification_status == "VERIFIED",
                        Driver.license_expiry_date >= datetime.now(UTC).date(),
                        User.deleted_at.is_(None),
                        User.is_active.is_(True),
                        User.is_blocked.is_(False),
                    )
                )
                if assignment_id is None:
                    raise ConflictException("A verified chauffeur must be assigned before pickup")
            pre_pickup_inspection = await self.session.scalar(
                select(VehicleInspection.id).where(
                    VehicleInspection.booking_id == booking.id,
                    VehicleInspection.inspection_type == InspectionType.PRE_PICKUP,
                )
            )
            if pre_pickup_inspection is None:
                raise ConflictException("A pre-pickup inspection is required")
            block = await self.session.scalar(
                select(VehicleTimeBlock)
                .where(
                    VehicleTimeBlock.booking_id == booking.id,
                    VehicleTimeBlock.is_active.is_(True),
                )
                .with_for_update()
            )
            if block is None:
                raise ConflictException("The booking vehicle time block is missing")
            previous_status = booking.booking_status
            now = datetime.now(UTC)
            booking.booking_status = BookingStatus.ACTIVE
            booking.actual_pickup_at = now
            booking.expires_at = None
            block.block_type = VehicleBlockType.BOOKING_ACTIVE
            self.session.add(
                BookingStatusHistory(
                    booking_id=booking.id,
                    old_status=previous_status,
                    new_status=BookingStatus.ACTIVE,
                    changed_by=actor_id,
                    reason="Vehicle handed over to customer or assigned chauffeur",
                )
            )
            self.session.add(
                OutboxEvent(
                    aggregate_type="booking",
                    aggregate_id=booking.id,
                    event_type="booking.picked_up",
                    payload={
                        "user_ids": [str(booking.customer_id)],
                        "notification_type": "BOOKING_PICKED_UP",
                        "title": "Vehicle pickup recorded",
                        "message": f"Reservation {booking.booking_reference} is now active.",
                        "reference_id": str(booking.id),
                        "admin_channels": ["admin:bookings"],
                    },
                )
            )
            await self.session.flush()
            await self.session.refresh(booking)
            return booking

    async def return_vehicle(self, *, booking_id: UUID, actor_id: UUID) -> Booking:
        async with self.session.begin():
            booking = await self.session.scalar(
                select(Booking).where(Booking.id == booking_id).with_for_update()
            )
            if booking is None:
                raise ResourceNotFoundException("Booking was not found")
            if booking.booking_status != BookingStatus.ACTIVE:
                raise ConflictException("Only active bookings can be returned")
            post_return_inspection = await self.session.scalar(
                select(VehicleInspection).where(
                    VehicleInspection.booking_id == booking.id,
                    VehicleInspection.inspection_type == InspectionType.POST_RETURN,
                )
            )
            if post_return_inspection is None:
                raise ConflictException("A post-return inspection is required")
            vehicle = await self.session.scalar(
                select(Vehicle).where(Vehicle.id == booking.vehicle_id).with_for_update()
            )
            if vehicle is None:
                raise ResourceNotFoundException("Booking vehicle was not found")
            if post_return_inspection.odometer_reading < vehicle.odometer_reading:
                raise ConflictException("Inspection odometer cannot be below the fleet reading")
            block = await self.session.scalar(
                select(VehicleTimeBlock)
                .where(
                    VehicleTimeBlock.booking_id == booking.id,
                    VehicleTimeBlock.is_active.is_(True),
                )
                .with_for_update()
            )
            if block is None:
                raise ConflictException("The booking vehicle time block is missing")
            now = datetime.now(UTC)
            previous_status = booking.booking_status
            booking.booking_status = BookingStatus.COMPLETED
            booking.actual_return_at = now
            block.is_active = False
            vehicle.odometer_reading = post_return_inspection.odometer_reading
            scheduled_end = getattr(booking, "end_datetime", None)
            has_extra_fees = False
            if scheduled_end is not None:
                late_fee = calculate_late_return_fee(
                    vehicle=vehicle,
                    scheduled_end=scheduled_end,
                    actual_return=now,
                    tax_rate=self.settings.booking_tax_rate,
                    late_fee_hourly_multiplier=self.settings.booking_late_fee_hourly_multiplier,
                )
                if late_fee is not None:
                    has_extra_fees = True
                    booking.tax_amount = booking.tax_amount + late_fee.tax_amount
                    booking.total_amount = booking.total_amount + late_fee.total_amount
                    self.session.add(
                        BookingPricingItem(
                            booking_id=booking.id,
                            description=f"Late return fee ({late_fee.late_hours}h)",
                            item_type=PricingItemType.LATE_FEE,
                            amount=late_fee.fee_amount,
                        )
                    )
                    if late_fee.tax_amount > 0:
                        self.session.add(
                            BookingPricingItem(
                                booking_id=booking.id,
                                description="Late return fee tax",
                                item_type=PricingItemType.TAX,
                                amount=late_fee.tax_amount,
                            )
                        )
            damage_fee = getattr(post_return_inspection, "damage_fee", None)
            if damage_fee is not None and damage_fee > Decimal("0.00"):
                has_extra_fees = True
            if has_extra_fees and getattr(booking, "payment_status", None) == PaymentStatus.PAID:
                booking.payment_status = PaymentStatus.PARTIALLY_PAID
            driver_blocks = await self.session.scalars(
                select(DriverTimeBlock).where(
                    DriverTimeBlock.booking_id == booking.id,
                    DriverTimeBlock.is_active.is_(True),
                )
            )
            for driver_block in driver_blocks.all():
                driver_block.is_active = False
            assignments = await self.session.scalars(
                select(DriverAssignment).where(
                    DriverAssignment.booking_id == booking.id,
                    DriverAssignment.assignment_status == DriverAssignmentStatus.ASSIGNED,
                )
            )
            for assignment in assignments.all():
                assignment.assignment_status = DriverAssignmentStatus.RELEASED
                assignment.released_at = now
            self.session.add(
                BookingStatusHistory(
                    booking_id=booking.id,
                    old_status=previous_status,
                    new_status=BookingStatus.COMPLETED,
                    changed_by=actor_id,
                    reason="Vehicle return and post-return inspection recorded",
                )
            )
            self.session.add(
                OutboxEvent(
                    aggregate_type="booking",
                    aggregate_id=booking.id,
                    event_type="booking.returned",
                    payload={
                        "user_ids": [str(booking.customer_id)],
                        "notification_type": "BOOKING_RETURNED",
                        "title": "Vehicle return recorded",
                        "message": f"Reservation {booking.booking_reference} is complete.",
                        "reference_id": str(booking.id),
                        "admin_channels": ["admin:bookings"],
                    },
                )
            )
            await self.session.flush()
            await self.session.refresh(booking)
            return booking

    async def expire_stale_pending_bookings(self, *, batch_size: int = 100) -> int:
        expired_count = 0
        now = datetime.now(UTC)
        async with self.session.begin():
            bookings = list(
                (
                    await self.session.scalars(
                        select(Booking)
                        .where(
                            Booking.booking_status == BookingStatus.PENDING,
                            Booking.expires_at <= now,
                        )
                        .order_by(Booking.expires_at, Booking.id)
                        .limit(batch_size)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            expired_booking_ids: list[UUID] = []
            for booking in bookings:
                booking.booking_status = BookingStatus.EXPIRED
                expired_booking_ids.append(booking.id)
                history = BookingStatusHistory(
                    booking_id=booking.id,
                    old_status=BookingStatus.PENDING,
                    new_status=BookingStatus.EXPIRED,
                    reason="Pending reservation expired",
                )
                self.session.add(history)
                self.session.add(
                    OutboxEvent(
                        aggregate_type="booking",
                        aggregate_id=booking.id,
                        event_type="booking.expired",
                        payload={
                            "user_ids": [str(booking.customer_id)],
                            "notification_type": "BOOKING_EXPIRED",
                            "title": "Booking reservation expired",
                            "message": (
                                f"Reservation {booking.booking_reference} expired before payment."
                            ),
                            "reference_id": str(booking.id),
                            "admin_channels": ["admin:bookings"],
                        },
                    )
                )
                expired_count += 1
            if expired_booking_ids:
                blocks = await self.session.scalars(
                    select(VehicleTimeBlock).where(
                        VehicleTimeBlock.booking_id.in_(expired_booking_ids),
                        VehicleTimeBlock.is_active.is_(True),
                    )
                )
                for block in blocks.all():
                    block.is_active = False
                driver_blocks = await self.session.scalars(
                    select(DriverTimeBlock).where(
                        DriverTimeBlock.booking_id.in_(expired_booking_ids),
                        DriverTimeBlock.is_active.is_(True),
                    )
                )
                for driver_block in driver_blocks.all():
                    driver_block.is_active = False
                assignments = await self.session.scalars(
                    select(DriverAssignment).where(
                        DriverAssignment.booking_id.in_(expired_booking_ids),
                        DriverAssignment.assignment_status == DriverAssignmentStatus.ASSIGNED,
                    )
                )
                for assignment in assignments.all():
                    assignment.assignment_status = DriverAssignmentStatus.CANCELLED
                    assignment.released_at = now
            await self.session.flush()
        return expired_count

    async def _validate_request(
        self, data: BookingQuoteRequest, *, lock_vehicle: bool = False
    ) -> tuple[Vehicle, Branch, Branch, datetime]:
        now = datetime.now(UTC)
        if data.start_datetime.astimezone(UTC) <= now:
            raise ConflictException("Booking start time must be in the future")
        vehicle_query = select(Vehicle).where(
            Vehicle.id == data.vehicle_id,
            Vehicle.deleted_at.is_(None),
            Vehicle.operational_status == VehicleOperationalStatus.AVAILABLE,
        )
        if lock_vehicle:
            vehicle_query = vehicle_query.with_for_update()
        vehicle = await self.session.scalar(vehicle_query)
        if vehicle is None:
            raise ResourceNotFoundException("Available vehicle was not found")
        option = await self.session.scalar(
            select(VehicleRentalOption).where(
                VehicleRentalOption.vehicle_id == vehicle.id,
                VehicleRentalOption.rental_mode == RentalMode(data.rental_type.value),
            )
        )
        if option is None:
            raise ConflictException("This vehicle does not support the selected rental type")
        pickup_branch_query = select(Branch).where(
            Branch.id == data.pickup_branch_id,
            Branch.is_active.is_(True),
        )
        dropoff_branch_query = select(Branch).where(
            Branch.id == data.dropoff_branch_id,
            Branch.is_active.is_(True),
        )
        if lock_vehicle:
            pickup_branch_query = pickup_branch_query.with_for_update()
            dropoff_branch_query = dropoff_branch_query.with_for_update()
        pickup_branch = await self.session.scalar(pickup_branch_query)
        dropoff_branch = await self.session.scalar(dropoff_branch_query)
        if pickup_branch is None or dropoff_branch is None:
            raise ResourceNotFoundException("Active pickup and dropoff branches were not found")
        if pickup_branch.id != vehicle.branch_id:
            raise ConflictException("The selected vehicle is not available at the pickup branch")
        slot_end = data.end_datetime + timedelta(minutes=dropoff_branch.turnaround_buffer_minutes)
        conflicting_block = await self.session.scalar(
            select(VehicleTimeBlock.id)
            .where(
                VehicleTimeBlock.vehicle_id == vehicle.id,
                VehicleTimeBlock.is_active.is_(True),
                VehicleTimeBlock.start_datetime < slot_end,
                VehicleTimeBlock.end_datetime > data.start_datetime,
            )
            .limit(1)
        )
        if conflicting_block is not None:
            raise ConflictException("The vehicle is unavailable for the requested time window")
        return vehicle, pickup_branch, dropoff_branch, slot_end

    async def list_booking_addons(
        self, *, booking_id: UUID, customer_id: UUID | None
    ) -> list[BookingAddon]:
        await self.get_booking(booking_id=booking_id, customer_id=customer_id)
        return list(
            (
                await self.session.scalars(
                    select(BookingAddon)
                    .where(BookingAddon.booking_id == booking_id)
                    .order_by(BookingAddon.addon_name, BookingAddon.id)
                )
            ).all()
        )

    async def extend(
        self,
        *,
        booking_id: UUID,
        customer_id: UUID | None,
        actor_id: UUID,
        new_end_datetime: datetime,
        reason: str | None = None,
    ) -> Booking:
        try:
            async with self.session.begin():
                booking = await self.session.scalar(
                    select(Booking).where(Booking.id == booking_id).with_for_update()
                )
                if booking is None or (
                    customer_id is not None and booking.customer_id != customer_id
                ):
                    raise ResourceNotFoundException("Booking was not found")
                if booking.booking_status not in {
                    BookingStatus.PENDING,
                    BookingStatus.CONFIRMED,
                    BookingStatus.READY_FOR_PICKUP,
                    BookingStatus.ACTIVE,
                }:
                    raise ConflictException("Only upcoming or active bookings can be extended")
                if (
                    booking.booking_status == BookingStatus.PENDING
                    and booking.expires_at is not None
                    and booking.expires_at <= datetime.now(UTC)
                ):
                    raise ConflictException("Pending reservation has expired")
                if new_end_datetime.astimezone(UTC) <= booking.end_datetime.astimezone(UTC):
                    raise InvalidRequestException(
                        "new_end_datetime must be after the current booking end time"
                    )
                vehicle = await self.session.scalar(
                    select(Vehicle)
                    .where(
                        Vehicle.id == booking.vehicle_id,
                        Vehicle.deleted_at.is_(None),
                        Vehicle.operational_status == VehicleOperationalStatus.AVAILABLE,
                    )
                    .with_for_update()
                )
                if vehicle is None:
                    raise ConflictException("The booking vehicle is unavailable for extension")
                dropoff_branch = await self.session.scalar(
                    select(Branch).where(
                        Branch.id == booking.dropoff_branch_id,
                        Branch.is_active.is_(True),
                    )
                )
                if dropoff_branch is None:
                    raise ResourceNotFoundException("Active dropoff branch was not found")
                block = await self.session.scalar(
                    select(VehicleTimeBlock)
                    .where(
                        VehicleTimeBlock.booking_id == booking.id,
                        VehicleTimeBlock.is_active.is_(True),
                    )
                    .with_for_update()
                )
                if block is None:
                    raise ConflictException("The booking vehicle time block is missing")
                new_slot_end = new_end_datetime + timedelta(
                    minutes=dropoff_branch.turnaround_buffer_minutes
                )
                conflicting_vehicle_block = await self.session.scalar(
                    select(VehicleTimeBlock.id)
                    .where(
                        VehicleTimeBlock.vehicle_id == booking.vehicle_id,
                        VehicleTimeBlock.id != block.id,
                        VehicleTimeBlock.is_active.is_(True),
                        VehicleTimeBlock.start_datetime < new_slot_end,
                        VehicleTimeBlock.end_datetime > block.start_datetime,
                    )
                    .limit(1)
                )
                if conflicting_vehicle_block is not None:
                    raise ConflictException(
                        "The vehicle is unavailable for the extended time window"
                    )
                driver_blocks = list(
                    (
                        await self.session.scalars(
                            select(DriverTimeBlock)
                            .where(
                                DriverTimeBlock.booking_id == booking.id,
                                DriverTimeBlock.is_active.is_(True),
                            )
                            .with_for_update()
                        )
                    ).all()
                )
                for driver_block in driver_blocks:
                    driver_conflict = await self.session.scalar(
                        select(DriverTimeBlock.id)
                        .where(
                            DriverTimeBlock.driver_id == driver_block.driver_id,
                            DriverTimeBlock.id != driver_block.id,
                            DriverTimeBlock.is_active.is_(True),
                            DriverTimeBlock.start_datetime < new_end_datetime,
                            DriverTimeBlock.end_datetime > driver_block.start_datetime,
                        )
                        .limit(1)
                    )
                    if driver_conflict is not None:
                        raise ConflictException(
                            "The assigned chauffeur is unavailable for the extended window"
                        )
                extension_price = calculate_extension_price(
                    vehicle=vehicle,
                    rental_type=booking.rental_type,
                    previous_end=booking.end_datetime,
                    new_end=new_end_datetime,
                    tax_rate=self.settings.booking_tax_rate,
                    chauffeur_fee_per_hour=self.settings.chauffeur_fee_per_hour,
                )
                previous_end = booking.end_datetime
                booking.end_datetime = new_end_datetime
                block.end_datetime = new_slot_end
                for driver_block in driver_blocks:
                    driver_block.end_datetime = new_end_datetime
                booking.rental_amount = booking.rental_amount + extension_price.rental_amount
                booking.driver_fee_amount = (
                    booking.driver_fee_amount + extension_price.driver_fee_amount
                )
                booking.tax_amount = booking.tax_amount + extension_price.tax_amount
                booking.total_amount = booking.total_amount + extension_price.total_amount
                if (
                    getattr(booking, "payment_status", None) == PaymentStatus.PAID
                    and extension_price.total_amount > 0
                ):
                    booking.payment_status = PaymentStatus.PARTIALLY_PAID
                snapshot = dict(booking.pricing_snapshot or {})
                snapshot["end_datetime"] = new_end_datetime.isoformat()
                snapshot["total_amount"] = str(booking.total_amount)
                snapshot["last_extension_hours"] = extension_price.extra_hours
                booking.pricing_snapshot = snapshot
                if extension_price.rental_amount > 0:
                    self.session.add(
                        BookingPricingItem(
                            booking_id=booking.id,
                            description=f"Booking extension ({extension_price.extra_hours}h)",
                            item_type=PricingItemType.EXTENSION,
                            amount=extension_price.rental_amount,
                        )
                    )
                if extension_price.driver_fee_amount > 0:
                    self.session.add(
                        BookingPricingItem(
                            booking_id=booking.id,
                            description="Booking extension chauffeur",
                            item_type=PricingItemType.CHAUFFEUR,
                            amount=extension_price.driver_fee_amount,
                        )
                    )
                if extension_price.tax_amount > 0:
                    self.session.add(
                        BookingPricingItem(
                            booking_id=booking.id,
                            description="Booking extension tax",
                            item_type=PricingItemType.TAX,
                            amount=extension_price.tax_amount,
                        )
                    )
                self.session.add(
                    BookingStatusHistory(
                        booking_id=booking.id,
                        old_status=booking.booking_status,
                        new_status=booking.booking_status,
                        changed_by=actor_id,
                        reason=reason
                        or (
                            f"Booking extended from {previous_end.isoformat()} "
                            f"to {new_end_datetime.isoformat()}"
                        ),
                    )
                )
                self.session.add(
                    OutboxEvent(
                        aggregate_type="booking",
                        aggregate_id=booking.id,
                        event_type="booking.extended",
                        payload={
                            "user_ids": [str(booking.customer_id)],
                            "notification_type": "BOOKING_EXTENDED",
                            "title": "Booking extended",
                            "message": (
                                f"Reservation {booking.booking_reference} extended to "
                                f"{new_end_datetime.isoformat()}."
                            ),
                            "reference_id": str(booking.id),
                            "admin_channels": ["admin:bookings"],
                        },
                    )
                )
                await self.session.flush()
                await self.session.refresh(booking)
                return booking
        except IntegrityError as error:
            raise ConflictException(
                "The vehicle or driver became unavailable for the extended time window"
            ) from error

    def _price(
        self,
        data: BookingQuoteRequest,
        vehicle: Vehicle,
        *,
        subscription_plan: SubscriptionPlan | None = None,
    ) -> PricingBreakdown:
        try:
            addon_lines = resolve_booking_addons(
                [(item.addon_code, item.quantity) for item in data.addons]
            )
        except ValueError as error:
            raise InvalidRequestException(str(error)) from error
        return calculate_booking_price(
            vehicle=vehicle,
            rental_type=data.rental_type,
            start_datetime=data.start_datetime,
            end_datetime=data.end_datetime,
            tax_rate=self.settings.booking_tax_rate,
            chauffeur_fee_per_hour=self.settings.chauffeur_fee_per_hour,
            addon_lines=addon_lines,
            discount_percent=(
                subscription_plan.discount_percent
                if subscription_plan is not None
                else Decimal("0.00")
            ),
            waive_security_deposit=(
                subscription_plan.waive_security_deposit if subscription_plan is not None else False
            ),
            subscription_plan_code=subscription_plan.code if subscription_plan else None,
        )

    def _add_pricing_items(self, booking_id: UUID, price: PricingBreakdown) -> None:
        items = [
            ("Vehicle rental", PricingItemType.RENTAL, price.rental_amount),
            ("Chauffeur service", PricingItemType.CHAUFFEUR, price.driver_fee_amount),
            *(
                (f"{addon.name} x{addon.quantity}", PricingItemType.ADDON, addon.total_price)
                for addon in price.addon_lines
            ),
            ("Subscription discount", PricingItemType.DISCOUNT, price.discount_amount),
            ("Tax", PricingItemType.TAX, price.tax_amount),
            ("Security deposit", PricingItemType.DEPOSIT, price.security_deposit_amount),
        ]
        for description, item_type, amount in items:
            if amount > 0:
                self.session.add(
                    BookingPricingItem(
                        booking_id=booking_id,
                        description=description,
                        item_type=item_type,
                        amount=amount,
                    )
                )
