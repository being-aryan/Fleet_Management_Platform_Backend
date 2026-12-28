import ipaddress
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Vehicle Rental Platform API"
    environment: Literal["local", "staging", "production"] = "local"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/vehicle_rental"
    )
    redis_url: str = "redis://localhost:6379/0"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=100)
    database_connect_timeout_seconds: float = Field(default=5, gt=0, le=60)
    jwt_secret_key: str = "local-only-change-me-not-for-production"
    jwt_access_token_ttl_minutes: int = Field(default=15, ge=1, le=60)
    jwt_refresh_token_ttl_days: int = Field(default=7, ge=1, le=90)
    otp_hmac_secret: str = "local-only-otp-hmac-secret-change-me"
    otp_ttl_minutes: int = Field(default=10, ge=1, le=30)
    otp_resend_cooldown_seconds: int = Field(default=60, ge=1, le=600)
    otp_ip_limit: int = Field(default=10, ge=1, le=100)
    otp_ip_window_seconds: int = Field(default=600, ge=60, le=3600)
    login_ip_failure_limit: int = Field(default=30, ge=1, le=500)
    login_email_failure_limit: int = Field(default=10, ge=1, le=100)
    login_failure_window_seconds: int = Field(default=900, ge=60, le=86400)
    admin_2fa_required: bool = True
    admin_2fa_roles: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["SUPER_ADMIN", "ADMIN"]
    )
    gmail_oauth_client_id: str | None = None
    gmail_oauth_client_secret: str | None = None
    gmail_oauth_refresh_token: str | None = None
    gmail_oauth_redirect_uri: str = "http://127.0.0.1:8765/oauth2callback"
    gmail_sender_email: str | None = None
    gmail_sender_name: str = "Vehicle Rental Platform"
    storage_backend: Literal["local", "s3"] = "local"
    local_storage_root: str = "var/uploads"
    s3_endpoint_url: str | None = None
    s3_bucket_name: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    upload_max_bytes: int = Field(default=10_485_760, ge=1024, le=52_428_800)
    upload_rate_limit_max_requests: int = Field(default=20, ge=1, le=1000)
    upload_rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)
    json_body_max_bytes: int = Field(default=1_048_576, ge=65_536, le=10_485_760)
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    trusted_proxy_networks: Annotated[list[str], NoDecode] = Field(default_factory=list)
    pii_hash_secret: str = "local-only-pii-hash-secret-change-me"
    booking_pending_expiration_minutes: int = Field(default=15, ge=1, le=120)
    booking_tax_rate: Decimal = Field(default=Decimal("0"), ge=0, le=1)
    booking_late_fee_hourly_multiplier: Decimal = Field(default=Decimal("1.50"), ge=0, le=10)
    chauffeur_fee_per_hour: Decimal = Field(
        default=Decimal("0"), ge=0, max_digits=12, decimal_places=2
    )
    free_cancellation_hours: int = Field(default=24, ge=0, le=720)
    late_cancellation_fee_percent: Decimal = Field(
        default=Decimal("20.00"), ge=0, le=100, max_digits=5, decimal_places=2
    )
    stripe_secret_key: str | None = None
    stripe_publishable_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_success_url: str = (
        "http://localhost:3000/payments/success?session_id={CHECKOUT_SESSION_ID}"
    )
    stripe_cancel_url: str = "http://localhost:3000/payments/cancel"
    stripe_portal_return_url: str = "http://localhost:3000/subscriptions"
    stripe_webhook_tolerance_seconds: int = Field(default=300, ge=30, le=3600)
    stripe_api_base_url: str = "https://api.stripe.com/v1"
    ai_provider: Literal["none", "openai", "gemini", "groq"] = "none"
    ai_api_key: str | None = None
    ai_model: str | None = None
    ai_timeout_seconds: float = Field(default=8.0, gt=0, le=60)
    ai_rate_limit_max_requests: int = Field(default=30, ge=1, le=500)
    ai_rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)
    ssl_certfile: str | None = None
    ssl_keyfile: str | None = None

    @field_validator("environment", mode="before")
    @classmethod
    def normalize_environment(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().casefold()
            if normalized in {"prod", "live", "production"}:
                return "production"
            if normalized in {"local", "staging"}:
                return normalized
        return value

    @field_validator("ai_provider", mode="before")
    @classmethod
    def normalize_ai_provider(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().casefold() or "none"
        return value

    @field_validator("cors_origins", "trusted_proxy_networks", "admin_2fa_roles", mode="before")
    @classmethod
    def parse_string_lists(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, list):
            return value
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            import json

            decoded = json.loads(stripped)
            if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
                raise ValueError("Expected a JSON array of strings")
            return decoded
        return [item.strip() for item in stripped.split(",") if item.strip()]

    @field_validator("api_v1_prefix")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        if not value.startswith("/") or value.endswith("/"):
            raise ValueError("API prefix must start with '/' and must not end with '/'")
        return value

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT secret must contain at least 32 characters")
        return value

    @field_validator("otp_hmac_secret")
    @classmethod
    def validate_otp_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("OTP HMAC secret must contain at least 32 characters")
        return value

    @field_validator("pii_hash_secret")
    @classmethod
    def validate_pii_hash_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("PII hash secret must contain at least 32 characters")
        return value

    @field_validator("trusted_proxy_networks")
    @classmethod
    def validate_trusted_proxy_networks(cls, value: list[str]) -> list[str]:
        for network in value:
            ipaddress.ip_network(network, strict=False)
        return value

    @model_validator(mode="after")
    def validate_ssl_pair(self) -> "Settings":
        cert = (self.ssl_certfile or "").strip() or None
        key = (self.ssl_keyfile or "").strip() or None
        if bool(cert) != bool(key):
            raise ValueError("Both SSL_CERTFILE and SSL_KEYFILE must be configured together")
        self.ssl_certfile = cert
        self.ssl_keyfile = key
        return self

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        if self.environment != "production":
            return self
        if self.debug:
            raise ValueError("DEBUG must be false in production")
        if (
            self.jwt_secret_key == "local-only-change-me-not-for-production"
            or "replace-this" in self.jwt_secret_key.casefold()
            or "change-me" in self.jwt_secret_key.casefold()
        ):
            raise ValueError("JWT_SECRET_KEY must be replaced in production")
        if (
            self.otp_hmac_secret == "local-only-otp-hmac-secret-change-me"
            or "replace-this" in self.otp_hmac_secret.casefold()
            or "change-me" in self.otp_hmac_secret.casefold()
        ):
            raise ValueError("OTP_HMAC_SECRET must be replaced in production")
        if (
            self.pii_hash_secret == "local-only-pii-hash-secret-change-me"
            or "replace-this" in self.pii_hash_secret.casefold()
            or "change-me" in self.pii_hash_secret.casefold()
        ):
            raise ValueError("PII_HASH_SECRET must be replaced in production")
        if self.storage_backend != "s3":
            raise ValueError("Production requires private S3-compatible object storage")
        if not all(
            (
                self.s3_endpoint_url,
                self.s3_bucket_name,
                self.s3_access_key_id,
                self.s3_secret_access_key,
            )
        ):
            raise ValueError("Production S3-compatible storage settings are incomplete")
        if not (self.s3_endpoint_url or "").startswith("https://"):
            raise ValueError("Production S3-compatible storage must use HTTPS")
        if not all(
            (
                self.gmail_oauth_client_id,
                self.gmail_oauth_client_secret,
                self.gmail_oauth_refresh_token,
                self.gmail_sender_email,
            )
        ):
            raise ValueError("Gmail OAuth settings are required in production")
        if (
            not self.cors_origins
            or "*" in self.cors_origins
            or any(not origin.startswith("https://") for origin in self.cors_origins)
        ):
            raise ValueError("Production CORS origins must use explicit HTTPS origins")
        if not (self.stripe_webhook_secret or "").strip():
            raise ValueError("STRIPE_WEBHOOK_SECRET is required in production")
        if not self.redis_url.startswith("rediss://"):
            raise ValueError("Production REDIS_URL must use TLS")
        from sqlalchemy.engine import make_url

        database_url = make_url(self.database_url)
        if database_url.query.get("ssl") not in {"require", "verify-ca", "verify-full"}:
            raise ValueError(
                "Production DATABASE_URL must require TLS with ssl=require or stronger"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return a process-cached settings instance."""
    return Settings()
