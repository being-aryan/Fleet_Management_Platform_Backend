from app.managers.otp_manager import generate_otp, hash_otp
from app.models.identity_model import OtpPurpose


def test_otp_is_six_digits() -> None:
    code = generate_otp()

    assert len(code) == 6
    assert code.isdecimal()


def test_otp_hash_is_bound_to_target_purpose_and_secret() -> None:
    purpose = OtpPurpose.EMAIL_VERIFICATION
    digest = hash_otp("012345", target="user@example.com", purpose=purpose, secret="secret-a")

    assert digest == hash_otp(
        "012345", target="USER@example.com", purpose=purpose, secret="secret-a"
    )
    assert digest != hash_otp(
        "012345", target="other@example.com", purpose=purpose, secret="secret-a"
    )
    assert digest != hash_otp(
        "012345", target="user@example.com", purpose=purpose, secret="secret-b"
    )
