import hashlib
import ipaddress
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.audit import set_audit_actor
from app.core.exceptions import (
    AuthenticationException,
    AuthorizationException,
    ConflictException,
    ExternalServiceException,
    RateLimitException,
    ResourceNotFoundException,
)
from app.core.jwt import create_access_token, create_refresh_token, decode_token
from app.core.pii import hash_pii_identifier
from app.core.security import hash_password, verify_password
from app.core.token_revocation import (
    cache_token_version,
    require_matching_token_version,
    revoke_token,
)
from app.models.identity_model import (
    LicenseVerificationStatus,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
    UserSession,
)
from app.repositories.auth_repository import AuthRepository
from app.schemas.auth_schema import (
    ChangePasswordRequest,
    DrivingLicenseSubmitRequest,
    LoginRequest,
    LogoutRequest,
    MfaChallengeResponse,
    ProfileUpdateRequest,
    RefreshRequest,
    RegisterRequest,
    RegistrationResponse,
    Resend2FaRequest,
    TokenResponse,
    UserAdminResponse,
    UserProfileResponse,
    UserSummary,
    Verify2FaRequest,
)


class Login2FaOtpService(Protocol):
    async def send_login_2fa_code(self, *, user_id: UUID, email: str, ip_address: str) -> None: ...

    async def verify_login_2fa_code(self, *, email: str, code: str) -> None: ...


class AuthRateLimitRedis(Protocol):
    async def get(self, name: str) -> str | None: ...

    async def incr(self, name: str) -> int: ...

    async def expire(self, name: str, time: int) -> bool: ...

    async def delete(self, *names: str) -> int: ...

    async def set(self, name: str, value: str, ex: int | None = None) -> object: ...

    async def exists(self, name: str) -> int: ...


class AuthManager:
    def __init__(self, session: AsyncSession, redis: AuthRateLimitRedis) -> None:
        self.session = session
        self.redis = redis
        self.repository = AuthRepository(session)

    async def register(self, data: RegisterRequest) -> RegistrationResponse:
        try:
            async with self.session.begin():
                existing_user = await self.repository.get_user_by_email(data.email)
                if existing_user is not None:
                    if not existing_user.is_email_verified:
                        raise ConflictException(
                            "This email is already registered, but the account is not verified. "
                            "Please use the resend OTP option."
                        )
                    raise ConflictException(
                        "An account with this email already exists. Please log in."
                    )
                customer_role = await self.repository.get_role_by_name("CUSTOMER")
                if customer_role is None:
                    raise ResourceNotFoundException("Customer role is not seeded")
                user = User(
                    first_name=data.first_name,
                    last_name=data.last_name,
                    email=data.email,
                    phone=data.phone,
                    password_hash=hash_password(data.password),
                )
                self.session.add(user)
                await self.session.flush()
                self.session.add(UserRole(user_id=user.id, role_id=customer_role.id))
        except IntegrityError as error:
            raise ConflictException("An account with this email or phone already exists") from error
        return RegistrationResponse(user_id=user.id, email=user.email)

    async def login(
        self,
        data: LoginRequest,
        *,
        ip_address: str = "unknown",
        device_name: str | None = None,
        otp_manager: Login2FaOtpService | None = None,
    ) -> TokenResponse | MfaChallengeResponse:
        email_key = login_email_failure_key(data.email)
        ip_key = login_ip_failure_key(ip_address)
        await self._check_login_rate_limits(email_key=email_key, ip_key=ip_key)
        invalid_credentials = False
        user: User | None = None
        roles: list[str] = []
        async with self.session.begin():
            user = await self.repository.get_user_by_email(data.email)
            if user is None or not verify_password(data.password, user.password_hash):
                invalid_credentials = True
            elif not user.is_active or user.is_blocked:
                raise AuthenticationException("This account cannot sign in")
            elif not user.is_email_verified:
                raise AuthenticationException("Verify your email before signing in")
            else:
                set_audit_actor(self.session, user.id)
                roles = await self._get_user_role_names(user.id)
        if invalid_credentials or user is None:
            await self._record_login_failure(email_key=email_key, ip_key=ip_key)
            raise AuthenticationException("Invalid email or password")
        try:
            await self.redis.delete(email_key)
        except Exception as error:
            raise ExternalServiceException("Login rate limiting is unavailable") from error

        settings = get_settings()
        required_roles = {role.strip().upper() for role in settings.admin_2fa_roles}
        if settings.admin_2fa_required and required_roles.intersection(roles):
            if otp_manager is None:
                raise ExternalServiceException("2FA verification service is unavailable")
            await otp_manager.send_login_2fa_code(
                user_id=user.id, email=user.email, ip_address=ip_address
            )
            mfa_token = secrets.token_urlsafe(32)
            ttl_seconds = settings.otp_ttl_minutes * 60
            challenge_payload = json.dumps(
                {
                    "user_id": str(user.id),
                    "email": user.email,
                    "token_version": user.token_version,
                    "ip_address": ip_address,
                    "device_name": device_name,
                }
            )
            try:
                await self.redis.set(
                    _mfa_challenge_key(mfa_token),
                    challenge_payload,
                    ex=ttl_seconds,
                )
            except Exception as error:
                raise ExternalServiceException("2FA challenge storage is unavailable") from error
            return MfaChallengeResponse(
                mfa_token=mfa_token,
                expires_in=ttl_seconds,
                user=UserSummary.model_validate(user),
            )

        return await self._issue_user_session(
            user_id=user.id,
            ip_address=ip_address,
            device_name=device_name,
        )

    async def verify_2fa_login(
        self,
        *,
        data: Verify2FaRequest,
        otp_manager: Login2FaOtpService,
        ip_address: str = "unknown",
        device_name: str | None = None,
    ) -> TokenResponse:
        challenge_key = _mfa_challenge_key(data.mfa_token)
        try:
            raw_challenge = await self.redis.get(challenge_key)
        except Exception as error:
            raise ExternalServiceException("2FA challenge storage is unavailable") from error
        if not raw_challenge:
            raise AuthenticationException("Invalid or expired 2FA challenge")
        try:
            challenge = json.loads(raw_challenge)
            user_id = UUID(str(challenge["user_id"]))
            email = str(challenge["email"])
            expected_token_version = int(challenge["token_version"])
        except (ValueError, KeyError, TypeError) as error:
            raise AuthenticationException("Invalid or expired 2FA challenge") from error

        await otp_manager.verify_login_2fa_code(email=email, code=data.code)
        try:
            await self.redis.delete(challenge_key)
        except Exception as error:
            raise ExternalServiceException("2FA challenge storage is unavailable") from error

        return await self._issue_user_session(
            user_id=user_id,
            expected_token_version=expected_token_version,
            ip_address=str(challenge.get("ip_address") or ip_address),
            device_name=(
                str(challenge["device_name"])[:255]
                if challenge.get("device_name") is not None
                else device_name
            ),
        )

    async def resend_2fa_code(
        self,
        *,
        data: Resend2FaRequest,
        otp_manager: Login2FaOtpService,
        ip_address: str,
    ) -> None:
        challenge_key = _mfa_challenge_key(data.mfa_token)
        try:
            raw_challenge = await self.redis.get(challenge_key)
        except Exception as error:
            raise ExternalServiceException("2FA challenge storage is unavailable") from error
        if not raw_challenge:
            raise AuthenticationException("Invalid or expired 2FA challenge")
        try:
            challenge = json.loads(raw_challenge)
            user_id = UUID(str(challenge["user_id"]))
            email = str(challenge["email"])
        except (ValueError, KeyError, TypeError) as error:
            raise AuthenticationException("Invalid or expired 2FA challenge") from error
        await otp_manager.send_login_2fa_code(user_id=user_id, email=email, ip_address=ip_address)

    async def _issue_user_session(
        self,
        *,
        user_id: UUID,
        ip_address: str,
        device_name: str | None,
        expected_token_version: int | None = None,
    ) -> TokenResponse:
        session_id = uuid4()
        access_token_id = uuid4()
        async with self.session.begin():
            user = await self.session.scalar(
                select(User).where(
                    User.id == user_id,
                    User.deleted_at.is_(None),
                )
            )
            if user is None or not user.is_active or user.is_blocked or not user.is_email_verified:
                raise AuthenticationException("This account cannot sign in")
            if expected_token_version is not None and user.token_version != expected_token_version:
                raise AuthenticationException("2FA challenge is no longer valid")
            set_audit_actor(self.session, user.id)
            access_token = create_access_token(
                subject=user.id, token_id=access_token_id, token_version=user.token_version
            )
            refresh_token = create_refresh_token(
                subject=user.id, token_id=session_id, token_version=user.token_version
            )
            token_hash = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()
            self.session.add(
                UserSession(
                    id=session_id,
                    user_id=user.id,
                    refresh_token_hash=token_hash,
                    access_token_id=access_token_id,
                    device_name=device_name,
                    ip_address=_validated_inet_ip(ip_address),
                    expires_at=create_token_expiry(),
                )
            )
            token_version = user.token_version
            summary = UserSummary.model_validate(user)
        await cache_token_version(self.redis, user_id=user_id, token_version=token_version)
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            access_expires_in=get_settings().jwt_access_token_ttl_minutes * 60,
            user=summary,
        )

    async def _check_login_rate_limits(self, *, email_key: str, ip_key: str) -> None:
        try:
            email_failures = int(await self.redis.get(email_key) or "0")
            ip_failures = int(await self.redis.get(ip_key) or "0")
        except Exception as error:
            raise ExternalServiceException("Login rate limiting is unavailable") from error
        settings = get_settings()
        if (
            email_failures >= settings.login_email_failure_limit
            or ip_failures >= settings.login_ip_failure_limit
        ):
            raise RateLimitException("Too many failed sign-in attempts. Try again later.")

    async def _record_login_failure(self, *, email_key: str, ip_key: str) -> None:
        try:
            email_failures = await self.redis.incr(email_key)
            ip_failures = await self.redis.incr(ip_key)
            window = get_settings().login_failure_window_seconds
            if email_failures == 1:
                await self.redis.expire(email_key, window)
            if ip_failures == 1:
                await self.redis.expire(ip_key, window)
        except Exception as error:
            raise ExternalServiceException("Login rate limiting is unavailable") from error

    async def refresh(self, data: RefreshRequest) -> TokenResponse:
        claims = decode_token(data.refresh_token, expected_type="refresh")

        async def load_db_token_version() -> int | None:
            async with self.session.begin():
                return await self.session.scalar(
                    select(User.token_version).where(
                        User.id == claims.sub,
                        User.deleted_at.is_(None),
                        User.is_active.is_(True),
                        User.is_blocked.is_(False),
                        User.is_email_verified.is_(True),
                    )
                )

        await require_matching_token_version(
            self.redis,
            user_id=claims.sub,
            token_version=claims.token_version,
            fallback_version_loader=load_db_token_version,
        )
        token_hash = hashlib.sha256(data.refresh_token.encode("utf-8")).hexdigest()
        new_session_id = uuid4()
        access_token_id = uuid4()
        replay_detected = False
        user: User | None = None
        old_access_token_id: UUID | None = None
        old_session_expires_at: datetime | None = None
        async with self.session.begin():
            old_session = await self.session.scalar(
                select(UserSession)
                .where(
                    UserSession.id == claims.jti,
                    UserSession.user_id == claims.sub,
                )
                .with_for_update()
            )
            user = await self.repository.get_user_by_id(claims.sub)
            if old_session is None or user is None:
                raise AuthenticationException("Refresh token is invalid")
            now = datetime.now(UTC)
            if old_session.revoked_at is not None and old_session.refresh_token_hash == token_hash:
                user.token_version += 1
                await self.session.execute(
                    update(UserSession)
                    .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                    .values(revoked_at=now)
                )
                replay_detected = True
            elif (
                old_session.revoked_at is not None
                or old_session.refresh_token_hash != token_hash
                or old_session.expires_at <= now
            ):
                raise AuthenticationException("Refresh token is invalid")
            elif not user.is_active or user.is_blocked or not user.is_email_verified:
                raise AuthenticationException("This account cannot refresh its session")
            else:
                set_audit_actor(self.session, user.id)
                old_access_token_id = old_session.access_token_id
                old_session_expires_at = old_session.expires_at
                old_session.revoked_at = now
                access_token = create_access_token(
                    subject=user.id, token_id=access_token_id, token_version=user.token_version
                )
                refresh_token = create_refresh_token(
                    subject=user.id, token_id=new_session_id, token_version=user.token_version
                )
                self.session.add(
                    UserSession(
                        id=new_session_id,
                        user_id=user.id,
                        refresh_token_hash=hashlib.sha256(
                            refresh_token.encode("utf-8")
                        ).hexdigest(),
                        access_token_id=access_token_id,
                        device_name=old_session.device_name,
                        ip_address=old_session.ip_address,
                        expires_at=create_token_expiry(),
                    )
                )
        if replay_detected and user is not None:
            await cache_token_version(self.redis, user_id=user.id, token_version=user.token_version)
            raise AuthenticationException("Refresh token reuse detected; all sessions were revoked")
        if user is None:
            raise AuthenticationException("Refresh token is invalid")
        if old_access_token_id is not None and old_session_expires_at is not None:
            access_ttl = datetime.now(UTC) + timedelta(
                minutes=get_settings().jwt_access_token_ttl_minutes
            )
            await revoke_token(
                self.redis,
                token_id=old_access_token_id,
                expires_at=min(old_session_expires_at, access_ttl),
            )
        await cache_token_version(self.redis, user_id=user.id, token_version=user.token_version)
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            access_expires_in=get_settings().jwt_access_token_ttl_minutes * 60,
            user=UserSummary.model_validate(user),
        )

    async def logout(self, *, access_token: str, data: LogoutRequest) -> None:
        access_claims = decode_token(access_token, expected_type="access")

        async def load_db_token_version() -> int | None:
            async with self.session.begin():
                return await self.session.scalar(
                    select(User.token_version).where(
                        User.id == access_claims.sub,
                        User.deleted_at.is_(None),
                        User.is_active.is_(True),
                        User.is_blocked.is_(False),
                        User.is_email_verified.is_(True),
                    )
                )

        await require_matching_token_version(
            self.redis,
            user_id=access_claims.sub,
            token_version=access_claims.token_version,
            fallback_version_loader=load_db_token_version,
        )
        refresh_claims = decode_token(data.refresh_token, expected_type="refresh")
        if refresh_claims.sub != access_claims.sub:
            raise AuthenticationException(
                "Access and refresh tokens do not belong to the same user"
            )
        refresh_hash = hashlib.sha256(data.refresh_token.encode("utf-8")).hexdigest()
        set_audit_actor(self.session, access_claims.sub)
        session_access_token_id: UUID | None = None
        async with self.session.begin():
            user_session = await self.session.scalar(
                select(UserSession)
                .where(
                    UserSession.id == refresh_claims.jti,
                    UserSession.user_id == refresh_claims.sub,
                    UserSession.refresh_token_hash == refresh_hash,
                    UserSession.revoked_at.is_(None),
                )
                .with_for_update()
            )
            if user_session is None:
                raise AuthenticationException("Refresh token is invalid or has already been used")
            session_access_token_id = user_session.access_token_id
            user_session.revoked_at = datetime.now(UTC)
            await revoke_token(
                self.redis,
                token_id=user_session.id,
                expires_at=user_session.expires_at,
            )
        await revoke_token(self.redis, token_id=access_claims.jti, expires_at=access_claims.exp)
        if session_access_token_id is not None and session_access_token_id != access_claims.jti:
            await revoke_token(
                self.redis,
                token_id=session_access_token_id,
                expires_at=datetime.now(UTC)
                + timedelta(minutes=get_settings().jwt_access_token_ttl_minutes),
            )

    async def logout_all(self, *, access_token: str) -> None:
        claims = decode_token(access_token, expected_type="access")

        async def load_db_token_version() -> int | None:
            async with self.session.begin():
                return await self.session.scalar(
                    select(User.token_version).where(
                        User.id == claims.sub,
                        User.deleted_at.is_(None),
                        User.is_active.is_(True),
                        User.is_blocked.is_(False),
                        User.is_email_verified.is_(True),
                    )
                )

        await require_matching_token_version(
            self.redis,
            user_id=claims.sub,
            token_version=claims.token_version,
            fallback_version_loader=load_db_token_version,
        )
        set_audit_actor(self.session, claims.sub)
        async with self.session.begin():
            user = await self.repository.get_user_by_id(claims.sub)
            if user is None or not user.is_active or user.is_blocked:
                raise AuthenticationException("This account cannot sign out")
            user.token_version += 1
            await self.session.execute(
                update(UserSession)
                .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
            token_version = user.token_version
        await cache_token_version(self.redis, user_id=claims.sub, token_version=token_version)

    async def get_current_user(self, user_id: UUID) -> User:
        user = await self.repository.get_user_by_id(user_id)
        if user is None or user.deleted_at is not None:
            raise ResourceNotFoundException("User was not found")
        return user

    async def get_user_profile(self, user_id: UUID) -> UserProfileResponse:
        user = await self.get_current_user(user_id)
        roles = await self._get_user_role_names(user.id)
        return self._to_profile_response(user, roles)

    async def update_profile(
        self, *, user_id: UUID, data: ProfileUpdateRequest
    ) -> UserProfileResponse:
        values = data.model_dump(exclude_unset=True)
        set_audit_actor(self.session, user_id)
        try:
            async with self.session.begin():
                user = await self.session.scalar(
                    select(User)
                    .where(User.id == user_id, User.deleted_at.is_(None))
                    .with_for_update()
                )
                if user is None:
                    raise ResourceNotFoundException("User was not found")
                for field, value in values.items():
                    setattr(user, field, value)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("Phone number is already in use") from error
        roles = await self._get_user_role_names(user.id)
        return self._to_profile_response(user, roles)

    async def change_password(self, *, user_id: UUID, data: ChangePasswordRequest) -> None:
        if data.current_password == data.new_password:
            raise ConflictException("New password must differ from current password")
        set_audit_actor(self.session, user_id)
        new_hash = hash_password(data.new_password)
        async with self.session.begin():
            user = await self.session.scalar(
                select(User).where(User.id == user_id, User.deleted_at.is_(None)).with_for_update()
            )
            if user is None or not user.is_active or user.is_blocked:
                raise AuthenticationException("This account cannot change its password")
            if not verify_password(data.current_password, user.password_hash):
                raise AuthenticationException("Current password is incorrect")
            user.password_hash = new_hash
            user.token_version += 1
            await self.session.execute(
                update(UserSession)
                .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
            token_version = user.token_version
        await cache_token_version(self.redis, user_id=user_id, token_version=token_version)

    async def submit_driving_license(
        self, *, user_id: UUID, data: DrivingLicenseSubmitRequest
    ) -> UserProfileResponse:
        set_audit_actor(self.session, user_id)
        async with self.session.begin():
            user = await self.session.scalar(
                select(User).where(User.id == user_id, User.deleted_at.is_(None)).with_for_update()
            )
            if user is None:
                raise ResourceNotFoundException("User was not found")
            user.driving_license_number = hash_pii_identifier(data.license_number)
            user.driving_license_expiry = data.license_expiry_date
            user.license_verification_status = LicenseVerificationStatus.PENDING
            await self.session.flush()
        roles = await self._get_user_role_names(user.id)
        return self._to_profile_response(user, roles)

    async def list_users(
        self,
        *,
        role: str | None,
        search: str | None,
        is_blocked: bool | None,
        license_verification_status: LicenseVerificationStatus | None,
        page: int,
        page_size: int,
    ) -> tuple[list[UserAdminResponse], int]:
        conditions: list[ColumnElement[bool]] = [User.deleted_at.is_(None)]
        if is_blocked is not None:
            conditions.append(User.is_blocked.is_(is_blocked))
        if license_verification_status is not None:
            conditions.append(User.license_verification_status == license_verification_status)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    User.first_name.ilike(pattern),
                    User.last_name.ilike(pattern),
                    User.email.ilike(pattern),
                )
            )
        base_query = select(User).where(*conditions)
        count_query = select(func.count(User.id)).where(*conditions)
        if role and role.strip():
            role_name = role.strip().upper()
            role_filter = (
                select(UserRole.user_id)
                .join(Role, Role.id == UserRole.role_id)
                .where(Role.name == role_name)
            )
            base_query = base_query.where(User.id.in_(role_filter))
            count_query = count_query.where(User.id.in_(role_filter))

        total = int(await self.session.scalar(count_query) or 0)
        users = list(
            (
                await self.session.scalars(
                    base_query.order_by(User.created_at.desc(), User.id)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).all()
        )
        roles_by_user = await self._get_roles_for_users([u.id for u in users])
        return (
            [self._to_admin_response(u, roles_by_user.get(u.id, [])) for u in users],
            total,
        )

    async def get_user_admin_detail(self, user_id: UUID) -> UserAdminResponse:
        user = await self.get_current_user(user_id)
        roles = await self._get_user_role_names(user.id)
        return self._to_admin_response(user, roles)

    async def verify_user_license(
        self,
        *,
        actor_id: UUID,
        target_id: UUID,
        verification_status: LicenseVerificationStatus,
    ) -> UserAdminResponse:
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            user = await self.session.scalar(
                select(User)
                .where(User.id == target_id, User.deleted_at.is_(None))
                .with_for_update()
            )
            if user is None:
                raise ResourceNotFoundException("User was not found")
            if not user.driving_license_number or user.driving_license_expiry is None:
                raise ConflictException("User has not submitted driving license details")
            if (
                verification_status == LicenseVerificationStatus.VERIFIED
                and user.driving_license_expiry < datetime.now(UTC).date()
            ):
                raise ConflictException("Cannot verify an expired driving license")
            user.license_verification_status = verification_status
            await self.session.flush()
        roles = await self._get_user_role_names(user.id)
        return self._to_admin_response(user, roles)

    async def set_user_roles(
        self,
        *,
        actor_id: UUID,
        actor_permissions: frozenset[str],
        actor_roles: frozenset[str] = frozenset(),
        target_id: UUID,
        role_names: list[str],
    ) -> UserAdminResponse:
        is_super_admin = "SUPER_ADMIN" in actor_roles or "*:*" in actor_permissions
        privileged_roles = {"SUPER_ADMIN", "ADMIN"}
        privileged_perms = {"*:*", "admins:manage", "roles:manage", "users:manage"}
        if not is_super_admin:
            if "SUPER_ADMIN" in role_names:
                raise AuthorizationException("Only super administrators can assign SUPER_ADMIN")
            if target_id == actor_id:
                raise AuthorizationException("Administrators cannot modify their own roles")
            if set(role_names) & privileged_roles:
                raise AuthorizationException(
                    "Only super administrators can assign administrator roles"
                )
        set_audit_actor(self.session, actor_id)
        new_token_version: int | None = None
        async with self.session.begin():
            user = await self.session.scalar(
                select(User)
                .where(User.id == target_id, User.deleted_at.is_(None))
                .with_for_update()
            )
            if user is None:
                raise ResourceNotFoundException("User was not found")
            if not is_super_admin:
                current_role_names = set(
                    (
                        await self.session.scalars(
                            select(Role.name)
                            .join(UserRole, UserRole.role_id == Role.id)
                            .where(UserRole.user_id == user.id)
                        )
                    ).all()
                )
                if current_role_names & privileged_roles:
                    raise AuthorizationException(
                        "Only super administrators can modify administrator roles"
                    )
            roles = list(
                (await self.session.scalars(select(Role).where(Role.name.in_(role_names)))).all()
            )
            found_by_name = {role.name: role for role in roles}
            missing = [name for name in role_names if name not in found_by_name]
            if missing:
                raise ResourceNotFoundException(f"Roles not found: {', '.join(missing)}")
            if not is_super_admin and roles:
                requested_perms = set(
                    (
                        await self.session.scalars(
                            select(Permission.name)
                            .join(RolePermission, RolePermission.permission_id == Permission.id)
                            .where(RolePermission.role_id.in_([role.id for role in roles]))
                        )
                    ).all()
                )
                if requested_perms & privileged_perms:
                    raise AuthorizationException(
                        "Only super administrators can assign privileged roles"
                    )
            existing = list(
                (
                    await self.session.scalars(select(UserRole).where(UserRole.user_id == user.id))
                ).all()
            )
            target_role_ids = {found_by_name[name].id for name in role_names}
            roles_changed = {item.role_id for item in existing} != target_role_ids
            for item in existing:
                if item.role_id not in target_role_ids:
                    await self.session.delete(item)
            existing_role_ids = {item.role_id for item in existing}
            for role_id in target_role_ids:
                if role_id not in existing_role_ids:
                    self.session.add(UserRole(user_id=user.id, role_id=role_id))
            if roles_changed:
                user.token_version += 1
                new_token_version = user.token_version
                await self.session.execute(
                    update(UserSession)
                    .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                    .values(revoked_at=datetime.now(UTC))
                )
            await self.session.flush()
        if new_token_version is not None:
            await cache_token_version(self.redis, user_id=user.id, token_version=new_token_version)
        return self._to_admin_response(user, sorted(role_names))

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
    def _to_profile_response(user: User, roles: list[str]) -> UserProfileResponse:
        return UserProfileResponse(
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

    async def list_sessions(self, user_id: UUID) -> list[UserSession]:
        sessions = await self.session.scalars(
            select(UserSession)
            .where(UserSession.user_id == user_id)
            .order_by(UserSession.created_at.desc())
            .limit(100)
        )
        return list(sessions.all())

    async def revoke_session(self, *, user_id: UUID, session_id: UUID) -> None:
        token_version: int | None = None
        async with self.session.begin():
            user_session = await self.session.scalar(
                select(UserSession)
                .where(UserSession.id == session_id, UserSession.user_id == user_id)
                .with_for_update()
            )
            if user_session is None:
                raise ResourceNotFoundException("Session was not found")
            if user_session.revoked_at is None:
                if user_session.access_token_id is None:
                    user = await self.session.scalar(
                        select(User).where(User.id == user_id).with_for_update()
                    )
                    if user is None:
                        raise ResourceNotFoundException("User was not found")
                    user.token_version += 1
                    token_version = user.token_version
                    await self.session.execute(
                        update(UserSession)
                        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
                        .values(revoked_at=datetime.now(UTC))
                    )
                else:
                    access_expiry = datetime.now(UTC) + timedelta(
                        minutes=get_settings().jwt_access_token_ttl_minutes
                    )
                    await revoke_token(
                        self.redis,
                        token_id=user_session.access_token_id,
                        expires_at=access_expiry,
                    )
                await revoke_token(
                    self.redis,
                    token_id=user_session.id,
                    expires_at=user_session.expires_at,
                )
                user_session.revoked_at = datetime.now(UTC)
        if token_version is not None:
            await cache_token_version(self.redis, user_id=user_id, token_version=token_version)

    async def set_user_blocked(
        self,
        *,
        actor_id: UUID,
        target_id: UUID,
        is_blocked: bool,
        actor_permissions: frozenset[str] = frozenset(),
        actor_roles: frozenset[str] = frozenset(),
    ) -> User:
        if target_id == actor_id:
            raise AuthorizationException("You cannot block or unblock your own account")
        is_super_admin = "SUPER_ADMIN" in actor_roles or "*:*" in actor_permissions
        set_audit_actor(self.session, actor_id)
        async with self.session.begin():
            user = await self.session.scalar(
                select(User)
                .where(User.id == target_id, User.deleted_at.is_(None))
                .with_for_update()
            )
            if user is None:
                raise ResourceNotFoundException("User was not found")
            if not is_super_admin:
                target_roles = set(
                    (
                        await self.session.scalars(
                            select(Role.name)
                            .join(UserRole, UserRole.role_id == Role.id)
                            .where(UserRole.user_id == user.id)
                        )
                    ).all()
                )
                if target_roles & {"SUPER_ADMIN", "ADMIN"}:
                    raise AuthorizationException(
                        "Only super administrators can change administrator account status"
                    )
            if user.is_blocked != is_blocked:
                user.is_blocked = is_blocked
                user.token_version += 1
                await self.session.execute(
                    update(UserSession)
                    .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                    .values(revoked_at=datetime.now(UTC))
                )
            token_version = user.token_version
        await cache_token_version(self.redis, user_id=target_id, token_version=token_version)
        return user


def _validated_inet_ip(raw_ip: str | None) -> str | None:
    if not raw_ip or raw_ip == "unknown":
        return None
    try:
        return str(ipaddress.ip_address(raw_ip.strip()))
    except ValueError:
        return None


def create_token_expiry() -> datetime:
    return datetime.now(UTC) + timedelta(days=get_settings().jwt_refresh_token_ttl_days)


def login_email_failure_key(email: str) -> str:
    email_hash = hash_pii_identifier(email)
    return f"auth:login:email:{email_hash}"


def login_ip_failure_key(ip_address: str) -> str:
    return f"auth:login:ip:{hash_pii_identifier(ip_address)}"


def _mfa_challenge_key(mfa_token: str) -> str:
    digest = hashlib.sha256(mfa_token.encode("utf-8")).hexdigest()
    return f"auth:mfa:{digest}"
