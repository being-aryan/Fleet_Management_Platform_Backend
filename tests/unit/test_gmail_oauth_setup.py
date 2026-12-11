from pathlib import Path

import pytest

from scripts import setup_gmail_oauth


def test_refresh_token_is_saved_without_echoing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "APP_NAME=Vehicle Rental Platform API\nGMAIL_OAUTH_REFRESH_TOKEN=\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(setup_gmail_oauth, "ENV_PATH", env_path)

    setup_gmail_oauth.save_refresh_token("refresh-token-value")

    content = env_path.read_text(encoding="utf-8")
    assert "GMAIL_OAUTH_REFRESH_TOKEN=refresh-token-value" in content
    assert env_path.stat().st_mode & 0o777 == 0o600
