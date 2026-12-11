from app.database.base import Base
from app.models.identity_model import (
    LicenseVerificationStatus,
    OtpChannel,
    OtpPurpose,
)


def test_identity_tables_are_registered() -> None:
    assert {
        "users",
        "roles",
        "permissions",
        "user_roles",
        "role_permissions",
        "user_sessions",
        "otp_verifications",
    } <= Base.metadata.tables.keys()


def test_email_and_phone_uniqueness_applies_to_active_users() -> None:
    table = Base.metadata.tables["users"]
    indexes = {index.name: index for index in table.indexes}

    assert (
        str(indexes["uq_users_email_active"].dialect_options["postgresql"]["where"])
        == "deleted_at IS NULL"
    )
    assert (
        str(indexes["uq_users_phone_active"].dialect_options["postgresql"]["where"])
        == "phone IS NOT NULL AND deleted_at IS NULL"
    )


def test_identity_enum_values_match_domain_contract() -> None:
    assert [value.value for value in LicenseVerificationStatus] == [
        "UNVERIFIED",
        "PENDING",
        "VERIFIED",
        "REJECTED",
    ]
    assert [value.value for value in OtpPurpose] == [
        "EMAIL_VERIFICATION",
        "PASSWORD_RESET",
        "LOGIN_2FA",
    ]
    assert [value.value for value in OtpChannel] == ["EMAIL"]
