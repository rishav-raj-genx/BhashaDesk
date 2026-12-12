"""Export the actual route schema without starting lifespan or a listener."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import UUID

from bhashadesk.app import create_app
from bhashadesk.settings import AuthMode, Environment, ProviderMode, Settings


def export(output: Path) -> None:
    settings = Settings(
        _env_file=None,
        _env_prefix="BH_OPENAPI_EXPORT_",
        env=Environment.TEST,
        auth_mode=AuthMode.STRICT_OAUTH,
        bind_host="127.0.0.1",
        provider_mode=ProviderMode.OFFLINE,
        cloud_text_consent=False,
        gemini_api_key=None,
        groq_api_key=None,
        public_base_url="https://backend.example.test",
        console_base_url="https://console.example.test",
        allowed_hosts=("backend.example.test",),
        allowed_origins=("https://console.example.test",),
        oauth_issuer="https://issuer.example.test",
        oauth_audience="https://backend.example.test/mcp",
        oauth_jwks_url="https://issuer.example.test/jwks",
        oauth_workspace_ids=(UUID("00000000-0000-4000-8000-000000000001"),),
        registered_client_ids=("schema-export",),
    )
    # create_app is side-effect-free; strict listener validation remains in lifespan.
    schema = create_app(settings).openapi()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(schema, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    output: object = arguments.output
    if not isinstance(output, Path):
        parser.error("Output must be a path.")
    try:
        export(output)
    except (OSError, ValueError):
        parser.exit(2, "OpenAPI export failed; check output path and schema configuration.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
