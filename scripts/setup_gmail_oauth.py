import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from app.config import get_settings

AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
ENV_PATH = Path(".env")


def save_refresh_token(refresh_token: str) -> None:
    if not ENV_PATH.is_file():
        raise RuntimeError(".env is missing; copy .env.example to .env first")
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    replacement = f"GMAIL_OAUTH_REFRESH_TOKEN={refresh_token}"
    found = False
    updated_lines = []
    for line in lines:
        if line.startswith("GMAIL_OAUTH_REFRESH_TOKEN="):
            updated_lines.append(replacement)
            found = True
        else:
            updated_lines.append(line)
    if not found:
        updated_lines.append(replacement)
    ENV_PATH.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
    ENV_PATH.chmod(0o600)


def receive_authorization_code(state: str, redirect_uri: str, authorization_url: str) -> str:
    result: dict[str, str] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = parse_qs(urlparse(self.path).query)
            if (
                urlparse(self.path).path != "/oauth2callback"
                or query.get("state", [""])[0] != state
            ):
                self.send_error(400)
                return
            if "error" in query:
                result["error"] = "Google authorization was denied"
            else:
                authorization_code = query.get("code", [""])[0]
                if not authorization_code:
                    self.send_error(400)
                    return
                result["code"] = authorization_code
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Google OAuth received. You can close this browser tab.")

        def log_message(self, format: str, *args: object) -> None:
            return

    parsed_redirect = urlparse(redirect_uri)
    if parsed_redirect.scheme != "http" or parsed_redirect.hostname != "127.0.0.1":
        raise RuntimeError("OAuth redirect must use localhost over HTTP")
    server = ThreadingHTTPServer(
        (parsed_redirect.hostname, parsed_redirect.port or 80), CallbackHandler
    )

    def serve_until_callback() -> None:
        deadline = time.monotonic() + 300
        while "code" not in result and "error" not in result:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            server.timeout = min(1, remaining)
            server.handle_request()

    thread = threading.Thread(target=serve_until_callback, daemon=True)
    thread.start()
    if not webbrowser.open(authorization_url):
        print(authorization_url)
    thread.join(timeout=305)
    server.server_close()
    if thread.is_alive() or "code" not in result:
        raise RuntimeError(
            result.get("error", "OAuth callback timed out or contained invalid state")
        )
    return result["code"]


def main() -> None:
    settings = get_settings()
    if not settings.gmail_oauth_client_id or not settings.gmail_oauth_client_secret:
        raise RuntimeError("Set GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET in .env first")
    state = secrets.token_urlsafe(32)
    authorization_url = (
        AUTHORIZATION_ENDPOINT
        + "?"
        + urlencode(
            {
                "client_id": settings.gmail_oauth_client_id,
                "redirect_uri": settings.gmail_oauth_redirect_uri,
                "response_type": "code",
                "scope": GMAIL_SEND_SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
            }
        )
    )
    authorization_code = receive_authorization_code(
        state, settings.gmail_oauth_redirect_uri, authorization_url
    )
    try:
        response = httpx.post(
            TOKEN_ENDPOINT,
            data={
                "client_id": settings.gmail_oauth_client_id,
                "client_secret": settings.gmail_oauth_client_secret,
                "code": authorization_code,
                "grant_type": "authorization_code",
                "redirect_uri": settings.gmail_oauth_redirect_uri,
            },
            timeout=15,
        )
        response.raise_for_status()
        refresh_token = response.json().get("refresh_token")
        if not refresh_token:
            raise RuntimeError("Google did not return a refresh token; reauthorize and consent")
        save_refresh_token(refresh_token)
    except (httpx.HTTPError, ValueError) as error:
        raise RuntimeError("Gmail OAuth token exchange failed") from error
    print("Gmail OAuth refresh token saved to .env. Do not share that file.")


if __name__ == "__main__":
    main()
