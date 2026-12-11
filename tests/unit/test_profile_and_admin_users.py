from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.exceptions import (
    AuthenticationException,
    AuthorizationException,
    ConflictException,
    ResourceNotFoundException,
)
from app.core.pii import hash_pii_identifier
from app.core.security import hash_password
from app.managers.auth_manager import AuthManager
from app.models.identity_model import LicenseVerificationStatus
from app.schemas.auth_schema import (
    ChangePasswordRequest,
    DrivingLicenseSubmitRequest,
    UserAdminResponse,
    UserProfileResponse,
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
) -> Mock:
    session = Mock()
    session.sync_session = SimpleNamespace(info={})
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(side_effect=scalar_results or [])
    session.scalars = AsyncMock(side_effect=[ResultRows(rows) for rows in row_results or []])
    session.execute = AsyncMock()
    session.delete = AsyncMock()
    session.add = Mock()
    session.flush = AsyncMock()
    return session


def make_redis() -> Mock:
    redis = Mock()
    redis.set = AsyncMock()
    redis.get = AsyncMock(return_value=None)
    redis.delete = AsyncMock()
    return redis


def test_profile_and_admin_responses_mask_driving_license_hash() -> None:
    user_id = uuid4()
    now = datetime.now(UTC)
    profile = UserProfileResponse(
        id=user_id,
        first_name="Maya",
        last_name="Rao",
        email="maya@yopmail.com",
        is_email_verified=True,
        phone="+919999999999",
        driving_license_number="a" * 64,
        driving_license_expiry=date.today() + timedelta(days=365),
        license_verification_status=LicenseVerificationStatus.PENDING,
        roles=["CUSTOMER"],
    )
    assert profile.model_dump()["driving_license_number"] == "••••"
    admin_view = UserAdminResponse(
        id=user_id,
        first_name="Maya",
        last_name="Rao",
        email="maya@yopmail.com",
        phone=None,
        is_email_verified=True,
        is_active=True,
        is_blocked=False,
        token_version=1,
        driving_license_number=None,
        driving_license_expiry=None,
        license_verification_status=LicenseVerificationStatus.UNVERIFIED,
        roles=["CUSTOMER"],
        created_at=now,
    )
    assert admin_view.model_dump()["driving_license_number"] is None


def test_driving_license_submit_normalizes_and_rejects_expired() -> None:
    req = DrivingLicenseSubmitRequest(
        license_number="  ka01-20260001  ",
        license_expiry_date=date.today() + timedelta(days=60),
    )
    assert req.license_number == "ka01-20260001"
    with pytest.raises(ValidationError, match="expired"):
        DrivingLicenseSubmitRequest(
            license_number="KA01-OLD",
            license_expiry_date=date.today() - timedelta(days=1),
        )


async def test_change_password_revokes_sessions_and_rotates_token_version() -> None:
    user = SimpleNamespace(
        id=uuid4(),
        password_hash=hash_password("OldSecretPassword123!"),
        is_active=True,
        is_blocked=False,
        token_version=2,
    )
    session = make_session(scalar_results=[user])
    redis = make_redis()
    manager = AuthManager(session, redis)

    await manager.change_password(
        user_id=user.id,
        data=ChangePasswordRequest(
            current_password="OldSecretPassword123!",
            new_password="BrandNewPassword123!",
        ),
    )
    assert user.token_version == 3
    session.execute.assert_awaited_once()
    redis.set.assert_awaited_once()


async def test_change_password_rejects_reuse_or_wrong_current_password() -> None:
    user = SimpleNamespace(
        id=uuid4(),
        password_hash=hash_password("OldSecretPassword123!"),
        is_active=True,
        is_blocked=False,
        token_version=1,
    )
    manager = AuthManager(make_session(scalar_results=[user]), make_redis())
    with pytest.raises(ConflictException):
        await manager.change_password(
            user_id=user.id,
            data=ChangePasswordRequest(
                current_password="OldSecretPassword123!",
                new_password="OldSecretPassword123!",
            ),
        )
    with pytest.raises(AuthenticationException):
        await manager.change_password(
            user_id=user.id,
            data=ChangePasswordRequest(
                current_password="WrongPassword123!",
                new_password="BrandNewPassword123!",
            ),
        )


async def test_submit_and_verify_driving_license_workflow() -> None:
    expiry = date.today() + timedelta(days=180)
    user = SimpleNamespace(
        id=uuid4(),
        first_name="Asha",
        last_name="Verma",
        email="asha@yopmail.com",
        phone=None,
        is_email_verified=True,
        is_active=True,
        is_blocked=False,
        token_version=1,
        driving_license_number=None,
        driving_license_expiry=None,
        license_verification_status=LicenseVerificationStatus.UNVERIFIED,
        created_at=datetime.now(UTC),
    )
    session = make_session(
        scalar_results=[user, user],
        row_results=[["CUSTOMER"], ["CUSTOMER"]],
    )
    manager = AuthManager(session, make_redis())

    profile = await manager.submit_driving_license(
        user_id=user.id,
        data=DrivingLicenseSubmitRequest(
            license_number="mh01-998877",
            license_expiry_date=expiry,
        ),
    )
    assert user.driving_license_number == hash_pii_identifier("mh01-998877")
    assert profile.model_dump()["driving_license_number"] == "••••"
    assert profile.license_verification_status == LicenseVerificationStatus.PENDING

    admin_view = await manager.verify_user_license(
        actor_id=uuid4(),
        target_id=user.id,
        verification_status=LicenseVerificationStatus.VERIFIED,
    )
    assert admin_view.license_verification_status == LicenseVerificationStatus.VERIFIED


async def test_verify_license_rejects_expired_and_role_update_blocks_non_superadmin() -> None:
    expired_user = SimpleNamespace(
        id=uuid4(),
        driving_license_number="hashed",
        driving_license_expiry=date.today() - timedelta(days=2),
        license_verification_status=LicenseVerificationStatus.PENDING,
    )
    manager = AuthManager(make_session(scalar_results=[expired_user]), make_redis())
    with pytest.raises(ConflictException, match="expired"):
        await manager.verify_user_license(
            actor_id=uuid4(),
            target_id=expired_user.id,
            verification_status=LicenseVerificationStatus.VERIFIED,
        )

    with pytest.raises(AuthorizationException, match="SUPER_ADMIN"):
        await manager.set_user_roles(
            actor_id=uuid4(),
            actor_permissions=frozenset({"users:manage"}),
            target_id=uuid4(),
            role_names=["SUPER_ADMIN"],
        )

    missing_role_user = SimpleNamespace(id=uuid4())
    role_manager = AuthManager(
        make_session(scalar_results=[missing_role_user], row_results=[[]]),
        make_redis(),
    )
    with pytest.raises(ResourceNotFoundException, match="Roles not found"):
        await role_manager.set_user_roles(
            actor_id=uuid4(),
            actor_permissions=frozenset({"*:*"}),
            target_id=missing_role_user.id,
            role_names=["NONEXISTENT_ROLE"],
        )
