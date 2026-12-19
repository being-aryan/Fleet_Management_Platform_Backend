import asyncio

from sqlalchemy import select

from app.database.session import SessionFactory
from app.models.identity_model import Permission, Role, RolePermission

ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "SUPER_ADMIN": ("*:*", "admins:manage", "roles:manage"),
    "ADMIN": (
        "audit:read",
        "bookings:manage",
        "branches:manage",
        "content:manage",
        "dashboard:read",
        "drivers:manage",
        "inspections:manage",
        "invoices:manage",
        "maintenance:manage",
        "payments:manage",
        "reviews:moderate",
        "subscriptions:manage",
        "support:manage",
        "users:manage",
        "vehicles:manage",
    ),
    "FLEET_MANAGER": (
        "branches:read",
        "dashboard:read",
        "drivers:manage",
        "maintenance:manage",
        "vehicles:manage",
    ),
    "CUSTOMER_SUPPORT": ("bookings:read", "users:read", "reviews:read", "support:manage"),
    "OPERATIONS_STAFF": (
        "bookings:manage",
        "drivers:read",
        "inspections:manage",
        "vehicles:read",
    ),
    "DRIVER": ("bookings:read_assigned", "inspections:create_assigned"),
    "CUSTOMER": (
        "bookings:create",
        "bookings:read_own",
        "bookings:update_own",
        "payments:create_own",
        "payments:read_own",
        "reviews:create_own",
        "support:create_own",
        "support:read_own",
        "invoices:read_own",
        "users:read_own",
        "users:update_own",
        "vehicles:read",
    ),
}


def permission_parts(permission_name: str) -> tuple[str, str]:
    resource, action = permission_name.split(":", maxsplit=1)
    return resource, action


async def seed_rbac() -> None:
    names = sorted({name for names in ROLE_PERMISSIONS.values() for name in names if name != "*:*"})
    async with SessionFactory() as session, session.begin():
        existing_roles = {
            role.name: role
            for role in (
                await session.scalars(select(Role).where(Role.name.in_(ROLE_PERMISSIONS)))
            ).all()
        }
        for role_name in ROLE_PERMISSIONS:
            if role_name not in existing_roles:
                role = Role(
                    name=role_name, description=f"{role_name.replace('_', ' ').title()} role"
                )
                session.add(role)
                existing_roles[role_name] = role

        existing_permissions = {
            permission.name: permission
            for permission in (
                await session.scalars(select(Permission).where(Permission.name.in_(names)))
            ).all()
        }
        for name in names:
            if name not in existing_permissions:
                resource, action = permission_parts(name)
                permission = Permission(name=name, resource=resource, action=action)
                session.add(permission)
                existing_permissions[name] = permission

        await session.flush()
        for role_name, permissions in ROLE_PERMISSIONS.items():
            role = existing_roles[role_name]
            linked_permission_ids = set(
                (
                    await session.scalars(
                        select(RolePermission.permission_id).where(
                            RolePermission.role_id == role.id
                        )
                    )
                ).all()
            )
            for permission_name in permissions:
                if permission_name == "*:*":
                    permission_ids = [permission.id for permission in existing_permissions.values()]
                else:
                    permission_ids = [existing_permissions[permission_name].id]
                for permission_id in permission_ids:
                    if permission_id not in linked_permission_ids:
                        session.add(RolePermission(role_id=role.id, permission_id=permission_id))
                        linked_permission_ids.add(permission_id)


async def main() -> None:
    await seed_rbac()


if __name__ == "__main__":
    asyncio.run(main())
