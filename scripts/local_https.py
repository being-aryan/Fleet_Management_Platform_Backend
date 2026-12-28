"""Generate local self-signed TLS certificates and start Uvicorn over HTTPS/WSS."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from pathlib import Path

import uvicorn

from app.config import get_settings

DEFAULT_CERT_DIR = Path("certs")
DEFAULT_CERT_FILE = DEFAULT_CERT_DIR / "localhost-cert.pem"
DEFAULT_KEY_FILE = DEFAULT_CERT_DIR / "localhost-key.pem"


def build_openssl_command(cert_file: Path, key_file: Path, *, days: int = 365) -> list[str]:
    """Return the OpenSSL command to generate a SAN-enabled localhost certificate."""
    return [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-sha256",
        "-keyout",
        str(key_file),
        "-out",
        str(cert_file),
        "-days",
        str(days),
        "-subj",
        "/CN=localhost",
        "-addext",
        "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:::1",
    ]


def ensure_local_certificates(
    cert_file: Path = DEFAULT_CERT_FILE,
    key_file: Path = DEFAULT_KEY_FILE,
    *,
    force: bool = False,
) -> tuple[Path, Path]:
    """Ensure local TLS certificate and private key exist on disk, creating them if needed."""
    if cert_file.exists() and key_file.exists() and not force:
        return cert_file, key_file

    if shutil.which("openssl") is None:
        raise RuntimeError("OpenSSL CLI was not found on PATH; install OpenSSL or use mkcert")

    cert_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(build_openssl_command(cert_file, key_file), check=True)
    os.chmod(key_file, 0o600)
    return cert_file, key_file


def resolve_ssl_paths(*, force_regen: bool = False) -> tuple[Path, Path]:
    """Resolve configured SSL cert/key paths or generate local dev certificates."""
    settings = get_settings()
    if settings.ssl_certfile and settings.ssl_keyfile:
        cert_path = Path(settings.ssl_certfile)
        key_path = Path(settings.ssl_keyfile)
        if not cert_path.is_file() or not key_path.is_file():
            raise FileNotFoundError(
                f"Configured SSL files not found: cert={cert_path}, key={key_path}"
            )
        return cert_path, key_path
    return ensure_local_certificates(force=force_regen)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Fleet API locally with HTTPS/TLS enabled.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for dev")
    parser.add_argument(
        "--certs-only",
        action="store_true",
        help=(
            "Only generate certs/localhost-cert.pem and certs/localhost-key.pem "
            "without starting the server"
        ),
    )
    parser.add_argument(
        "--force-regen",
        action="store_true",
        help="Regenerate local certificate and private key even if already present",
    )
    args = parser.parse_args()

    cert_path, key_path = resolve_ssl_paths(force_regen=args.force_regen)
    if args.certs_only:
        print(f"TLS certificate ready: {cert_path}")
        print(f"TLS private key ready: {key_path}")
        return

    print(
        f"Starting HTTPS server at https://{args.host}:{args.port} (WSS at wss://{args.host}:{args.port})"
    )
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        ssl_certfile=str(cert_path),
        ssl_keyfile=str(key_path),
        server_header=False,
    )


if __name__ == "__main__":
    main()
