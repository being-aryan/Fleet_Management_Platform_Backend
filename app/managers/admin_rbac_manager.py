from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import set_audit_actor
from app.core.exceptions import ConflictException, ResourceNotFoundException
from app.core.security import hash_password
from app.core.token_revocation import RedisStore, cache_token_version
from app.models.identity_model import (
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
    UserSession,
)
from app.schemas.admin_rbac_schema import (
    NON_SUBADMIN_ROLES,
    SYSTEM_ROLES,
    RoleCreateRequest,
    RoleDetailResponse,
    RoleUpdateRequest,
    SubAdminCreateRequest,
    SubAdminUpdateRequest,
)
from app.schemas.auth_schema import UserAdminResponse


class AdminRbacManager:
    def __init__(self, session: AsyncSession, redis: RedisStore) -> None:
        self.session = session
        self.redis = redis

    async def list_permissions(self, *, search: str | None = None) -> list[Permission]:
        conditions: list[ColumnElement[bool]] = []
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    Permission.name.ilike(pattern),
                    Permission.resource.ilike(pattern),
                    Permission.action.ilike(pattern),
                )
            )
        rows = await self.session.scalars(
            select(Permission).where(*conditions).order_by(Permission.name)
        )
        return list(rows.all())

    async def list_roles(self, *, search: str | None = None) -> list[RoleDetailResponse]:
        conditions: list[ColumnElement[bool]] = []
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(or_(Role.name.ilike(pattern), Role.description.ilike(pattern)))
        roles = list(
            (await self.session.scalars(select(Role).where(*conditions).order_by(Role.name))).all()
        )
        perms_by_role = await self._get_permissions_for_roles([role.id for role in roles])
        return [self._to_role_detail(role, perms_by_role.get(role.id, [])) for role in roles]

    async def get_role(self, role_id: UUID) -> RoleDetailResponse:
        role = await self.session.scalar(select(Role).where(Role.id == role_id))
        if role is None:
            raise ResourceNotFoundException("Role was not found")
        perms_by_role = await self._get_permissions_for_roles([role.id])
        return self._to_role_detail(role, perms_by_role.get(role.id, []))

    async def create_role(self, *, actor_id: UUID, data: RoleCreateRequest) -> RoleDetailResponse:
        set_audit_actor(self.session, actor_id)
        try:
            async with self.session.begin():
                permissions = await self._require_permissions(data.permissions)
                role = Role(id=uuid4(), name=data.name, description=data.description)
                self.session.add(role)
                await self.session.flush()
                for permission in permissions:
                    self.session.add(RolePermission(role_id=role.id, permission_id=permission.id))
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException(f"Role {data.name} already exists") from error
        return self._to_role_detail(role, sorted(data.permissions))

    async def update_role(
        self, *, actor_id: UUID, role_id: UUID, data: RoleUpdateRequest
    ) -> RoleDetailResponse:
        set_audit_actor(self.session, actor_id)
        users_to_cache: list[tuple[UUID, int]] = []
        async with self.session.begin():
            role = await self.session.scalar(
                select(Role).where(Role.id == role_id).with_for_update()
            )
            if role is None:
                raise ResourceNotFoundException("Role was not found")
            if role.name == "SUPER_ADMIN":
                raise ConflictException("SUPER_ADMIN role cannot be modified")
            if "description" in data.model_fields_set:
                role.description = data.description
            if data.permissions is not None:
                target_permissions = await self._require_permissions(data.permissions)
                target_ids = {item.id for item in target_permissions}
                existing = list(
                    (
                        await self.session.scalars(
                            select(RolePermission).where(RolePermission.role_id == role.id)
                        )
                    ).all()
                )
                if {item.permission_id for item in existing} != target_ids:
                    for link in existing:
                        if link.permission_id not in target_ids:
                            await self.session.delete(link)
                    existing_ids = {item.permission_id for item in existing}
                    for perm_id in target_ids:
                        if perm_id not in existing_ids:
                            self.session.add(RolePermission(role_id=role.id, permission_id=perm_id))
                    users_to_cache = await self._revoke_sessions_for_role(role.id)
            await self.session.flush()
        for uid, token_version in users_to_cache:
            await cache_token_version(self.redis, user_id=uid, token_version=token_version)
        perms_by_role = await self._get_permissions_for_roles([role.id])
        return self._to_role_detail(role, perms_by_role.get(role.id, []))

    async def delete_role(self, *, actor_id: UUID, role_id: UUID) -> None:
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            role = await self.session.scalar(
                select(Role).where(Role.id == role_id).with_for_update()
            )
            if role is None:
                raise ResourceNotFoundException("Role was not found")
            if role.name in SYSTEM_ROLES:
                raise ConflictException("System roles cannot be deleted")
            in_use = await self.session.scalar(
                select(UserRole.id)
                .join(User, User.id == UserRole.user_id)
                .where(UserRole.role_id == role.id, User.deleted_at.is_(None))
                .limit(1)
            )
            if in_use is not None:
                raise ConflictException("Cannot delete a role currently assigned to active users")
            await self.session.delete(role)

    async def list_sub_admins(
        self,
        *,
        role: str | None = None,
        search: str | None = None,
        is_active: bool | None = None,
        is_blocked: bool | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[UserAdminResponse], int]:
        has_staff_role = exists(
            select(UserRole.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(UserRole.user_id == User.id, Role.name.notin_(NON_SUBADMIN_ROLES))
        )
        has_super_admin_role = exists(
            select(UserRole.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(UserRole.user_id == User.id, Role.name == "SUPER_ADMIN")
        )
        conditions: list[ColumnElement[bool]] = [
            User.deleted_at.is_(None),
            has_staff_role,
            ~has_super_admin_role,
        ]
        if is_active is not None:
            conditions.append(User.is_active.is_(is_active))
        if is_blocked is not None:
            conditions.append(User.is_blocked.is_(is_blocked))
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    User.first_name.ilike(pattern),
                    User.last_name.ilike(pattern),
                    User.email.ilike(pattern),
                )
            )
        if role and role.strip():
            role_name = role.strip().upper()
            conditions.append(
                exists(
                    select(UserRole.id)
                    .join(Role, Role.id == UserRole.role_id)
                    .where(UserRole.user_id == User.id, Role.name == role_name)
                )
            )
        total = int(await self.session.scalar(select(func.count(User.id)).where(*conditions)) or 0)
        users = list(
            (
                await self.session.scalars(
                    select(User)
                    .where(*conditions)
                    .order_by(User.created_at.desc(), User.id)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).all()
        )
        roles_by_user = await self._get_roles_for_users([user.id for user in users])
        return [
            self._to_admin_response(user, roles_by_user.get(user.id, [])) for user in users
        ], total

    async def get_sub_admin(self, user_id: UUID) -> UserAdminResponse:
        user = await self.session.scalar(
            select(User).where(User.id == user_id, User.deleted_at.is_(None))
        )
        if user is None:
            raise ResourceNotFoundException("Sub-admin user was not found")
        roles = await self._get_user_role_names(user.id)
        self._assert_sub_admin_roles(roles)
        return self._to_admin_response(user, roles)

    async def create_sub_admin(
        self, *, actor_id: UUID, data: SubAdminCreateRequest
    ) -> UserAdminResponse:
        set_audit_actor(self.session, actor_id)
        try:
            async with self.session.begin():
                roles = await self._require_roles(data.roles)
                user = User(
                    id=uuid4(),
                    first_name=data.first_name,
                    last_name=data.last_name,
                    email=data.email,
                    phone=data.phone,
                    password_hash=hash_password(data.password),
                    is_active=data.is_active,
                    is_blocked=False,
                    is_email_verified=data.is_email_verified,
                    token_version=1,
                )
                self.session.add(user)
                await self.session.flush()
                for role in roles:
                    self.session.add(UserRole(user_id=user.id, role_id=role.id))
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("An account with this email or phone already exists") from error
        return self._to_admin_response(user, sorted(data.roles))

    async def update_sub_admin(
        self, *, actor_id: UUID, target_id: UUID, data: SubAdminUpdateRequest
    ) -> UserAdminResponse:
        if target_id == actor_id:
            raise ConflictException("You cannot modify your own account via sub-admin endpoints")
        set_audit_actor(self.session, actor_id)
        new_token_version: int | None = None
        try:
            async with self.session.begin():
                user = await self.session.scalar(
                    select(User)
                    .where(User.id == target_id, User.deleted_at.is_(None))
                    .with_for_update()
                )
                if user is None:
                    raise ResourceNotFoundException("Sub-admin user was not found")
                current_roles = await self._get_user_role_names(user.id)
                self._assert_sub_admin_roles(current_roles)
                must_revoke_sessions = False
                if "first_name" in data.model_fields_set and data.first_name is not None:
                    user.first_name = data.first_name
                if "last_name" in data.model_fields_set and data.last_name is not None:
                    user.last_name = data.last_name
                if "phone" in data.model_fields_set:
                    user.phone = data.phone
                if data.password is not None:
                    user.password_hash = hash_password(data.password)
                    must_revoke_sessions = True
                if data.is_active is not None and data.is_active != user.is_active:
                    user.is_active = data.is_active
                    if not data.is_active:
                        must_revoke_sessions = True
                if data.is_blocked is not None and data.is_blocked != user.is_blocked:
                    user.is_blocked = data.is_blocked
                    if data.is_blocked:
                        must_revoke_sessions = True
                final_roles = current_roles
                if data.roles is not None:
                    target_roles = await self._require_roles(data.roles)
                    target_ids = {role.id for role in target_roles}
                    existing_links = list(
                        (
                            await self.session.scalars(
                                select(UserRole).where(UserRole.user_id == user.id)
                            )
                        ).all()
                    )
                    if {link.role_id for link in existing_links} != target_ids:
                        for link in existing_links:
                            if link.role_id not in target_ids:
                                await self.session.delete(link)
                        existing_ids = {link.role_id for link in existing_links}
                        for role_id in target_ids:
                            if role_id not in existing_ids:
                                self.session.add(UserRole(user_id=user.id, role_id=role_id))
                        must_revoke_sessions = True
                    final_roles = sorted(data.roles)
                if must_revoke_sessions:
                    user.token_version += 1
                    new_token_version = user.token_version
                    await self.session.execute(
                        update(UserSession)
                        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                        .values(revoked_at=datetime.now(UTC))
                    )
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("Phone number is already in use") from error
        if new_token_version is not None:
            await cache_token_version(self.redis, user_id=user.id, token_version=new_token_version)
        return self._to_admin_response(user, final_roles)

    async def delete_sub_admin(self, *, actor_id: UUID, target_id: UUID) -> None:
        if target_id == actor_id:
            raise ConflictException("You cannot delete your own account via sub-admin endpoints")
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            user = await self.session.scalar(
                select(User)
                .where(User.id == target_id, User.deleted_at.is_(None))
                .with_for_update()
            )
            if user is None:
                raise ResourceNotFoundException("Sub-admin user was not found")
            current_roles = await self._get_user_role_names(user.id)
            self._assert_sub_admin_roles(current_roles)
            now = datetime.now(UTC)
            user.deleted_at = now
            user.is_active = False
            user.token_version += 1
            new_token_version = user.token_version
            await self.session.execute(
                update(UserSession)
                .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            await self.session.flush()
        await cache_token_version(self.redis, user_id=target_id, token_version=new_token_version)

    async def _require_permissions(self, names: list[str]) -> list[Permission]:
        rows = list(
            (await self.session.scalars(select(Permission).where(Permission.name.in_(names)))).all()
        )
        found = {item.name for item in rows}
        missing = [name for name in names if name not in found]
        if missing:
            raise ResourceNotFoundException(f"Permissions not found: {', '.join(missing)}")
        return rows

    async def _require_roles(self, names: list[str]) -> list[Role]:
        rows = list((await self.session.scalars(select(Role).where(Role.name.in_(names)))).all())
        found = {item.name for item in rows}
        missing = [name for name in names if name not in found]
        if missing:
            raise ResourceNotFoundException(f"Roles not found: {', '.join(missing)}")
        return rows

    async def _revoke_sessions_for_role(self, role_id: UUID) -> list[tuple[UUID, int]]:
        user_ids = list(
            (
                await self.session.scalars(
                    select(UserRole.user_id).where(UserRole.role_id == role_id)
                )
            ).all()
        )
        if not user_ids:
            return []
        users = list(
            (
                await self.session.scalars(
                    select(User)
                    .where(User.id.in_(user_ids), User.deleted_at.is_(None))
                    .with_for_update()
                )
            ).all()
        )
        if not users:
            return []
        now = datetime.now(UTC)
        updates: list[tuple[UUID, int]] = []
        active_ids: list[UUID] = []
        for user in users:
            user.token_version += 1
            updates.append((user.id, user.token_version))
            active_ids.append(user.id)
        await self.session.execute(
            update(UserSession)
            .where(UserSession.user_id.in_(active_ids), UserSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        return updates

    async def _get_permissions_for_roles(self, role_ids: list[UUID]) -> dict[UUID, list[str]]:
        if not role_ids:
            return {}
        rows = await self.session.execute(
            select(RolePermission.role_id, Permission.name)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(RolePermission.role_id.in_(role_ids))
            .order_by(Permission.name)
        )
        mapping: dict[UUID, list[str]] = {}
        for role_id, perm_name in rows.all():
            mapping.setdefault(role_id, []).append(perm_name)
        return mapping

    async def _get_user_role_names(self, user_id: UUID) -> list[str]:
        rows = await self.session.scalars(
            select(Role.name)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id)
            .order_by(Role.name)
        )
        return list(rows.all())

    async def _get_roles_for_users(self, user_ids: list[UUID]) -> dict[UUID, list[str]]:
        if not user_ids:
            return {}
        rows = await self.session.execute(
            select(UserRole.user_id, Role.name)
            .join(Role, Role.id == UserRole.role_id)
            .where(UserRole.user_id.in_(user_ids))
            .order_by(Role.name)
        )
        mapping: dict[UUID, list[str]] = {}
        for uid, role_name in rows.all():
            mapping.setdefault(uid, []).append(role_name)
        return mapping

    @staticmethod
    def _assert_sub_admin_roles(roles: list[str]) -> None:
        if "SUPER_ADMIN" in roles:
            raise ConflictException(
                "Super administrator accounts cannot be managed through sub-admin endpoints"
            )
        if not any(role not in NON_SUBADMIN_ROLES for role in roles):
            raise ResourceNotFoundException("Sub-admin user was not found")

    @staticmethod
    def _to_role_detail(role: Role, permissions: list[str]) -> RoleDetailResponse:
        return RoleDetailResponse(
            id=role.id,
            name=role.name,
            description=role.description,
            is_system=role.name in SYSTEM_ROLES,
            permissions=permissions,
        )

    @staticmethod
    def _to_admin_response(user: User, roles: list[str]) -> UserAdminResponse:
        return UserAdminResponse(
            id=user.id,
            first_name=user.first_name,
            last_name=user.last_name,
            email=user.email,
            is_email_verified=user.is_email_verified,
            phone=user.phone,
            driving_license_number=user.driving_license_number,
            driving_license_expiry=user.driving_license_expiry,
            license_verification_status=user.license_verification_status,
            roles=roles,
            is_active=user.is_active,
            is_blocked=user.is_blocked,
            token_version=user.token_version,
            created_at=user.created_at,
        )
