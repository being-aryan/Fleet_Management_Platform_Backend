from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.exceptions import AuthenticationException
from app.core.security import hash_password
from app.main import app
from app.managers.auth_manager import AuthManager
from app.managers.otp_manager import OtpManager, hash_otp
from app.models.identity_model import OtpPurpose
from app.schemas.auth_schema import (
    LoginRequest,
    MfaChallengeResponse,
    Resend2FaRequest,
    TokenResponse,
    Verify2FaRequest,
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


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.counters: dict[str, int] = {}

    async def get(self, name: str) -> str | None:
        return self.data.get(name)

    async def set(self, name: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and name in self.data:
            return False
        self.data[name] = value
        return True

    async def delete(self, *names: str) -> int:
        deleted = 0
        for name in names:
            if name in self.data:
                del self.data[name]
                deleted += 1
        return deleted

    async def incr(self, name: str) -> int:
        self.counters[name] = self.counters.get(name, 0) + 1
        return self.counters[name]

    async def expire(self, name: str, time: int) -> bool:
        return True

    async def exists(self, name: str) -> int:
        return 1 if name in self.data else 0


def make_session(
    *,
    scalar_results: list[object] | None = None,
    row_results: list[list[object]] | None = None,
    get_result: object = None,
) -> Mock:
    session = Mock()
    session.sync_session = SimpleNamespace(info={})
    session.begin.return_value = AsyncTransaction()
    session.get = AsyncMock(return_value=get_result)
    session.scalar = AsyncMock(side_effect=scalar_results or [])
    session.scalars = AsyncMock(side_effect=[ResultRows(rows) for rows in row_results or []])
    session.execute = AsyncMock()
    session.add = Mock()
    session.delete = AsyncMock()
    session.flush = AsyncMock()
    return session


async def test_customer_login_issues_tokens_without_2fa() -> None:
    user = SimpleNamespace(
        id=uuid4(),
        first_name="Maya",
        last_name="Rao",
        email="maya@yopmail.com",
        password_hash=hash_password("CustomerSecret!123"),
        is_active=True,
        is_blocked=False,
        is_email_verified=True,
        token_version=1,
    )
    session = make_session(
        scalar_results=[user, user],
        row_results=[["CUSTOMER"]],
    )
    otp_manager = Mock()
    otp_manager.send_login_2fa_code = AsyncMock()
    manager = AuthManager(session, FakeRedis())

    result = await manager.login(
        LoginRequest(email="maya@yopmail.com", password="CustomerSecret!123"),
        ip_address="127.0.0.1",
        otp_manager=otp_manager,
    )
    assert isinstance(result, TokenResponse)
    assert result.user.email == "maya@yopmail.com"
    otp_manager.send_login_2fa_code.assert_not_awaited()


async def test_admin_and_superadmin_login_require_otp_then_verify_2fa() -> None:
    admin_user = SimpleNamespace(
        id=uuid4(),
        first_name="Root",
        last_name="Admin",
        email="root.admin@yopmail.com",
        password_hash=hash_password("SuperAdminSecret!123"),
        is_active=True,
        is_blocked=False,
        is_email_verified=True,
        token_version=1,
    )
    redis = FakeRedis()
    login_session = make_session(
        scalar_results=[admin_user],
        row_results=[["SUPER_ADMIN"]],
    )
    otp_manager = Mock()
    otp_manager.send_login_2fa_code = AsyncMock()
    otp_manager.verify_login_2fa_code = AsyncMock()

    challenge = await AuthManager(login_session, redis).login(
        LoginRequest(email="root.admin@yopmail.com", password="SuperAdminSecret!123"),
        ip_address="10.0.0.5",
        device_name="AdminBrowser",
        otp_manager=otp_manager,
    )
    assert isinstance(challenge, MfaChallengeResponse)
    assert challenge.mfa_required is True
    assert len(challenge.mfa_token) >= 20
    otp_manager.send_login_2fa_code.assert_awaited_once()
    login_session.add.assert_not_called()

    # Resend uses existing challenge
    await AuthManager(make_session(), redis).resend_2fa_code(
        data=Resend2FaRequest(mfa_token=challenge.mfa_token),
        otp_manager=otp_manager,
        ip_address="10.0.0.5",
    )
    assert otp_manager.send_login_2fa_code.await_count == 2

    # Wrong OTP keeps mfa_token valid for retry
    otp_manager.verify_login_2fa_code.side_effect = AuthenticationException(
        "Invalid or expired verification code"
    )
    with pytest.raises(AuthenticationException, match="Invalid or expired"):
        await AuthManager(make_session(), redis).verify_2fa_login(
            data=Verify2FaRequest(mfa_token=challenge.mfa_token, code="000000"),
            otp_manager=otp_manager,
        )

    # Valid OTP completes login and consumes mfa_token
    otp_manager.verify_login_2fa_code.side_effect = None
    verify_session = make_session(scalar_results=[admin_user])
    tokens = await AuthManager(verify_session, redis).verify_2fa_login(
        data=Verify2FaRequest(mfa_token=challenge.mfa_token, code="123456"),
        otp_manager=otp_manager,
    )
    assert isinstance(tokens, TokenResponse)
    assert tokens.user.email == "root.admin@yopmail.com"
    verify_session.add.assert_called_once()

    # Replaying consumed mfa_token fails
    with pytest.raises(AuthenticationException, match="2FA challenge"):
        await AuthManager(make_session(), redis).verify_2fa_login(
            data=Verify2FaRequest(mfa_token=challenge.mfa_token, code="123456"),
            otp_manager=otp_manager,
        )


async def test_otp_manager_sends_and_verifies_login_2fa_code() -> None:
    user = SimpleNamespace(
        id=uuid4(),
        email="sub.admin@yopmail.com",
        is_email_verified=True,
    )
    email_provider = Mock()
    email_provider.send_email = AsyncMock(return_value="msg-1")
    redis = FakeRedis()
    send_session = make_session(get_result=user)
    otp_manager = OtpManager(send_session, redis, email_provider)

    await otp_manager.send_login_2fa_code(user_id=user.id, email=user.email, ip_address="127.0.0.1")
    email_provider.send_email.assert_awaited_once()
    assert "Admin login verification code" in email_provider.send_email.call_args.kwargs["subject"]

    code = "654321"
    verification = SimpleNamespace(
        otp_hash=hash_otp(
            code,
            target=user.email,
            purpose=OtpPurpose.LOGIN_2FA,
            secret=otp_manager.settings.otp_hmac_secret,
        ),
        attempts=0,
        verified_at=None,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    verify_session = make_session(scalar_results=[user, verification])
    verify_manager = OtpManager(verify_session, redis, email_provider)

    with pytest.raises(AuthenticationException, match="Invalid or expired"):
        await verify_manager.verify_login_2fa_code(email=user.email, code="000000")
    assert verification.attempts == 1

    success_session = make_session(scalar_results=[user, verification])
    await OtpManager(success_session, redis, email_provider).verify_login_2fa_code(
        email=user.email, code=code
    )
    assert verification.verified_at is not None


def test_2fa_auth_routes_are_registered() -> None:
    paths = app.openapi()["paths"]
    assert "/api/v1/auth/login" in paths
    assert "/api/v1/auth/verify-2fa" in paths
    assert "/api/v1/auth/resend-2fa" in paths
