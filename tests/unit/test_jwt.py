from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from app.config import get_settings
from app.core.exceptions import AuthenticationException
from app.core.jwt import create_access_token, create_refresh_token, decode_token


def test_access_token_round_trip() -> None:
    user_id = uuid4()
    token_id = uuid4()
    token = create_access_token(subject=user_id, token_id=token_id, token_version=2)

    claims = decode_token(token, expected_type="access")

    assert claims.sub == user_id
    assert claims.jti == token_id
    assert claims.token_version == 2
    assert claims.exp > claims.iat


def test_refresh_token_cannot_be_used_as_access_token() -> None:
    token = create_refresh_token(subject=uuid4(), token_id=uuid4(), token_version=1)

    with pytest.raises(AuthenticationException, match="Invalid token type"):
        decode_token(token, expected_type="access")


def test_expired_token_is_rejected() -> None:
    now = datetime.now(UTC)
    expired = jwt.encode(
        {
            "sub": str(uuid4()),
            "jti": str(uuid4()),
            "token_version": 1,
            "type": "access",
            "iat": now - timedelta(minutes=2),
            "exp": now - timedelta(minutes=1),
        },
        get_settings().jwt_secret_key,
        algorithm="HS256",
    )

    with pytest.raises(AuthenticationException, match="Invalid or expired token"):
        decode_token(expired, expected_type="access")
