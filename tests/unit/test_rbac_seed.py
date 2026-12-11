from scripts.seed_rbac import ROLE_PERMISSIONS, permission_parts


def test_all_initial_roles_are_defined() -> None:
    assert set(ROLE_PERMISSIONS) == {
        "SUPER_ADMIN",
        "ADMIN",
        "FLEET_MANAGER",
        "CUSTOMER_SUPPORT",
        "OPERATIONS_STAFF",
        "DRIVER",
        "CUSTOMER",
    }


def test_permissions_use_resource_action_names() -> None:
    for permissions in ROLE_PERMISSIONS.values():
        for permission_name in permissions:
            if permission_name != "*:*":
                resource, action = permission_parts(permission_name)
                assert resource
                assert action


def test_permission_parts_splits_only_once() -> None:
    assert permission_parts("bookings:read_assigned") == ("bookings", "read_assigned")


def test_invoice_permissions_are_limited_to_customers_and_admins() -> None:
    assert "invoices:manage" in ROLE_PERMISSIONS["ADMIN"]
    assert "invoices:read_own" in ROLE_PERMISSIONS["CUSTOMER"]
    assert all(
        "invoices:manage" not in permissions
        for role, permissions in ROLE_PERMISSIONS.items()
        if role not in {"ADMIN", "SUPER_ADMIN"}
    )


def test_dashboard_read_permission_is_available_to_admin_and_fleet_manager() -> None:
    assert "dashboard:read" in ROLE_PERMISSIONS["ADMIN"]
    assert "dashboard:read" in ROLE_PERMISSIONS["FLEET_MANAGER"]
    assert all(
        "dashboard:read" not in permissions
        for role, permissions in ROLE_PERMISSIONS.items()
        if role not in {"ADMIN", "FLEET_MANAGER", "SUPER_ADMIN"}
    )


def test_super_admin_exclusive_permissions_are_isolated() -> None:
    assert "admins:manage" in ROLE_PERMISSIONS["SUPER_ADMIN"]
    assert "roles:manage" in ROLE_PERMISSIONS["SUPER_ADMIN"]
    for role, permissions in ROLE_PERMISSIONS.items():
        if role != "SUPER_ADMIN":
            assert "admins:manage" not in permissions
            assert "roles:manage" not in permissions
