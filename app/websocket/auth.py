from typing import cast

from sqlalchemy import select
from starlette.websockets import WebSocket

from app.config import get_settings
from app.core.authorization import AuthenticatedPrincipal
from app.core.exceptions import AuthenticationException
from app.core.jwt import decode_token
from app.core.token_revocation import (
    RedisStore,
    is_token_revoked,
    require_matching_token_version,
)
from app.database.redis import redis_client
from app.database.session import SessionFactory
from app.models.identity_model import Permission, RolePermission, User, UserRole


def validate_websocket_origin(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    if origin is None:
        return
    settings = get_settings()
    allowed_origins = settings.cors_origins
    if allowed_origins:
        if origin not in allowed_origins:
            raise AuthenticationException("WebSocket origin is not allowed")
    elif getattr(settings, "environment", "local") != "local":
        raise AuthenticationException("WebSocket origin is not allowed")


def negotiated_websocket_subprotocol(websocket: WebSocket) -> str | None:
    subprotocols = cast(list[str], websocket.scope.get("subprotocols", []))
    if "vrp" in subprotocols:
        return "vrp"
    for protocol in subprotocols:
        if protocol.startswith("bearer."):
            return protocol
    return None


def websocket_bearer_token(websocket: WebSocket) -> str:
    authorization = websocket.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    subprotocols = cast(list[str], websocket.scope.get("subprotocols", []))
    for protocol in subprotocols:
        if protocol.startswith("bearer."):
            return protocol.removeprefix("bearer.")
    raise AuthenticationException("A bearer access token is required")


async def authenticate_websocket(token: str) -> AuthenticatedPrincipal:
    claims = decode_token(token, expected_type="access")
    redis = cast(RedisStore, redis_client)
    if await is_token_revoked(redis, token_id=claims.jti):
        raise AuthenticationException("Access token has been revoked")

    async def load_db_token_version() -> int | None:
        async with SessionFactory() as session:
            return await session.scalar(
                select(User.token_version).where(
                    User.id == claims.sub,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    User.is_blocked.is_(False),
                    User.is_email_verified.is_(True),
                )
            )

    await require_matching_token_version(
        redis,
        user_id=claims.sub,
        token_version=claims.token_version,
        fallback_version_loader=load_db_token_version,
    )
    async with SessionFactory() as session:
        user = await session.scalar(
            select(User).where(
                User.id == claims.sub,
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                User.is_blocked.is_(False),
                User.is_email_verified.is_(True),
            )
        )
        if user is None:
            raise AuthenticationException("This account cannot access the platform")
        permission_rows = await session.scalars(
            select(Permission.name)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .join(UserRole, UserRole.role_id == RolePermission.role_id)
            .where(UserRole.user_id == user.id)
        )
        return AuthenticatedPrincipal(
            user_id=user.id,
            permissions=frozenset(permission_rows.all()),
        )


def authorized_channels(principal: AuthenticatedPrincipal) -> list[str]:
    channels = [f"user:{principal.user_id}"]
    if "bookings:manage" in principal.permissions or "*:*" in principal.permissions:
        channels.append("admin:bookings")
    if "payments:manage" in principal.permissions or "*:*" in principal.permissions:
        channels.append("admin:payments")
    return channels
