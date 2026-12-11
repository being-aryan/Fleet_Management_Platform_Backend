from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, get_current_principal
from app.core.client_ip import get_client_ip
from app.core.exceptions import AuthorizationException
from app.core.jwt import decode_token
from app.database.redis import redis_client
from app.database.session import get_db
from app.integrations.email.gmail import GmailApiEmailProvider
from app.managers.auth_manager import AuthManager, AuthRateLimitRedis
from app.managers.otp_manager import OtpManager, OtpRedisStore
from app.schemas.auth_schema import (
    ChangePasswordRequest,
    DrivingLicenseSubmitRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    MfaChallengeResponse,
    ProfileUpdateRequest,
    RefreshRequest,
    RegisterRequest,
    RegistrationResponse,
    Resend2FaRequest,
    ResendOtpRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserProfileResponse,
    UserSessionResponse,
    UserSessionsResponse,
    Verify2FaRequest,
    VerifyEmailRequest,
)

router = APIRouter(prefix="/auth", tags=["authentication"])
bearer_scheme = HTTPBearer()
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]


def get_auth_manager(session: DatabaseSession) -> AuthManager:
    return AuthManager(session, cast(AuthRateLimitRedis, redis_client))


def get_otp_manager(session: DatabaseSession) -> OtpManager:
    return OtpManager(session, cast(OtpRedisStore, redis_client), GmailApiEmailProvider())


@router.post("/register", response_model=RegistrationResponse, status_code=status.HTTP_201_CREATED)
async def register(
    data: RegisterRequest,
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
    otp_manager: Annotated[OtpManager, Depends(get_otp_manager)],
    request: Request,
) -> RegistrationResponse:
    result = await manager.register(data)
    ip_address = get_client_ip(request)
    await otp_manager.send_verification_code(
        user_id=result.user_id, email=result.email, ip_address=ip_address
    )
    return result


@router.post("/login", response_model=TokenResponse | MfaChallengeResponse)
async def login(
    data: LoginRequest,
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
    otp_manager: Annotated[OtpManager, Depends(get_otp_manager)],
    request: Request,
) -> TokenResponse | MfaChallengeResponse:
    return await manager.login(
        data,
        ip_address=get_client_ip(request),
        device_name=request.headers.get("user-agent", "")[:255] or None,
        otp_manager=otp_manager,
    )


@router.post("/verify-2fa", response_model=TokenResponse)
async def verify_2fa(
    data: Verify2FaRequest,
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
    otp_manager: Annotated[OtpManager, Depends(get_otp_manager)],
    request: Request,
) -> TokenResponse:
    return await manager.verify_2fa_login(
        data=data,
        otp_manager=otp_manager,
        ip_address=get_client_ip(request),
        device_name=request.headers.get("user-agent", "")[:255] or None,
    )


@router.post("/resend-2fa", status_code=status.HTTP_202_ACCEPTED)
async def resend_2fa(
    data: Resend2FaRequest,
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
    otp_manager: Annotated[OtpManager, Depends(get_otp_manager)],
    request: Request,
) -> dict[str, str]:
    await manager.resend_2fa_code(
        data=data,
        otp_manager=otp_manager,
        ip_address=get_client_ip(request),
    )
    return {"message": "A new verification code has been sent if your challenge is still active."}


@router.get("/me", response_model=UserProfileResponse)
async def get_me(
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
) -> UserProfileResponse:
    return await manager.get_user_profile(principal.user_id)


@router.patch("/me", response_model=UserProfileResponse)
async def update_me(
    data: ProfileUpdateRequest,
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
) -> UserProfileResponse:
    if "*:*" not in principal.permissions and not principal.permissions.intersection(
        {"users:update_own", "users:manage"}
    ):
        raise AuthorizationException("You do not have permission to update this profile")
    return await manager.update_profile(user_id=principal.user_id, data=data)


@router.put("/me/driving-license", response_model=UserProfileResponse)
async def submit_my_driving_license(
    data: DrivingLicenseSubmitRequest,
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
) -> UserProfileResponse:
    if "*:*" not in principal.permissions and not principal.permissions.intersection(
        {"users:update_own", "users:manage"}
    ):
        raise AuthorizationException("You do not have permission to update this profile")
    return await manager.submit_driving_license(user_id=principal.user_id, data=data)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    data: ChangePasswordRequest,
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
) -> None:
    await manager.change_password(user_id=principal.user_id, data=data)


@router.get("/sessions", response_model=UserSessionsResponse)
async def list_sessions(
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
) -> UserSessionsResponse:
    claims = decode_token(credentials.credentials, expected_type="access")
    sessions = await manager.list_sessions(principal.user_id)
    return UserSessionsResponse(
        items=[
            UserSessionResponse.model_validate(
                {
                    "id": item.id,
                    "device_name": item.device_name,
                    "ip_address": item.ip_address,
                    "expires_at": item.expires_at,
                    "revoked_at": item.revoked_at,
                    "created_at": item.created_at,
                    "is_current": item.access_token_id == claims.jti,
                }
            )
            for item in sessions
        ]
    )


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    session_id: UUID,
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
) -> None:
    await manager.revoke_session(user_id=principal.user_id, session_id=session_id)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    data: RefreshRequest,
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
) -> TokenResponse:
    return await manager.refresh(data)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    data: LogoutRequest,
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
) -> None:
    await manager.logout(access_token=credentials.credentials, data=data)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    manager: Annotated[AuthManager, Depends(get_auth_manager)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
) -> None:
    await manager.logout_all(access_token=credentials.credentials)


@router.post("/verify-email", status_code=status.HTTP_204_NO_CONTENT)
async def verify_email(
    data: VerifyEmailRequest,
    manager: Annotated[OtpManager, Depends(get_otp_manager)],
) -> None:
    await manager.verify_email(email=data.email, code=data.code)


@router.post("/resend-otp", status_code=status.HTTP_202_ACCEPTED)
async def resend_otp(
    data: ResendOtpRequest,
    manager: Annotated[OtpManager, Depends(get_otp_manager)],
    request: Request,
) -> dict[str, str]:
    ip_address = get_client_ip(request)
    await manager.resend_verification_code(email=data.email, ip_address=ip_address)
    return {"message": "If verification is pending, a code will be sent shortly."}


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(
    data: ForgotPasswordRequest,
    manager: Annotated[OtpManager, Depends(get_otp_manager)],
    request: Request,
) -> dict[str, str]:
    ip_address = get_client_ip(request)
    await manager.request_password_reset(email=data.email, ip_address=ip_address)
    return {"message": "If the account is eligible, a reset code will be sent shortly."}


@router.post("/reset-password", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(
    data: ResetPasswordRequest,
    manager: Annotated[OtpManager, Depends(get_otp_manager)],
) -> None:
    await manager.reset_password(email=data.email, code=data.code, new_password=data.new_password)
