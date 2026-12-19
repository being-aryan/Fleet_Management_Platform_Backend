import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Protocol
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.audit import set_audit_actor
from app.core.exceptions import (
    AuthenticationException,
    ExternalServiceException,
    RateLimitException,
    ResourceNotFoundException,
)
from app.core.pii import hash_pii_identifier
from app.core.security import hash_password
from app.core.token_revocation import RedisStore, cache_token_version
from app.integrations.email.base import EmailProvider
from app.models.identity_model import OtpChannel, OtpPurpose, OtpVerification, User, UserSession


class OtpRedisStore(RedisStore, Protocol):
    async def set(
        self, name: str, value: str, ex: int | None = None, nx: bool = False
    ) -> object: ...

    async def incr(self, name: str) -> int: ...

    async def expire(self, name: str, time: int) -> bool: ...


def generate_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp(code: str, *, target: str, purpose: OtpPurpose, secret: str) -> str:
    message = f"{purpose.value}:{target.casefold()}:{code}".encode()
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def rate_limit_key(target: str, purpose: OtpPurpose) -> str:
    target_digest = hash_pii_identifier(target)
    return f"otp:cooldown:{purpose.value}:{target_digest}"


def ip_rate_limit_key(ip_address: str, purpose: OtpPurpose) -> str:
    ip_digest = hash_pii_identifier(ip_address)
    return f"otp:ip:{purpose.value}:{ip_digest}"


class OtpManager:
    def __init__(
        self, session: AsyncSession, redis: OtpRedisStore, email_provider: EmailProvider
    ) -> None:
        self.session = session
        self.redis = redis
        self.email_provider = email_provider
        self.settings = get_settings()

    async def send_verification_code(self, *, user_id: UUID, email: str, ip_address: str) -> None:
        await self._send_code(
            user_id=user_id,
            email=email,
            ip_address=ip_address,
            purpose=OtpPurpose.EMAIL_VERIFICATION,
        )

    async def send_login_2fa_code(self, *, user_id: UUID, email: str, ip_address: str) -> None:
        await self._send_code(
            user_id=user_id,
            email=email,
            ip_address=ip_address,
            purpose=OtpPurpose.LOGIN_2FA,
        )

    async def verify_login_2fa_code(self, *, email: str, code: str) -> None:
        invalid_code = False
        async with self.session.begin():
            user, verification = await self._find_verification(
                email=email, code=code, purpose=OtpPurpose.LOGIN_2FA
            )
            set_audit_actor(self.session, user.id)
            if not hmac.compare_digest(
                verification.otp_hash, self._hash(code, email, OtpPurpose.LOGIN_2FA)
            ):
                verification.attempts += 1
                invalid_code = True
            else:
                verification.verified_at = datetime.now(UTC)
        if invalid_code:
            raise AuthenticationException("Invalid or expired verification code")

    async def resend_verification_code(self, *, email: str, ip_address: str) -> None:
        normalized_email = email.casefold()
        async with self.session.begin():
            user = await self.session.scalar(
                select(User).where(
                    User.email == normalized_email,
                    User.deleted_at.is_(None),
                    User.is_email_verified.is_(False),
                )
            )
            user_id = user.id if user is not None else None
        if user_id is not None:
            await self.send_verification_code(
                user_id=user_id, email=normalized_email, ip_address=ip_address
            )

    async def verify_email(self, *, email: str, code: str) -> None:
        invalid_code = False
        async with self.session.begin():
            user, verification = await self._find_verification(
                email=email, code=code, purpose=OtpPurpose.EMAIL_VERIFICATION
            )
            set_audit_actor(self.session, user.id)
            if not hmac.compare_digest(
                verification.otp_hash, self._hash(code, email, OtpPurpose.EMAIL_VERIFICATION)
            ):
                verification.attempts += 1
                invalid_code = True
            else:
                verification.verified_at = datetime.now(UTC)
                user.is_email_verified = True
        if invalid_code:
            raise AuthenticationException("Invalid or expired verification code")

    async def request_password_reset(self, *, email: str, ip_address: str) -> None:
        normalized_email = email.casefold()
        async with self.session.begin():
            user = await self.session.scalar(
                select(User).where(
                    User.email == normalized_email,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    User.is_blocked.is_(False),
                    User.is_email_verified.is_(True),
                )
            )
            user_id = user.id if user is not None else None
        if user_id is not None:
            await self._send_code(
                user_id=user_id,
                email=normalized_email,
                ip_address=ip_address,
                purpose=OtpPurpose.PASSWORD_RESET,
            )

    async def reset_password(self, *, email: str, code: str, new_password: str) -> None:
        password_hash = hash_password(new_password)
        invalid_code = False
        new_token_version: int | None = None
        user_id: UUID | None = None
        async with self.session.begin():
            user, verification = await self._find_verification(
                email=email, code=code, purpose=OtpPurpose.PASSWORD_RESET
            )
            set_audit_actor(self.session, user.id)
            if not hmac.compare_digest(
                verification.otp_hash, self._hash(code, email, OtpPurpose.PASSWORD_RESET)
            ):
                verification.attempts += 1
                invalid_code = True
            else:
                verification.verified_at = datetime.now(UTC)
                user.password_hash = password_hash
                user.token_version += 1
                new_token_version = user.token_version
                user_id = user.id
                await self.session.execute(
                    update(UserSession)
                    .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                    .values(revoked_at=datetime.now(UTC))
                )
        if invalid_code:
            raise AuthenticationException("Invalid or expired verification code")
        if user_id is not None and new_token_version is not None:
            await cache_token_version(self.redis, user_id=user_id, token_version=new_token_version)

    async def _send_code(
        self, *, user_id: UUID, email: str, ip_address: str, purpose: OtpPurpose
    ) -> None:
        await self._enforce_rate_limits(email, ip_address, purpose)
        code = generate_otp()
        async with self.session.begin():
            user = await self.session.get(User, user_id)
            if user is None or user.email != email:
                raise ResourceNotFoundException("User was not found")
            set_audit_actor(self.session, user_id)
            if purpose == OtpPurpose.EMAIL_VERIFICATION and user.is_email_verified:
                return
            now = datetime.now(UTC)
            await self.session.execute(
                update(OtpVerification)
                .where(
                    OtpVerification.user_id == user_id,
                    OtpVerification.purpose == purpose,
                    OtpVerification.verified_at.is_(None),
                    OtpVerification.expires_at > now,
                )
                .values(expires_at=now)
            )
            verification = OtpVerification(
                user_id=user_id,
                channel=OtpChannel.EMAIL,
                target=email,
                purpose=purpose,
                otp_hash=self._hash(code, email, purpose),
                attempts=0,
                expires_at=now + timedelta(minutes=self.settings.otp_ttl_minutes),
            )
            self.session.add(verification)
        try:
            if purpose == OtpPurpose.LOGIN_2FA:
                await self.email_provider.send_email(
                    recipient=email,
                    subject="Admin login verification code",
                    text_body=(
                        f"Your 2FA login verification code is {code}. "
                        f"It expires in {self.settings.otp_ttl_minutes} minutes."
                    ),
                    html_body=self._render_login_2fa_html(
                        code=code, expires_in_minutes=self.settings.otp_ttl_minutes
                    ),
                )
            else:
                await self.email_provider.send_verification_code(
                    recipient=email,
                    code=code,
                    expires_in_minutes=self.settings.otp_ttl_minutes,
                )
        except ExternalServiceException:
            async with self.session.begin():
                await self.session.delete(verification)
            raise

    @staticmethod
    def _render_login_2fa_html(*, code: str, expires_in_minutes: int) -> str:
        template_path = (
            Path(__file__).resolve().parents[1] / "templates" / "emails" / "login_2fa.html"
        )
        if template_path.is_file():
            raw = template_path.read_text(encoding="utf-8")
            return raw.replace("{{ code }}", escape(code)).replace(
                "{{ expires_in_minutes }}", str(expires_in_minutes)
            )
        return (
            "<p>Your admin 2FA verification code is "
            f"<strong>{escape(code)}</strong>. "
            f"It expires in {expires_in_minutes} minutes.</p>"
        )

    async def _find_verification(
        self, *, email: str, code: str, purpose: OtpPurpose
    ) -> tuple[User, OtpVerification]:
        user = await self.session.scalar(
            select(User)
            .where(User.email == email.casefold(), User.deleted_at.is_(None))
            .with_for_update()
        )
        if user is None:
            raise AuthenticationException("Invalid or expired verification code")
        if purpose == OtpPurpose.PASSWORD_RESET and (
            not user.is_active or user.is_blocked or not user.is_email_verified
        ):
            raise AuthenticationException("Invalid or expired verification code")
        if purpose == OtpPurpose.EMAIL_VERIFICATION and user.is_email_verified:
            raise AuthenticationException("Email is already verified")
        verification = await self.session.scalar(
            select(OtpVerification)
            .where(
                OtpVerification.user_id == user.id,
                OtpVerification.purpose == purpose,
                OtpVerification.verified_at.is_(None),
                OtpVerification.expires_at > datetime.now(UTC),
                OtpVerification.attempts < 5,
            )
            .order_by(OtpVerification.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        if verification is None:
            raise AuthenticationException("Invalid or expired verification code")
        return user, verification

    def _hash(self, code: str, email: str, purpose: OtpPurpose) -> str:
        return hash_otp(
            code,
            target=email,
            purpose=purpose,
            secret=self.settings.otp_hmac_secret,
        )

    async def _enforce_rate_limits(self, target: str, ip_address: str, purpose: OtpPurpose) -> None:
        try:
            ip_key = ip_rate_limit_key(ip_address, purpose)
            ip_attempts = await self.redis.incr(ip_key)
            if ip_attempts == 1:
                await self.redis.expire(ip_key, self.settings.otp_ip_window_seconds)
        except Exception as error:
            raise ExternalServiceException("OTP rate limiting is unavailable") from error
        if ip_attempts > self.settings.otp_ip_limit:
            raise RateLimitException("Too many verification code requests from this address")
        try:
            created = await self.redis.set(
                rate_limit_key(target, purpose),
                "1",
                ex=self.settings.otp_resend_cooldown_seconds,
                nx=True,
            )
        except Exception as error:
            raise ExternalServiceException("OTP rate limiting is unavailable") from error
        if not created:
            raise RateLimitException("Please wait before requesting another verification code")
