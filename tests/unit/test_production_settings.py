import pytest
from pydantic import ValidationError

from app.config import Settings


def production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "environment": "production",
        "debug": False,
        "database_url": "postgresql+asyncpg://fleet:secret@db:5432/fleet?ssl=require",
        "redis_url": "rediss://:secret@redis:6379/0",
        "jwt_secret_key": "a" * 64,
        "otp_hmac_secret": "b" * 64,
        "pii_hash_secret": "c" * 64,
        "gmail_oauth_client_id": "client-id",
        "gmail_oauth_client_secret": "client-secret",
        "gmail_oauth_refresh_token": "refresh-token",
        "gmail_sender_email": "noreply@example.com",
        "storage_backend": "s3",
        "s3_endpoint_url": "https://objects.example.com",
        "s3_bucket_name": "fleet-private",
        "s3_access_key_id": "access-key",
        "s3_secret_access_key": "secret-key",
        "cors_origins": ["https://fleet.example.com"],
        "stripe_webhook_secret": "whsec_production_secret_value",
    }
    values.update(overrides)
    return Settings(**values)


def test_production_settings_require_tls_external_storage_and_gmail_credentials() -> None:
    settings = production_settings()

    assert settings.environment == "production"
    assert settings.debug is False


def test_production_settings_reject_local_signing_secrets() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY must be replaced"):
        production_settings(jwt_secret_key="local-only-change-me-not-for-production")
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY must be replaced"):
        production_settings(jwt_secret_key="replace-this-local-development-secret")
    with pytest.raises(ValidationError, match="OTP_HMAC_SECRET must be replaced"):
        production_settings(otp_hmac_secret="replace-this-with-a-random-local-development-secret")


def test_production_settings_reject_non_tls_database_urls() -> None:
    with pytest.raises(ValidationError, match="must require TLS"):
        production_settings(database_url="postgresql+asyncpg://fleet:secret@db:5432/fleet")


def test_production_settings_reject_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="explicit HTTPS origins"):
        production_settings(cors_origins=["*"])


def test_production_settings_reject_plaintext_redis() -> None:
    with pytest.raises(ValidationError, match="REDIS_URL must use TLS"):
        production_settings(redis_url="redis://redis:6379/0")


def test_otp_hmac_secret_must_be_long_enough() -> None:
    with pytest.raises(ValidationError, match="OTP HMAC secret"):
        Settings(_env_file=None, otp_hmac_secret="short")


def test_production_settings_require_stripe_webhook_secret_and_aliases() -> None:
    with pytest.raises(ValidationError, match="STRIPE_WEBHOOK_SECRET"):
        production_settings(stripe_webhook_secret="")
    with pytest.raises(ValidationError, match="STRIPE_WEBHOOK_SECRET"):
        production_settings(stripe_webhook_secret=None)

    prod_alias = production_settings(environment="PROD")
    assert prod_alias.environment == "production"
    live_alias = production_settings(environment="LIVE")
    assert live_alias.environment == "production"
