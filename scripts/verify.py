"""Cumulative phase gates; raw child output is never printed or saved."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class PhaseManifest:
    required_files: tuple[str, ...]
    tests: tuple[str, ...]
    schema_version: int
    wheel_resources: tuple[str, ...]


@dataclass(frozen=True)
class CommandEvidence:
    command: tuple[str, ...]
    exit_code: int
    elapsed_seconds: float
    outcome: str
    test_counts: dict[str, int] | None = None
    schema_version: int | None = None


@dataclass(frozen=True)
class GateEvidence:
    phase: int
    status: str
    missing_files: tuple[str, ...]
    commands: tuple[CommandEvidence, ...]


PHASES: Final[dict[int, PhaseManifest]] = {
    1: PhaseManifest(
        required_files=(
            ".gitignore",
            ".python-version",
            ".env.example",
            "pyproject.toml",
            "uv.lock",
            "README.md",
            "src/bhashadesk/__init__.py",
            "src/bhashadesk/settings.py",
            "src/bhashadesk/models.py",
            "src/bhashadesk/errors.py",
            "src/bhashadesk/telemetry.py",
            "src/bhashadesk/store.py",
            "src/bhashadesk/migrations/001_initial.sql",
            "tests/conftest.py",
            "scripts/verify.py",
            "scripts/smoke.py",
        ),
        tests=("tests/test_foundation.py", "tests/test_store.py"),
        schema_version=1,
        wheel_resources=("bhashadesk/migrations/001_initial.sql",),
    ),
}
PHASES[2] = PhaseManifest(
    required_files=(
        *PHASES[1].required_files,
        "src/bhashadesk/ocr.py",
        "src/bhashadesk/gstin.py",
        "src/bhashadesk/policy.py",
        "src/bhashadesk/extraction.py",
        "src/bhashadesk/providers.py",
        "src/bhashadesk/workflow.py",
    ),
    tests=(
        *PHASES[1].tests,
        "tests/test_ocr.py",
        "tests/test_policy.py",
        "tests/test_extraction.py",
    ),
    schema_version=1,
    wheel_resources=(
        *PHASES[1].wheel_resources,
        "bhashadesk/ocr.py",
        "bhashadesk/gstin.py",
        "bhashadesk/policy.py",
        "bhashadesk/extraction.py",
        "bhashadesk/providers.py",
        "bhashadesk/workflow.py",
    ),
)

PHASES[3] = PhaseManifest(
    required_files=(
        *PHASES[2].required_files,
        "src/bhashadesk/auth.py",
        "src/bhashadesk/cimd.py",
        "src/bhashadesk/metadata.py",
        "src/bhashadesk/operator_auth.py",
        "src/bhashadesk/approvals.py",
        "src/bhashadesk/mcp_gateway.py",
        "src/bhashadesk/app.py",
        "src/bhashadesk/oauth_client.py",
        "docs/architecture.md",
    ),
    tests=(
        *PHASES[2].tests,
        "tests/test_auth.py",
        "tests/test_cimd.py",
        "tests/test_approvals.py",
        "tests/test_mcp.py",
        "tests/test_oauth_client.py",
    ),
    schema_version=1,
    wheel_resources=(
        *PHASES[2].wheel_resources,
        "bhashadesk/auth.py",
        "bhashadesk/cimd.py",
        "bhashadesk/metadata.py",
        "bhashadesk/operator_auth.py",
        "bhashadesk/approvals.py",
        "bhashadesk/mcp_gateway.py",
        "bhashadesk/app.py",
        "bhashadesk/oauth_client.py",
    ),
)

WHEEL_CHECK: Final = """
import sys
from pathlib import Path
from zipfile import ZipFile
from bhashadesk import __version__

wheel = Path('artifacts/build') / f'bhashadesk-{__version__}-py3-none-any.whl'
with ZipFile(wheel) as archive:
    for resource in sys.argv[1:]:
        expected = (Path('src') / resource).read_bytes()
        assert expected.strip() and archive.read(resource) == expected
    assert 'bhashadesk/store.py' in archive.namelist()
"""


def commands_for(phase: int, manifest: PhaseManifest) -> tuple[tuple[str, ...], ...]:
    return (
        ("uv", "run", "ruff", "check", "src", "tests", "scripts"),
        ("uv", "run", "ruff", "format", "--check", "src", "tests", "scripts"),
        ("uv", "run", "mypy", "src", "scripts"),
        (
            "uv",
            "run",
            "pytest",
            *manifest.tests,
            "-q",
            "--disable-socket",
            "--allow-unix-socket",
        ),
        ("uv", "build", "--out-dir", "artifacts/build"),
        ("uv", "run", "python", "-I", "-c", WHEEL_CHECK, *manifest.wheel_resources),
        ("uv", "run", "python", "scripts/smoke.py", "--phase", str(phase)),
    )


def run_checked(command: tuple[str, ...]) -> CommandEvidence:
    started = monotonic()
    output = ""
    test_counts: dict[str, int] | None = None
    schema_version: int | None = None
    try:
        # Only parsed counts/schema and command metadata may reach evidence.
        result = subprocess.run(
            command,
            cwd=ROOT,
            check=True,
            timeout=600,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.CalledProcessError as error:
        code, outcome = error.returncode, "command_failed"
        if isinstance(error.stdout, str):
            output = error.stdout
    except subprocess.TimeoutExpired:
        code, outcome = 124, "timeout"
    except OSError:
        code, outcome = 127, "execution_unavailable"
    else:
        code, outcome = 0, "passed"
        output = result.stdout
    if command[:3] == ("uv", "run", "pytest"):
        lines = re.sub(r"\x1b\[[0-9;]*m", "", output).strip().splitlines()
        summary = lines[-1] if lines else ""
        test_counts = {
            label: int(count)
            for count, label in re.findall(
                r"(\d+) (passed|failed|skipped|xfailed|xpassed|errors?)(?=,| in |$)", summary
            )
        }
        if code == 0 and (
            not test_counts.get("passed", 0)
            or any(count for label, count in test_counts.items() if label != "passed")
        ):
            outcome = "required_tests_not_passed"
    if "scripts/smoke.py" in command and code == 0:
        try:
            report: object = json.loads(output)
        except ValueError:
            outcome = "invalid_smoke_evidence"
        else:
            if isinstance(report, dict):
                value: object = report.get("schema_version")
                if type(value) is int:
                    schema_version = value
            if schema_version is None:
                outcome = "invalid_smoke_evidence"
            if command[-1] == "3":
                security = report.get("security") if isinstance(report, dict) else None
                if not isinstance(security, dict) or any(
                    security.get(key) != expected
                    for key, expected in {
                        "strict_jwt_verification": "passed",
                        "unauthenticated_rejection": 401,
                        "actual_sdk_round_1": "input_required",
                        "forged_completion": "pending; zero ledger rows",
                        "operator_service_approval": "passed",
                        "fresh_interpreter_reopen": "passed",
                        "ledger_rows": 1,
                        "production_identity": "unverified",
                    }.items()
                ):
                    outcome = "invalid_security_smoke_evidence"
    return CommandEvidence(
        command, code, round(monotonic() - started, 3), outcome, test_counts, schema_version
    )


def write_evidence(evidence: GateEvidence) -> None:
    directory = ROOT / "artifacts" / f"phase-{evidence.phase}"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "verification.json").write_text(
        json.dumps(asdict(evidence), indent=2) + "\n", encoding="utf-8"
    )


def verify(phase: int) -> int:
    manifest = PHASES[phase]
    missing = tuple(
        name
        for name in (*manifest.required_files, *manifest.tests)
        if not (ROOT / name).is_file() or (ROOT / name).stat().st_size == 0
    )
    if missing:
        write_evidence(GateEvidence(phase, "blocked_missing_files", missing, ()))
        sys.stderr.write(f"Phase {phase} blocked: missing or empty required files:\n")
        sys.stderr.write("\n".join(missing) + "\n")
        return 1
    results: list[CommandEvidence] = []
    for command in commands_for(phase, manifest):
        result = run_checked(command)
        results.append(result)
        label = "wheel resource inspection" if "-c" in command else " ".join(command)
        print(f"{label}: exit={result.exit_code}, seconds={result.elapsed_seconds}")
        if result.test_counts is not None:
            print(f"Test counts: {json.dumps(result.test_counts, sort_keys=True)}")
        if result.schema_version is not None:
            print(f"Smoke schema version: {result.schema_version}")
        if (
            result.exit_code != 0
            or result.outcome != "passed"
            or ("scripts/smoke.py" in command and result.schema_version != manifest.schema_version)
        ):
            write_evidence(GateEvidence(phase, "failed", (), tuple(results)))
            return 1
    write_evidence(GateEvidence(phase, "passed", (), tuple(results)))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", type=int, choices=tuple(PHASES), required=True)
    arguments = parser.parse_args()
    phase: object = arguments.phase
    if not isinstance(phase, int):
        parser.error("phase must be an integer")
    try:
        return verify(phase)
    except OSError:
        sys.stderr.write("Verification failed: required files or evidence storage unavailable.\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
