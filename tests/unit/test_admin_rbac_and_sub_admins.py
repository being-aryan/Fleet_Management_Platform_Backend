from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.authorization import AuthenticatedPrincipal, require_super_admin
from app.core.exceptions import AuthorizationException, ConflictException, ResourceNotFoundException
from app.main import app
from app.managers.admin_rbac_manager import AdminRbacManager
from app.models.identity_model import LicenseVerificationStatus, Role, User
from app.schemas.admin_rbac_schema import (
    RoleCreateRequest,
    RoleUpdateRequest,
    SubAdminCreateRequest,
    SubAdminUpdateRequest,
)


class AsyncTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


class ResultRows:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def all(self) -> list[object]:
        return self.rows


def make_session(
    *,
    scalar_results: list[object] | None = None,
    row_results: list[list[object]] | None = None,
    exec_results: list[list[object]] | None = None,
) -> Mock:
    session = Mock()
    session.sync_session = SimpleNamespace(info={})
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(side_effect=scalar_results or [])
    session.scalars = AsyncMock(side_effect=[ResultRows(rows) for rows in row_results or []])
    execute_side_effect = [ResultRows(rows) for rows in exec_results or []]
    session.execute = AsyncMock(side_effect=execute_side_effect or [ResultRows([])])
    session.delete = AsyncMock()
    session.add = Mock()
    session.flush = AsyncMock()
    return session


def make_redis() -> Mock:
    redis = Mock()
    redis.set = AsyncMock()
    redis.get = AsyncMock(return_value=None)
    redis.exists = AsyncMock(return_value=0)
    return redis


async def test_require_super_admin_blocks_regular_admin_and_allows_super_admin() -> None:
    guard = require_super_admin()
    regular_admin = AuthenticatedPrincipal(
        user_id=uuid4(),
        permissions=frozenset({"users:manage", "bookings:manage"}),
        roles=frozenset({"ADMIN"}),
    )
    with pytest.raises(AuthorizationException, match="super administrators"):
        await guard(principal=regular_admin)

    super_admin = AuthenticatedPrincipal(
        user_id=uuid4(),
        permissions=frozenset({"admins:manage", "roles:manage"}),
        roles=frozenset({"SUPER_ADMIN"}),
    )
    assert await guard(principal=super_admin) == super_admin


def test_admin_rbac_schema_validations() -> None:
    role_req = RoleCreateRequest(
        name="  regional_manager ",
        description="  Branch ops  ",
        permissions=["Bookings:Read", "vehicles:manage"],
    )
    assert role_req.name == "REGIONAL_MANAGER"
    assert role_req.description == "Branch ops"
    assert role_req.permissions == ["bookings:read", "vehicles:manage"]

    for forbidden in ("*:*", "admins:manage", "roles:manage"):
        with pytest.raises(ValidationError, match="Restricted permission"):
            RoleCreateRequest(name="BAD_ROLE", permissions=[forbidden])

    with pytest.raises(ValidationError, match="cannot be managed via sub-admin"):
        SubAdminCreateRequest(
            first_name="Alex",
            last_name="Ops",
            email="alex.ops@yopmail.com",
            password="StrongPassword!123",
            roles=["SUPER_ADMIN"],
        )

    with pytest.raises(ValidationError, match="At least one field"):
        RoleUpdateRequest()

    with pytest.raises(ValidationError, match="cannot be null"):
        SubAdminUpdateRequest(roles=None)


async def test_create_update_and_delete_custom_role() -> None:
    perm = SimpleNamespace(id=uuid4(), name="vehicles:read")
    create_session = make_session(row_results=[[perm]])
    manager = AdminRbacManager(create_session, make_redis())

    created = await manager.create_role(
        actor_id=uuid4(),
        data=RoleCreateRequest(
            name="FLEET_AUDITOR",
            description="Read-only fleet",
            permissions=["vehicles:read"],
        ),
    )
    assert created.name == "FLEET_AUDITOR"
    assert created.is_system is False
    assert created.permissions == ["vehicles:read"]

    role_obj = Role(id=uuid4(), name="FLEET_AUDITOR", description="Old")
    affected_user = SimpleNamespace(id=uuid4(), token_version=2)
    old_link = SimpleNamespace(permission_id=perm.id)
    new_perm = SimpleNamespace(id=uuid4(), name="bookings:read")
    redis = make_redis()
    update_session = make_session(
        scalar_results=[role_obj],
        row_results=[
            [new_perm],
            [old_link],
            [affected_user.id],
            [affected_user],
        ],
        exec_results=[
            [],  # update UserSession
            [(role_obj.id, "bookings:read")],  # _get_permissions_for_roles
        ],
    )
    updated = await AdminRbacManager(update_session, redis).update_role(
        actor_id=uuid4(),
        role_id=role_obj.id,
        data=RoleUpdateRequest(permissions=["bookings:read"]),
    )
    assert updated.permissions == ["bookings:read"]
    assert affected_user.token_version == 3
    redis.set.assert_awaited_once()

    system_role = Role(id=uuid4(), name="ADMIN", description="System")
    with pytest.raises(ConflictException, match="System roles cannot be deleted"):
        await AdminRbacManager(
            make_session(scalar_results=[system_role]), make_redis()
        ).delete_role(actor_id=uuid4(), role_id=system_role.id)

    in_use_role = Role(id=uuid4(), name="CUSTOM_OPS", description="In use")
    with pytest.raises(ConflictException, match="assigned to active users"):
        await AdminRbacManager(
            make_session(scalar_results=[in_use_role, uuid4()]), make_redis()
        ).delete_role(actor_id=uuid4(), role_id=in_use_role.id)


async def test_create_update_and_delete_sub_admin() -> None:
    admin_role = SimpleNamespace(id=uuid4(), name="ADMIN")
    create_session = make_session(row_results=[[admin_role]])

    def capture_add(obj: object) -> None:
        if isinstance(obj, User):
            obj.id = uuid4()
            obj.token_version = 1
            obj.license_verification_status = LicenseVerificationStatus.UNVERIFIED
            obj.created_at = datetime.now(UTC)

    create_session.add.side_effect = capture_add
    created = await AdminRbacManager(create_session, make_redis()).create_sub_admin(
        actor_id=uuid4(),
        data=SubAdminCreateRequest(
            first_name="Priya",
            last_name="Sharma",
            email="priya.admin@yopmail.com",
            password="StrongSubAdminPass!123",
            roles=["admin"],
        ),
    )
    assert created.email == "priya.admin@yopmail.com"
    assert created.roles == ["ADMIN"]
    assert created.is_email_verified is True

    actor_id = uuid4()
    with pytest.raises(ConflictException, match="your own account"):
        await AdminRbacManager(make_session(), make_redis()).update_sub_admin(
            actor_id=actor_id,
            target_id=actor_id,
            data=SubAdminUpdateRequest(is_blocked=True),
        )

    super_target = SimpleNamespace(id=uuid4())
    with pytest.raises(ConflictException, match="Super administrator"):
        await AdminRbacManager(
            make_session(scalar_results=[super_target], row_results=[["SUPER_ADMIN"]]),
            make_redis(),
        ).delete_sub_admin(actor_id=actor_id, target_id=super_target.id)

    customer_target = SimpleNamespace(id=uuid4())
    with pytest.raises(ResourceNotFoundException, match="Sub-admin user"):
        await AdminRbacManager(
            make_session(scalar_results=[customer_target], row_results=[["CUSTOMER"]]),
            make_redis(),
        ).get_sub_admin(customer_target.id)

    sub_target = SimpleNamespace(
        id=uuid4(),
        is_active=True,
        deleted_at=None,
        token_version=4,
    )
    redis = make_redis()
    delete_session = make_session(
        scalar_results=[sub_target],
        row_results=[["ADMIN"]],
    )
    await AdminRbacManager(delete_session, redis).delete_sub_admin(
        actor_id=actor_id,
        target_id=sub_target.id,
    )
    assert sub_target.is_active is False
    assert sub_target.deleted_at is not None
    assert sub_target.token_version == 5
    redis.set.assert_awaited_once()


def test_admin_rbac_routes_are_registered_with_security() -> None:
    paths = app.openapi()["paths"]
    expected = {
        "/api/v1/admin/permissions": ("get",),
        "/api/v1/admin/roles": ("get", "post"),
        "/api/v1/admin/roles/{role_id}": ("get", "patch", "delete"),
        "/api/v1/admin/sub-admins": ("get", "post"),
        "/api/v1/admin/sub-admins/{user_id}": ("get", "patch", "delete"),
    }
    for path, methods in expected.items():
        assert path in paths
        for method in methods:
            assert paths[path][method]["security"]
    for list_path in (
        "/api/v1/admin/permissions",
        "/api/v1/admin/roles",
        "/api/v1/admin/sub-admins",
    ):
        params = {item["name"] for item in paths[list_path]["get"].get("parameters", [])}
        assert "search" in params
