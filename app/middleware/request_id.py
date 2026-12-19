from uuid import uuid4

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.audit import reset_audit_request_context, set_audit_request_context
from app.core.client_ip import resolve_client_ip


class RequestIDMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        client = scope.get("client")
        forwarded_values: list[str] = []
        for header_name, header_value in scope.get("headers", []):
            if header_name.lower() == b"x-forwarded-for":
                forwarded_values.append(header_value.decode("latin-1"))
        forwarded_for = ", ".join(forwarded_values) if forwarded_values else None
        resolved_ip = resolve_client_ip(str(client[0]) if client else None, forwarded_for)
        ip_address = None if resolved_ip == "unknown" else resolved_ip
        audit_context_token = set_audit_request_context(
            request_id=request_id,
            ip_address=ip_address,
        )

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            reset_audit_request_context(audit_context_token)
            structlog.contextvars.clear_contextvars()
