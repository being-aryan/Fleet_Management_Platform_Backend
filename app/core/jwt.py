from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import jwt
from pydantic import BaseModel, ConfigDict

from app.config import get_settings
from app.core.exceptions import AuthenticationException

settings = get_settings()


class TokenClaims(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    sub: UUID
    jti: UUID
    token_version: int
    type: Literal["access", "refresh"]
    iat: datetime
    exp: datetime


def _encode_token(
    *,
    subject: UUID,
    token_id: UUID,
    token_version: int,
    token_type: Literal["access", "refresh"],
    expiry: timedelta,
) -> str:
    issued_at = datetime.now(UTC)
    payload = {
        "sub": str(subject),
        "jti": str(token_id),
        "token_version": token_version,
        "type": token_type,
        "iat": issued_at,
        "exp": issued_at + expiry,
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm="HS256")


def create_access_token(*, subject: UUID, token_id: UUID, token_version: int) -> str:
    return _encode_token(
        subject=subject,
        token_id=token_id,
        token_version=token_version,
        token_type="access",
        expiry=timedelta(minutes=settings.jwt_access_token_ttl_minutes),
    )


def create_refresh_token(*, subject: UUID, token_id: UUID, token_version: int) -> str:
    return _encode_token(
        subject=subject,
        token_id=token_id,
        token_version=token_version,
        token_type="refresh",
        expiry=timedelta(days=settings.jwt_refresh_token_ttl_days),
    )


def decode_token(token: str, *, expected_type: Literal["access", "refresh"]) -> TokenClaims:
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=["HS256"],
            options={"require": ["sub", "jti", "token_version", "type", "iat", "exp"]},
        )
        claims = TokenClaims.model_validate(payload)
    except (jwt.InvalidTokenError, ValueError) as error:
        raise AuthenticationException("Invalid or expired token") from error
    if claims.type != expected_type:
        raise AuthenticationException("Invalid token type")
    if claims.token_version < 1:
        raise AuthenticationException("Invalid token version")
    return claims
