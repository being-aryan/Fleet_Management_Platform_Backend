from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, require_super_admin
from app.core.token_revocation import RedisStore
from app.database.redis import redis_client
from app.database.session import get_db
from app.managers.admin_rbac_manager import AdminRbacManager
from app.schemas.admin_rbac_schema import (
    PermissionResponse,
    RoleCreateRequest,
    RoleDetailResponse,
    RoleUpdateRequest,
    SubAdminCreateRequest,
    SubAdminUpdateRequest,
)
from app.schemas.auth_schema import UserAdminPage, UserAdminResponse

router = APIRouter(prefix="/admin", tags=["super admin rbac"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
SuperAdminPrincipal = Annotated[AuthenticatedPrincipal, Depends(require_super_admin())]


def _manager(session: AsyncSession) -> AdminRbacManager:
    return AdminRbacManager(session, cast(RedisStore, redis_client))


@router.get("/permissions", response_model=list[PermissionResponse])
async def list_permissions(
    session: DatabaseSession,
    _: SuperAdminPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
) -> list[PermissionResponse]:
    rows = await _manager(session).list_permissions(search=search)
    return [PermissionResponse.model_validate(item) for item in rows]


@router.get("/roles", response_model=list[RoleDetailResponse])
async def list_roles(
    session: DatabaseSession,
    _: SuperAdminPrincipal,
    search: Annotated[str | None, Query(max_length=120)] = None,
) -> list[RoleDetailResponse]:
    return await _manager(session).list_roles(search=search)


@router.get("/roles/{role_id}", response_model=RoleDetailResponse)
async def get_role(
    role_id: UUID,
    session: DatabaseSession,
    _: SuperAdminPrincipal,
) -> RoleDetailResponse:
    return await _manager(session).get_role(role_id)


@router.post("/roles", response_model=RoleDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_role(
    data: RoleCreateRequest,
    session: DatabaseSession,
    principal: SuperAdminPrincipal,
) -> RoleDetailResponse:
    return await _manager(session).create_role(actor_id=principal.user_id, data=data)


@router.patch("/roles/{role_id}", response_model=RoleDetailResponse)
async def update_role(
    role_id: UUID,
    data: RoleUpdateRequest,
    session: DatabaseSession,
    principal: SuperAdminPrincipal,
) -> RoleDetailResponse:
    return await _manager(session).update_role(
        actor_id=principal.user_id, role_id=role_id, data=data
    )


@router.delete("/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(
    role_id: UUID,
    session: DatabaseSession,
    principal: SuperAdminPrincipal,
) -> Response:
    await _manager(session).delete_role(actor_id=principal.user_id, role_id=role_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sub-admins", response_model=UserAdminPage)
async def list_sub_admins(
    session: DatabaseSession,
    _: SuperAdminPrincipal,
    role: Annotated[str | None, Query(max_length=80)] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    is_active: bool | None = None,
    is_blocked: bool | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> UserAdminPage:
    items, total = await _manager(session).list_sub_admins(
        role=role,
        search=search,
        is_active=is_active,
        is_blocked=is_blocked,
        page=page,
        page_size=page_size,
    )
    return UserAdminPage(items=items, total=total, page=page, page_size=page_size)


@router.post("/sub-admins", response_model=UserAdminResponse, status_code=status.HTTP_201_CREATED)
async def create_sub_admin(
    data: SubAdminCreateRequest,
    session: DatabaseSession,
    principal: SuperAdminPrincipal,
) -> UserAdminResponse:
    return await _manager(session).create_sub_admin(actor_id=principal.user_id, data=data)


@router.get("/sub-admins/{user_id}", response_model=UserAdminResponse)
async def get_sub_admin(
    user_id: UUID,
    session: DatabaseSession,
    _: SuperAdminPrincipal,
) -> UserAdminResponse:
    return await _manager(session).get_sub_admin(user_id)


@router.patch("/sub-admins/{user_id}", response_model=UserAdminResponse)
async def update_sub_admin(
    user_id: UUID,
    data: SubAdminUpdateRequest,
    session: DatabaseSession,
    principal: SuperAdminPrincipal,
) -> UserAdminResponse:
    return await _manager(session).update_sub_admin(
        actor_id=principal.user_id, target_id=user_id, data=data
    )


@router.delete("/sub-admins/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_sub_admin(
    user_id: UUID,
    session: DatabaseSession,
    principal: SuperAdminPrincipal,
) -> Response:
    await _manager(session).delete_sub_admin(actor_id=principal.user_id, target_id=user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
