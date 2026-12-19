from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, or_, select

from app.database.session import SessionFactory
from app.managers.booking_manager import BookingManager
from app.models.booking_model import Booking, BookingStatus
from app.models.notification_model import OutboxEvent
from app.workers.delivery import retry_failed_email_deliveries
from app.workers.outbox import publish_pending_events, publish_websocket_deliveries


async def expire_pending_bookings() -> int:
    async with SessionFactory() as session:
        return await BookingManager(session).expire_stale_pending_bookings()


async def publish_outbox_batch() -> int:
    return await publish_pending_events()


async def retry_notification_deliveries() -> tuple[int, int]:
    websocket_count = await publish_websocket_deliveries()
    email_count = await retry_failed_email_deliveries()
    return websocket_count, email_count


async def queue_booking_reminders() -> int:
    now = datetime.now(UTC)
    reminder_count = 0
    async with SessionFactory() as session, session.begin():
        pickup_reminded = exists(
            select(OutboxEvent.id).where(
                OutboxEvent.aggregate_id == Booking.id,
                OutboxEvent.event_type == "booking.pickup_reminder",
            )
        )
        return_reminded = exists(
            select(OutboxEvent.id).where(
                OutboxEvent.aggregate_id == Booking.id,
                OutboxEvent.event_type == "booking.return_reminder",
            )
        )
        bookings = list(
            (
                await session.scalars(
                    select(Booking)
                    .where(
                        or_(
                            (
                                Booking.booking_status.in_(
                                    (BookingStatus.CONFIRMED, BookingStatus.READY_FOR_PICKUP)
                                )
                            )
                            & (Booking.start_datetime > now)
                            & (Booking.start_datetime <= now + timedelta(hours=24))
                            & ~pickup_reminded,
                            (Booking.booking_status == BookingStatus.ACTIVE)
                            & (Booking.end_datetime > now)
                            & (Booking.end_datetime <= now + timedelta(hours=24))
                            & ~return_reminded,
                        )
                    )
                    .order_by(Booking.start_datetime, Booking.id)
                    .limit(100)
                    .with_for_update(skip_locked=True)
                )
            ).all()
        )
        for booking in bookings:
            if booking.booking_status == BookingStatus.ACTIVE:
                reminder_type = "RETURN"
                remind_at = booking.end_datetime
            else:
                reminder_type = "PICKUP"
                remind_at = booking.start_datetime
            dedupe_key = f"booking:{booking.id}:{reminder_type.lower()}_reminder"
            existing = await session.scalar(
                select(OutboxEvent.id).where(OutboxEvent.dedupe_key == dedupe_key)
            )
            if existing is not None:
                continue
            session.add(
                OutboxEvent(
                    aggregate_type="booking",
                    aggregate_id=booking.id,
                    event_type=f"booking.{reminder_type.lower()}_reminder",
                    dedupe_key=dedupe_key,
                    payload={
                        "user_ids": [str(booking.customer_id)],
                        "notification_type": f"BOOKING_{reminder_type}_REMINDER",
                        "title": f"Upcoming booking {reminder_type.lower()}",
                        "message": (
                            f"Reservation {booking.booking_reference} is scheduled for "
                            f"{remind_at.isoformat()}."
                        ),
                        "reference_id": str(booking.id),
                    },
                )
            )
            reminder_count += 1
        await session.flush()
    return reminder_count
