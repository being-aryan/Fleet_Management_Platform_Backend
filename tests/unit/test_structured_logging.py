from app.core.logging import redact_sensitive_fields


def test_structured_logs_redact_secrets_and_personal_data_recursively() -> None:
    event = {
        "event": "request",
        "request_id": "safe-id",
        "email": "person@example.com",
        "headers": {"authorization": "Bearer secret", "content_type": "application/json"},
        "details": [{"phone_number": "+10000000000", "status": "ok"}],
    }

    redacted = redact_sensitive_fields(None, "info", event)

    assert redacted["request_id"] == "safe-id"
    assert redacted["email"] == "[REDACTED]"
    assert redacted["headers"]["authorization"] == "[REDACTED]"
    assert redacted["details"][0]["phone_number"] == "[REDACTED]"
