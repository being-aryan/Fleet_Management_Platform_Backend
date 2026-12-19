from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, get_current_principal, require_permission
from app.core.exceptions import AuthorizationException
from app.database.redis import redis_client
from app.database.session import get_db
from app.managers.auth_manager import AuthManager, AuthRateLimitRedis
from app.models.identity_model import LicenseVerificationStatus
from app.schemas.auth_schema import (
    CustomerLicenseVerificationUpdate,
    UserAdminPage,
    UserAdminResponse,
    UserBlockRequest,
    UserRolesUpdateRequest,
    UserStatusResponse,
)

router = APIRouter(prefix="/users", tags=["users"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]


def _require_user_read(principal: AuthenticatedPrincipal) -> None:
    if "*:*" not in principal.permissions and not principal.permissions.intersection(
        {"users:read", "users:manage"}
    ):
        raise AuthorizationException("You do not have permission to read users")


@router.get("", response_model=UserAdminPage)
async def list_users(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    role: Annotated[str | None, Query(max_length=80)] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    is_blocked: bool | None = None,
    license_verification_status: LicenseVerificationStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> UserAdminPage:
    _require_user_read(principal)
    manager = AuthManager(session, cast(AuthRateLimitRedis, redis_client))
    items, total = await manager.list_users(
        role=role,
        search=search,
        is_blocked=is_blocked,
        license_verification_status=license_verification_status,
        page=page,
        page_size=page_size,
    )
    return UserAdminPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/{user_id}", response_model=UserAdminResponse)
async def get_user_detail(
    user_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> UserAdminResponse:
    _require_user_read(principal)
    manager = AuthManager(session, cast(AuthRateLimitRedis, redis_client))
    return await manager.get_user_admin_detail(user_id)


@router.patch(
    "/{user_id}/status",
    response_model=UserStatusResponse,
    dependencies=[Depends(require_permission("users:manage"))],
)
async def update_user_status(
    user_id: UUID,
    data: UserBlockRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> UserStatusResponse:
    manager = AuthManager(session, cast(AuthRateLimitRedis, redis_client))
    user = await manager.set_user_blocked(
        actor_id=principal.user_id,
        actor_permissions=principal.permissions,
        actor_roles=principal.roles,
        target_id=user_id,
        is_blocked=data.is_blocked,
    )
    return UserStatusResponse(
        id=user.id,
        is_blocked=user.is_blocked,
        token_version=user.token_version,
    )


@router.patch(
    "/{user_id}/license-verification",
    response_model=UserAdminResponse,
    dependencies=[Depends(require_permission("users:manage"))],
)
async def verify_customer_license(
    user_id: UUID,
    data: CustomerLicenseVerificationUpdate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> UserAdminResponse:
    manager = AuthManager(session, cast(AuthRateLimitRedis, redis_client))
    return await manager.verify_user_license(
        actor_id=principal.user_id,
        target_id=user_id,
        verification_status=data.verification_status,
    )


@router.put(
    "/{user_id}/roles",
    response_model=UserAdminResponse,
    dependencies=[Depends(require_permission("users:manage"))],
)
async def replace_user_roles(
    user_id: UUID,
    data: UserRolesUpdateRequest,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> UserAdminResponse:
    manager = AuthManager(session, cast(AuthRateLimitRedis, redis_client))
    return await manager.set_user_roles(
        actor_id=principal.user_id,
        actor_permissions=principal.permissions,
        actor_roles=principal.roles,
        target_id=user_id,
        role_names=data.roles,
    )
