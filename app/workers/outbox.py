import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select

from app.database.redis import redis_client
from app.database.session import SessionFactory
from app.models.identity_model import Permission, RolePermission, User, UserRole
from app.models.notification_model import Notification, NotificationDelivery, OutboxEvent

ADMIN_CHANNEL_PERMISSIONS = {
    "admin:bookings": "bookings:manage",
    "admin:payments": "payments:manage",
}


def delivery_channels_for_recipient(*, admin_only: bool) -> tuple[str, ...]:
    if admin_only:
        return ("IN_APP", "WEBSOCKET")
    return ("IN_APP", "WEBSOCKET", "EMAIL")


async def publish_pending_events(*, batch_size: int = 100) -> int:
    now = datetime.now(UTC)
    notification_ids: list[UUID] = []
    async with SessionFactory() as session:
        async with session.begin():
            events = list(
                (
                    await session.scalars(
                        select(OutboxEvent)
                        .where(
                            or_(
                                OutboxEvent.status == "PENDING",
                                (
                                    (OutboxEvent.status == "PROCESSING")
                                    & (OutboxEvent.claimed_at < now - timedelta(minutes=2))
                                ),
                            ),
                            OutboxEvent.attempts < 10,
                        )
                        .order_by(OutboxEvent.created_at, OutboxEvent.id)
                        .limit(batch_size)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            for event in events:
                event.status = "PROCESSING"
                event.claimed_at = now
                event.attempts += 1
                payload = event.payload
                user_ids = payload.get("user_ids", [])
                if not isinstance(user_ids, list):
                    event.status = "FAILED"
                    event.last_error = "Outbox payload user_ids must be a list"
                    continue
                admin_channels = payload.get("admin_channels", [])
                if not isinstance(admin_channels, list):
                    event.status = "FAILED"
                    event.last_error = "Outbox payload admin_channels must be a list"
                    continue
                try:
                    raw_recipients = {UUID(str(raw_user_id)) for raw_user_id in user_ids}
                except ValueError:
                    event.status = "FAILED"
                    event.last_error = "Outbox payload contains an invalid user id"
                    continue
                user_recipients: set[UUID] = set()
                if raw_recipients:
                    user_recipients = set(
                        (
                            await session.scalars(
                                select(User.id).where(
                                    User.id.in_(raw_recipients),
                                    User.deleted_at.is_(None),
                                    User.is_active.is_(True),
                                    User.is_blocked.is_(False),
                                    User.is_email_verified.is_(True),
                                )
                            )
                        ).all()
                    )
                permission_names = {
                    ADMIN_CHANNEL_PERMISSIONS[channel]
                    for channel in admin_channels
                    if channel in ADMIN_CHANNEL_PERMISSIONS
                }
                admin_recipients: set[UUID] = set()
                if permission_names:
                    admin_recipients = set(
                        (
                            await session.scalars(
                                select(User.id)
                                .join(UserRole, UserRole.user_id == User.id)
                                .join(RolePermission, RolePermission.role_id == UserRole.role_id)
                                .join(
                                    Permission,
                                    Permission.id == RolePermission.permission_id,
                                )
                                .where(
                                    Permission.name.in_(permission_names),
                                    User.deleted_at.is_(None),
                                    User.is_active.is_(True),
                                    User.is_blocked.is_(False),
                                    User.is_email_verified.is_(True),
                                )
                                .distinct()
                            )
                        ).all()
                    )
                for user_id in user_recipients | admin_recipients:
                    existing = await session.scalar(
                        select(Notification.id).where(
                            Notification.source_event_id == event.id,
                            Notification.user_id == user_id,
                        )
                    )
                    if existing is not None:
                        continue
                    reference_uuid: UUID | None = None
                    if payload.get("reference_id"):
                        try:
                            reference_uuid = UUID(str(payload["reference_id"]))
                        except ValueError:
                            reference_uuid = None
                    notification = Notification(
                        user_id=user_id,
                        source_event_id=event.id,
                        title=str(payload.get("title", event.event_type))[:160],
                        message=str(payload.get("message", event.event_type))[:1000],
                        notification_type=str(payload.get("notification_type", event.event_type))[
                            :80
                        ],
                        reference_id=reference_uuid,
                    )
                    session.add(notification)
                    await session.flush()
                    notification_ids.append(notification.id)
                    admin_only = user_id in admin_recipients and user_id not in user_recipients
                    for channel in delivery_channels_for_recipient(admin_only=admin_only):
                        session.add(
                            NotificationDelivery(
                                notification_id=notification.id,
                                channel=channel,
                                delivery_status="SENT" if channel == "IN_APP" else "PENDING",
                                sent_at=now if channel == "IN_APP" else None,
                            )
                        )
                if event.status != "FAILED":
                    event.status = "PUBLISHED"
                    event.published_at = now
                    event.last_error = None
                event.claimed_at = None
            await session.flush()
    if notification_ids:
        await publish_websocket_deliveries(notification_ids=notification_ids)
    return len(notification_ids)


async def publish_websocket_deliveries(*, notification_ids: list[UUID] | None = None) -> int:
    if notification_ids is not None and not notification_ids:
        return 0
    sent_count = 0
    now = datetime.now(UTC)
    async with SessionFactory() as session:
        query = (
            select(NotificationDelivery, Notification)
            .join(Notification, Notification.id == NotificationDelivery.notification_id)
            .where(
                NotificationDelivery.channel == "WEBSOCKET",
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
                NotificationDelivery.attempts < 10,
            )
            .order_by(NotificationDelivery.created_at, NotificationDelivery.id)
            .limit(100)
        )
        if notification_ids is not None:
            query = query.where(NotificationDelivery.notification_id.in_(notification_ids))
        async with session.begin():
            results = list((await session.execute(query.with_for_update(skip_locked=True))).all())
            for delivery, _ in results:
                delivery.delivery_status = "SENDING"
                delivery.attempts += 1
                delivery.claimed_at = now
            await session.flush()
        for delivery, notification in results:
            message = json.dumps(
                {
                    "type": "notification",
                    "notification_id": str(notification.id),
                    "title": notification.title,
                    "message": notification.message,
                    "notification_type": notification.notification_type,
                    "reference_id": str(notification.reference_id)
                    if notification.reference_id
                    else None,
                }
            )
            try:
                await redis_client.publish(f"user:{notification.user_id}", message)
                delivery.delivery_status = "SENT"
                delivery.sent_at = datetime.now(UTC)
                delivery.failed_at = None
                delivery.last_error = None
                delivery.claimed_at = None
                sent_count += 1
            except Exception as error:
                delivery.delivery_status = "FAILED"
                delivery.failed_at = datetime.now(UTC)
                delivery.last_error = str(error)[:500]
                delivery.claimed_at = None
            await session.commit()
    return sent_count
