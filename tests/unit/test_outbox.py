from app.workers.outbox import ADMIN_CHANNEL_PERMISSIONS, delivery_channels_for_recipient


def test_admin_channels_map_to_manage_permissions() -> None:
    assert ADMIN_CHANNEL_PERMISSIONS == {
        "admin:bookings": "bookings:manage",
        "admin:payments": "payments:manage",
    }


def test_admin_only_notifications_do_not_create_email_deliveries() -> None:
    assert delivery_channels_for_recipient(admin_only=True) == ("IN_APP", "WEBSOCKET")
    assert delivery_channels_for_recipient(admin_only=False) == (
        "IN_APP",
        "WEBSOCKET",
        "EMAIL",
    )
