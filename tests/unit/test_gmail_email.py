import base64
from typing import Any

import httpx
import pytest

from app.core.exceptions import ExternalServiceException
from app.integrations.email import gmail
from app.integrations.email.gmail import GmailApiEmailProvider, safe_provider_failure


class FakeResponse:
    def __init__(self, payload: dict[str, str] | None = None) -> None:
        self.payload = payload or {}

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, str]:
        return self.payload


class FakeAsyncClient:
    calls: list[tuple[str, dict[str, Any]]]

    def __init__(self, timeout: int) -> None:
        self.calls = []
        FakeAsyncClient.calls = self.calls

    async def __aenter__(self) -> "FakeAsyncClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs))
        if url.endswith("/token"):
            return FakeResponse({"access_token": "access-token"})
        return FakeResponse({"id": "message-id"})


class FakeTemplate:
    def render(self, **values: str | int) -> str:
        return f"<p>{values['code']}</p>"


class FakeTemplateEnvironment:
    def __init__(self, **kwargs: object) -> None:
        return None

    def get_template(self, name: str) -> FakeTemplate:
        return FakeTemplate()


class FakeTemplateLibrary:
    Environment = FakeTemplateEnvironment
    FileSystemLoader = staticmethod(lambda path: path)
    select_autoescape = staticmethod(lambda extensions: extensions)


@pytest.mark.asyncio
async def test_email_is_sent_using_gmail_oauth_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gmail.settings, "gmail_oauth_client_id", "client-id")
    monkeypatch.setattr(gmail.settings, "gmail_oauth_client_secret", "client-secret")
    monkeypatch.setattr(gmail.settings, "gmail_oauth_refresh_token", "refresh-token")
    monkeypatch.setattr(gmail.settings, "gmail_sender_email", "sender@example.com")
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        GmailApiEmailProvider,
        "_get_template_library",
        staticmethod(lambda: FakeTemplateLibrary),
    )

    await GmailApiEmailProvider().send_verification_code(
        recipient="customer@example.com", code="012345", expires_in_minutes=10
    )

    token_url, token_call = FakeAsyncClient.calls[0]
    send_url, send_call = FakeAsyncClient.calls[1]
    assert token_url == "https://oauth2.googleapis.com/token"
    assert token_call["data"]["grant_type"] == "refresh_token"
    assert send_url == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
    assert send_call["headers"]["Authorization"] == "Bearer access-token"
    raw = send_call["json"]["raw"]
    message = base64.urlsafe_b64decode(raw + "==").decode()
    assert "customer@example.com" in message
    assert "012345" in message


@pytest.mark.asyncio
async def test_email_fails_clearly_without_oauth_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gmail.settings, "gmail_oauth_client_id", None)

    with pytest.raises(ExternalServiceException, match="credentials are not configured"):
        await GmailApiEmailProvider().send_verification_code(
            recipient="customer@example.com", code="012345", expires_in_minutes=10
        )


@pytest.mark.asyncio
async def test_generic_email_uses_gmail_api_and_returns_provider_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gmail.settings, "gmail_oauth_client_id", "client-id")
    monkeypatch.setattr(gmail.settings, "gmail_oauth_client_secret", "client-secret")
    monkeypatch.setattr(gmail.settings, "gmail_oauth_refresh_token", "refresh-token")
    monkeypatch.setattr(gmail.settings, "gmail_sender_email", "sender@example.com")
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    message_id = await GmailApiEmailProvider().send_email(
        recipient="customer@example.com",
        subject="Booking update",
        text_body="Your booking was updated.",
    )

    assert message_id == "message-id"
    raw = FakeAsyncClient.calls[1][1]["json"]["raw"]
    message = base64.urlsafe_b64decode(raw + "==").decode()
    assert "Booking update" in message
    assert "Your booking was updated." in message


def test_provider_failure_contains_only_safe_status_and_reason() -> None:
    response = httpx.Response(
        403,
        json={
            "error": {
                "errors": [{"reason": "insufficientPermissions"}],
                "message": "private details",
            }
        },
    )

    message = safe_provider_failure("message send", response)

    assert message == "Gmail message send failed with HTTP 403 (insufficientPermissions)"
    assert "private details" not in message
