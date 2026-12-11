from app.database.base import Base
from app.models.notification_model import (
    IdempotencyRecord,
    Notification,
    NotificationDelivery,
    OutboxEvent,
)


def test_notification_outbox_and_idempotency_models_are_registered() -> None:
    assert Notification.__tablename__ == "notifications"
    assert NotificationDelivery.__tablename__ == "notification_deliveries"
    assert OutboxEvent.__tablename__ == "outbox_events"
    assert IdempotencyRecord.__tablename__ == "idempotency_records"
    assert {
        "notifications",
        "notification_deliveries",
        "outbox_events",
        "idempotency_records",
    }.issubset(Base.metadata.tables)


def test_notification_source_event_index_deduplicates_per_user() -> None:
    indexes = {index.name: index for index in Notification.__table__.indexes}
    index = indexes["uq_notifications_source_event_user"]
    assert index.unique is True
    assert set(index.columns.keys()) == {"source_event_id", "user_id"}
