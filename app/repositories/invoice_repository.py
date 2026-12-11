from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking_model import Booking, BookingAddon, BookingPricingItem
from app.models.fleet_model import Branch, Vehicle
from app.models.identity_model import User
from app.models.invoice_model import Invoice


@dataclass(frozen=True)
class InvoiceSource:
    booking: Booking
    customer: User
    vehicle: Vehicle
    pickup_branch: Branch
    dropoff_branch: Branch
    pricing_items: tuple[BookingPricingItem, ...]
    addons: tuple[BookingAddon, ...]


class InvoiceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_booking(self, booking_id: UUID) -> Invoice | None:
        return await self.session.scalar(select(Invoice).where(Invoice.booking_id == booking_id))

    async def get_by_id(self, invoice_id: UUID, *, customer_id: UUID | None) -> Invoice | None:
        conditions = [Invoice.id == invoice_id]
        if customer_id is not None:
            conditions.append(Invoice.customer_id == customer_id)
        return await self.session.scalar(select(Invoice).where(*conditions))

    async def get_source(self, booking_id: UUID, *, lock: bool) -> InvoiceSource | None:
        booking_query = select(Booking).where(Booking.id == booking_id)
        if lock:
            booking_query = booking_query.with_for_update()
        booking = await self.session.scalar(booking_query)
        if booking is None:
            return None
        customer = await self.session.get(User, booking.customer_id)
        vehicle = await self.session.get(Vehicle, booking.vehicle_id)
        pickup_branch = await self.session.get(Branch, booking.pickup_branch_id)
        dropoff_branch = await self.session.get(Branch, booking.dropoff_branch_id)
        pricing_items = await self.session.scalars(
            select(BookingPricingItem)
            .where(BookingPricingItem.booking_id == booking.id)
            .order_by(BookingPricingItem.id)
        )
        addons = await self.session.scalars(
            select(BookingAddon)
            .where(BookingAddon.booking_id == booking.id)
            .order_by(BookingAddon.id)
        )
        if customer is None or vehicle is None or pickup_branch is None or dropoff_branch is None:
            return None
        return InvoiceSource(
            booking=booking,
            customer=customer,
            vehicle=vehicle,
            pickup_branch=pickup_branch,
            dropoff_branch=dropoff_branch,
            pricing_items=tuple(pricing_items.all()),
            addons=tuple(addons.all()),
        )

    async def next_sequence_value(self) -> int:
        value = await self.session.scalar(text("SELECT nextval('invoice_number_seq')"))
        return int(value)
