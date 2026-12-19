from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select

from app.database.session import SessionFactory
from app.integrations.email.gmail import GmailApiEmailProvider
from app.models.identity_model import User
from app.models.notification_model import Notification, NotificationDelivery


async def send_email_delivery(delivery_id: UUID) -> bool:
    now = datetime.now(UTC)
    async with SessionFactory() as session:
        async with session.begin():
            delivery = await session.scalar(
                select(NotificationDelivery)
                .where(NotificationDelivery.id == delivery_id)
                .with_for_update()
            )
            if delivery is None or delivery.channel != "EMAIL":
                return False
            if delivery.delivery_status == "SENT" or delivery.attempts >= 10:
                return False
            if delivery.delivery_status == "SENDING" and delivery.claimed_at is not None:
                if delivery.claimed_at > now - timedelta(minutes=2):
                    return False
            if delivery.delivery_status == "FAILED" and delivery.failed_at is not None:
                delay_seconds = min(2**delivery.attempts, 3600)
                if delivery.failed_at > now - timedelta(seconds=delay_seconds):
                    return False
            notification = await session.scalar(
                select(Notification).where(Notification.id == delivery.notification_id)
            )
            if notification is None:
                delivery.delivery_status = "FAILED"
                delivery.failed_at = now
                delivery.last_error = "Notification was not found"
                return False
            recipient = await session.scalar(
                select(User.email).where(
                    User.id == notification.user_id,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    User.is_blocked.is_(False),
                )
            )
            if recipient is None:
                delivery.delivery_status = "FAILED"
                delivery.failed_at = now
                delivery.last_error = "Notification recipient was not found"
                return False
            delivery.delivery_status = "SENDING"
            delivery.attempts += 1
            delivery.claimed_at = now
            title = notification.title
            body = notification.message
            await session.flush()
    try:
        provider_message_id = await GmailApiEmailProvider().send_email(
            recipient=recipient,
            subject=title,
            text_body=body,
        )
    except Exception as error:
        async with SessionFactory() as session, session.begin():
            delivery = await session.scalar(
                select(NotificationDelivery)
                .where(NotificationDelivery.id == delivery_id)
                .with_for_update()
            )
            if delivery is None:
                return False
            delivery.delivery_status = "FAILED"
            delivery.failed_at = datetime.now(UTC)
            delivery.claimed_at = None
            delivery.last_error = str(error)[:500]
        return False
    async with SessionFactory() as session, session.begin():
        delivery = await session.scalar(
            select(NotificationDelivery)
            .where(NotificationDelivery.id == delivery_id)
            .with_for_update()
        )
        if delivery is None:
            return False
        delivery.delivery_status = "SENT"
        delivery.sent_at = datetime.now(UTC)
        delivery.claimed_at = None
        delivery.failed_at = None
        delivery.last_error = None
        delivery.provider_message_id = provider_message_id
    return True


async def retry_failed_email_deliveries(*, batch_size: int = 100) -> int:
    now = datetime.now(UTC)
    async with SessionFactory() as session:
        delivery_ids = list(
            (
                await session.scalars(
                    select(NotificationDelivery.id)
                    .where(
                        NotificationDelivery.channel == "EMAIL",
                        NotificationDelivery.attempts < 10,
                        or_(
                            NotificationDelivery.delivery_status == "PENDING",
                            (
                                (NotificationDelivery.delivery_status == "FAILED")
                                & (NotificationDelivery.failed_at <= now - timedelta(seconds=60))
                            ),
                            (
                                (NotificationDelivery.delivery_status == "SENDING")
                                & (NotificationDelivery.claimed_at < now - timedelta(minutes=2))
                            ),
                        ),
                    )
                    .order_by(NotificationDelivery.created_at, NotificationDelivery.id)
                    .limit(batch_size)
                )
            ).all()
        )
    succeeded = 0
    for delivery_id in delivery_ids:
        if await send_email_delivery(delivery_id):
            succeeded += 1
    return succeeded
