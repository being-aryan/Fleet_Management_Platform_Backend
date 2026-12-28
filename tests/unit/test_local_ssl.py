from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.config import Settings
from scripts.local_https import build_openssl_command, ensure_local_certificates, resolve_ssl_paths


def test_settings_rejects_partial_ssl_configuration() -> None:
    with pytest.raises(ValidationError, match="SSL_CERTFILE and SSL_KEYFILE"):
        Settings(ssl_certfile="certs/localhost-cert.pem", ssl_keyfile=None)

    with pytest.raises(ValidationError, match="SSL_CERTFILE and SSL_KEYFILE"):
        Settings(ssl_certfile=None, ssl_keyfile="certs/localhost-key.pem")

    cfg = Settings(
        ssl_certfile="  certs/localhost-cert.pem  ",
        ssl_keyfile=" certs/localhost-key.pem ",
    )
    assert cfg.ssl_certfile == "certs/localhost-cert.pem"
    assert cfg.ssl_keyfile == "certs/localhost-key.pem"


def test_ensure_local_certificates_generates_cert_and_restricted_key(tmp_path: Path) -> None:
    cert_file = tmp_path / "certs" / "localhost-cert.pem"
    key_file = tmp_path / "certs" / "localhost-key.pem"

    cmd = build_openssl_command(cert_file, key_file, days=30)
    assert "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:::1" in cmd

    out_cert, out_key = ensure_local_certificates(cert_file, key_file)
    assert out_cert.is_file()
    assert out_key.is_file()
    assert "BEGIN CERTIFICATE" in out_cert.read_text(encoding="utf-8")
    assert "BEGIN PRIVATE KEY" in out_key.read_text(encoding="utf-8")
    assert (out_key.stat().st_mode & 0o777) == 0o600


def test_resolve_ssl_paths_validates_missing_configured_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "scripts.local_https.get_settings",
        lambda: SimpleNamespace(
            ssl_certfile=str(tmp_path / "missing-cert.pem"),
            ssl_keyfile=str(tmp_path / "missing-key.pem"),
        ),
    )
    with pytest.raises(FileNotFoundError, match="Configured SSL files not found"):
        resolve_ssl_paths()
