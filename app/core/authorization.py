from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import set_audit_actor
from app.core.exceptions import AuthenticationException, AuthorizationException
from app.core.jwt import decode_token
from app.core.token_revocation import (
    RedisStore,
    is_token_revoked,
    require_matching_token_version,
)
from app.database.redis import redis_client
from app.database.session import get_db
from app.models.identity_model import Permission, Role, RolePermission, User, UserRole

bearer_scheme = HTTPBearer()
optional_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    user_id: UUID
    permissions: frozenset[str]
    roles: frozenset[str] = frozenset()


async def _resolve_principal(token: str, session: AsyncSession) -> AuthenticatedPrincipal:
    claims = decode_token(token, expected_type="access")
    redis = cast(RedisStore, redis_client)
    if await is_token_revoked(redis, token_id=claims.jti):
        raise AuthenticationException("Access token has been revoked")

    async def load_db_token_version() -> int | None:
        async with session.begin():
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
    async with session.begin():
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
        role_rows = await session.scalars(
            select(Role.name)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user.id)
        )
        permissions = frozenset(permission_rows.all())
        roles = frozenset(role_rows.all())
        user_id = user.id
    set_audit_actor(session, user_id)
    return AuthenticatedPrincipal(user_id=user_id, permissions=permissions, roles=roles)


async def get_current_principal(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> AuthenticatedPrincipal:
    return await _resolve_principal(credentials.credentials, session)


async def get_optional_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(optional_bearer_scheme)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> AuthenticatedPrincipal | None:
    if credentials is None:
        return None
    return await _resolve_principal(credentials.credentials, session)


def require_permission(
    permission: str,
) -> Callable[..., Awaitable[AuthenticatedPrincipal]]:
    async def dependency(
        principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    ) -> AuthenticatedPrincipal:
        if "*:*" not in principal.permissions and permission not in principal.permissions:
            raise AuthorizationException("You do not have permission to perform this action")
        return principal

    return dependency


def require_super_admin() -> Callable[..., Awaitable[AuthenticatedPrincipal]]:
    async def dependency(
        principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    ) -> AuthenticatedPrincipal:
        if "SUPER_ADMIN" not in principal.roles and "*:*" not in principal.permissions:
            raise AuthorizationException("Only super administrators can perform this action")
        return principal

    return dependency


def require_any_permission(principal: AuthenticatedPrincipal, *permissions: str) -> None:
    if "*:*" not in principal.permissions and not principal.permissions.intersection(permissions):
        raise AuthorizationException("You do not have permission to perform this action")
