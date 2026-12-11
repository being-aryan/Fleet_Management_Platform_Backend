import hashlib
import hmac

from app.config import get_settings


def hash_pii_identifier(value: str) -> str:
    normalized = value.strip().casefold()
    secret = get_settings().pii_hash_secret.encode("utf-8")
    return hmac.new(secret, normalized.encode("utf-8"), hashlib.sha256).hexdigest()
