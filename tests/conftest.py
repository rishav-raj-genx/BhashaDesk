from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from bhashadesk import telemetry
from bhashadesk.settings import Settings


@pytest.fixture(autouse=True)
def isolated_foundation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> Iterator[None]:
    for name in tuple(os.environ):
        if name.startswith("BH_") or name in {"GEMINI_API_KEY", "GROQ_API_KEY"}:
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(telemetry, "_adapter_checked", False)
    monkeypatch.setattr(telemetry, "_adapter", None)
    monkeypatch.setattr(telemetry, "_warned", False)
    token = telemetry._context.set(None)
    caplog.set_level(logging.INFO, logger="bhashadesk.telemetry")
    yield
    telemetry._context.reset(token)


@pytest.fixture
def server_settings(tmp_path: Path) -> Settings:
    directory = tmp_path / "keys"
    directory.mkdir(mode=0o700)
    paths: list[Path] = []
    for index, name in enumerate(("otp", "state", "pepper"), start=1):
        path = directory / name
        path.write_bytes(bytes([index]) * 32)
        path.chmod(0o600)
        paths.append(path)
    return Settings.model_validate(
        {
            "public_base_url": "https://backend.example.test",
            "console_base_url": "https://console.example.test",
            "allowed_hosts": ["backend.example.test"],
            "allowed_origins": ["https://console.example.test"],
            "oauth_issuer": "https://issuer.example.test",
            "oauth_audience": "bhashadesk-resource",
            "oauth_jwks_url": "https://issuer.example.test/jwks",
            "oauth_workspace_ids": [uuid4()],
            "otp_key_file": paths[0],
            "state_key_file": paths[1],
            "operator_pepper_file": paths[2],
        }
    )
