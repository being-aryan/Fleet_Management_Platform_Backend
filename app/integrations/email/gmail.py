import base64
import re
from email.message import EmailMessage
from importlib import import_module
from pathlib import Path
from typing import Any, cast

import httpx

from app.config import get_settings
from app.core.exceptions import ExternalServiceException

settings = get_settings()


def safe_provider_failure(operation: str, response: httpx.Response) -> str:
    reason = ""
    try:
        payload = response.json()
        error = payload.get("error", {})
        if isinstance(error, str):
            reason = error
        elif isinstance(error, dict):
            reasons = error.get("errors", [])
            if reasons and isinstance(reasons[0], dict):
                reason = str(reasons[0].get("reason", ""))
            if not reason:
                reason = str(error.get("status", ""))
    except (ValueError, AttributeError):
        reason = ""
    safe_reason = re.sub(r"[^A-Za-z0-9_]+", "", reason)[:60]
    suffix = f" ({safe_reason})" if safe_reason else ""
    return f"Gmail {operation} failed with HTTP {response.status_code}{suffix}"


class GmailApiEmailProvider:
    async def send_verification_code(
        self, *, recipient: str, code: str, expires_in_minutes: int
    ) -> None:
        if not all(
            [
                settings.gmail_oauth_client_id,
                settings.gmail_oauth_client_secret,
                settings.gmail_oauth_refresh_token,
                settings.gmail_sender_email,
            ]
        ):
            raise ExternalServiceException("Gmail OAuth credentials are not configured")
        template_library = self._get_template_library()
        template_dir = Path(__file__).resolve().parents[2] / "templates" / "emails"
        template_environment = template_library.Environment(
            loader=template_library.FileSystemLoader(template_dir),
            autoescape=template_library.select_autoescape(["html"]),
        )
        template = template_environment.get_template("email_verification.html")
        html = template.render(code=code, expires_in_minutes=expires_in_minutes)
        message = EmailMessage()
        message["From"] = f"{settings.gmail_sender_name} <{settings.gmail_sender_email}>"
        message["To"] = recipient
        message["Subject"] = "Verify your email address"
        message.set_content(
            f"Your verification code is {code}. It expires in {expires_in_minutes} minutes."
        )
        message.add_alternative(html, subtype="html")
        raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")
        await self._send_raw_message(raw_message)

    async def send_email(
        self,
        *,
        recipient: str,
        subject: str,
        text_body: str,
        html_body: str | None = None,
    ) -> str:
        if not all(
            [
                settings.gmail_oauth_client_id,
                settings.gmail_oauth_client_secret,
                settings.gmail_oauth_refresh_token,
                settings.gmail_sender_email,
            ]
        ):
            raise ExternalServiceException("Gmail OAuth credentials are not configured")
        message = EmailMessage()
        message["From"] = f"{settings.gmail_sender_name} <{settings.gmail_sender_email}>"
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(text_body)
        if html_body is not None:
            message.add_alternative(html_body, subtype="html")
        raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")
        return await self._send_raw_message(raw_message)

    @staticmethod
    async def _send_raw_message(raw_message: str) -> str:
        if not all(
            [
                settings.gmail_oauth_client_id,
                settings.gmail_oauth_client_secret,
                settings.gmail_oauth_refresh_token,
                settings.gmail_sender_email,
            ]
        ):
            raise ExternalServiceException("Gmail OAuth credentials are not configured")
        operation = "OAuth token refresh"
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                token_response = await client.post(
                    "https://oauth2.googleapis.com/token",
                    data={
                        "client_id": settings.gmail_oauth_client_id,
                        "client_secret": settings.gmail_oauth_client_secret,
                        "refresh_token": settings.gmail_oauth_refresh_token,
                        "grant_type": "refresh_token",
                    },
                )
                token_response.raise_for_status()
                access_token = token_response.json()["access_token"]
                operation = "message send"
                send_response = await client.post(
                    "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                    headers={"Authorization": f"Bearer {access_token}"},
                    json={"raw": raw_message},
                )
                send_response.raise_for_status()
                response_payload = send_response.json()
                message_id = response_payload.get("id")
                if not isinstance(message_id, str) or not message_id:
                    raise ValueError("Gmail response did not contain a message ID")
                return message_id
        except httpx.HTTPStatusError as error:
            raise ExternalServiceException(
                safe_provider_failure(operation, error.response)
            ) from error
        except (httpx.HTTPError, KeyError, ValueError) as error:
            raise ExternalServiceException(f"Gmail {operation} request failed") from error

    @staticmethod
    def _get_template_library() -> Any:
        try:
            return cast(Any, import_module("jinja2"))
        except ImportError as error:
            raise ExternalServiceException("Jinja2 is not installed") from error
