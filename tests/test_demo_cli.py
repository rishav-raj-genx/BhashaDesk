from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_api import ApiRig, api
from typer.testing import CliRunner

from bhashadesk.cli import app
from bhashadesk.demo import DemoRun, generate_receipts
from bhashadesk.gstin import validate_gstin
from bhashadesk.settings import Settings

__all__ = ["api"]


def test_reproducible_fixtures(tmp_path: Path) -> None:
    first = generate_receipts(tmp_path / "a")
    second = generate_receipts(tmp_path / "b")
    assert first == second
    assert validate_gstin("99AAAAA0000A1ZR").valid
    assert first.receipts[0].gstin == "99AAAAA0000A1ZR"
    for name in [*(item.filename for item in first.receipts), "manifest.json"]:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


def test_cli_init_permissions_and_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("BH_DATA_DIR", str(root))
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    before = {p.name: p.read_bytes() for p in (root / "keys").iterdir()}
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert {p.name: p.read_bytes() for p in (root / "keys").iterdir()} == before
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in (root / "keys").iterdir())


@pytest.mark.asyncio
async def test_four_real_receipts_and_isolated_demo_store(api: ApiRig) -> None:
    api.services.settings = api.services.settings.model_copy(update={"demo_enabled": True})
    import json
    import platform
    from time import monotonic

    started = monotonic()
    response = await api.http.post("/api/v1/demo/runs")
    elapsed = monotonic() - started
    assert response.status_code == 200, response.text
    evidence = (await asyncio.to_thread(Path(__file__).resolve)).parents[
        1
    ] / "artifacts/phase-4/demo-timing.json"
    await asyncio.to_thread(evidence.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(
        evidence.write_text,
        json.dumps(
            {
                "authenticated_request_seconds": elapsed,
                "machine": platform.machine(),
                "platform": platform.platform(),
                "providers": "offline",
                "target_seconds": 15,
            },
            indent=2,
        )
        + "\n",
    )
    assert elapsed <= 15
    run = DemoRun.model_validate(response.json())
    assert len(run.cards) == 4
    assert [str((card.invoice or card.candidate).total) for card in run.cards] == [
        "1416.00",
        "3068.00",
        "1400.00",
        "15000.01",
    ]
    for card, expected in zip(
        run.cards[1:], ("GSTIN_REQUIRED", "ARITHMETIC_MISMATCH", "BILL_CAP_EXCEEDED"), strict=True
    ):
        assert expected in {issue.code.value for issue in card.issues}
    assert "code" not in response.json() and "debugPreviewCode" not in response.text
    headers = {"X-Demo-Run": str(run.run_id)}
    pending = await api.http.get("/api/v1/elicitations/pending", headers=headers)
    assert pending.status_code == 200, pending.text
    ticket = pending.json()["tickets"][0]
    result = await api.http.post(
        f"/api/v1/elicitations/{run.ticket.ticket_id}/approve",
        headers={**headers, "Idempotency-Key": ticket["idempotency_key"]},
        json={"code": ticket["code"], "confirmed": True},
    )
    assert result.status_code == 200, result.text
    assert len((await api.http.get("/api/v1/ledger", headers=headers)).json()["entries"]) == 1
    assert (await api.http.get("/api/v1/ledger")).json()["entries"] == []
    assert (await api.http.get(f"/api/v1/demo/runs/{run.run_id}")).status_code == 200
    with api.services.store.connection() as connection:
        assert connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == 0


@pytest.mark.allow_hosts(["127.0.0.1"])
@pytest.mark.asyncio
async def test_real_http_restart_smoke(api: ApiRig) -> None:
    import socket
    import threading
    import time

    import httpx
    import uvicorn

    from bhashadesk.app import create_app

    def exercise() -> None:
        with socket.socket() as bound:
            bound.bind(("127.0.0.1", 0))
            port = bound.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        settings = api.services.settings.model_copy(
            update={
                "public_base_url": base,
                "allowed_hosts": ("127.0.0.1",),
                "demo_enabled": True,
            }
        )
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings),
                host="127.0.0.1",
                port=port,
                log_level="critical",
                access_log=False,
            )
        )
        thread = threading.Thread(target=server.run)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.02)
            with httpx.Client(base_url=base, timeout=30) as client:
                login = client.post(
                    "/api/v1/operator/login",
                    json={"username": "operator-one", "password": "synthetic operator passphrase"},
                )
                assert login.status_code == 200
                client.headers["Authorization"] = "Bearer " + login.json()["token"]
                upload = client.post(
                    "/api/v1/documents",
                    files={"file": ("pass.pdf", receipt_bytes(), "application/pdf")},
                )
                assert upload.status_code == 201
                document = upload.json()["document_id"]
                assert client.post(f"/api/v1/documents/{document}/audit").json()["status"] == "PASS"
                key = "http-smoke-submit-0001"
                ticket = client.post(
                    f"/api/v1/documents/{document}/submit", headers={"Idempotency-Key": key}
                ).json()
                pending = client.get("/api/v1/elicitations/pending").json()["tickets"][0]
                code = pending["code"]
                path = f"/api/v1/elicitations/{ticket['ticket_id']}/approve"
                wrong = "1000" if code != "1000" else "1001"
                assert (
                    client.post(
                        path,
                        json={"code": wrong, "confirmed": True},
                        headers={"Idempotency-Key": key},
                    ).status_code
                    == 422
                )
                from bhashadesk.store import Store

                reopened = Store(api.services.store.path)
                reopened.initialize()
                with reopened.connection() as connection:
                    assert (
                        connection.execute("SELECT attempts FROM approval_tickets").fetchone()[0]
                        == 1
                    )
                assert (
                    client.post(
                        path,
                        json={"code": code, "confirmed": True},
                        headers={"Idempotency-Key": key},
                    ).status_code
                    == 200
                )
                assert client.post("/api/v1/demo/runs").status_code == 200
        finally:
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive()
        import subprocess
        import sys

        subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "from bhashadesk.store import Store; from pathlib import Path; import sys; "
                "store=Store(Path(sys.argv[1])); store.initialize(); "
                "c=store.connection(); db=c.__enter__(); "
                "assert db.execute('SELECT count(*) FROM ledger_entries').fetchone()[0]==1; "
                "c.__exit__(None,None,None)",
                str(api.services.store.path),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )

    await asyncio.to_thread(exercise)


def receipt_bytes() -> bytes:
    from test_api import receipt

    return receipt()


def test_cli_real_offline_audit_and_demo(tmp_path: Path) -> None:
    manifest = generate_receipts(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        app, ["audit", str(tmp_path / manifest.receipts[0].filename), "--offline"]
    )
    assert result.exit_code == 0, result.output
    assert '"status":"PASS"' in result.output and "debugPreviewCode" not in result.output
    result = runner.invoke(
        app, ["audit", str(tmp_path / manifest.receipts[1].filename), "--offline"]
    )
    assert result.exit_code == 3 and "GSTIN_REQUIRED" in result.output
    result = runner.invoke(app, ["demo", "--offline"])
    assert result.exit_code == 0, result.output
    import json

    parsed = json.loads(result.output)
    assert "code" not in parsed["ticket"] and "debugPreviewCode" not in result.output


@pytest.mark.asyncio
async def test_demo_limits_session_binding_and_expiry(api: ApiRig) -> None:
    from time import time

    from pydantic import SecretStr

    api.services.settings = api.services.settings.model_copy(update={"demo_enabled": True})
    first = await api.http.post("/api/v1/demo/runs")
    assert first.status_code == 200
    run = first.json()["run_id"]
    assert (await api.http.post("/api/v1/demo/runs")).status_code == 200
    assert (await api.http.post("/api/v1/demo/runs")).status_code == 429
    session = await api.services.operators.login(
        "operator-one", SecretStr("synthetic operator passphrase"), "127.0.0.1"
    )
    response = await api.http.get(
        "/api/v1/elicitations/pending",
        headers={"Authorization": "Bearer " + session.token.get_secret_value(), "X-Demo-Run": run},
    )
    assert response.status_code == 403
    with api.services.store.transaction() as connection:
        connection.execute(
            "UPDATE demo_runs SET created_at=?,expires_at=? WHERE run_id=?",
            (int(time()) - 1801, int(time()) - 1, run),
        )
    assert (await api.http.get("/api/v1/demo/runs/" + run)).status_code == 404
    assert (await api.http.post("/api/v1/demo/runs")).status_code == 200
    assert not (api.services.settings.data_dir / "demo" / run.replace("-", "")).exists()


def test_cli_operator_hidden_password_and_unsafe_key_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uuid import uuid4

    root = tmp_path / "private"
    workspace = uuid4()
    monkeypatch.setenv("BH_DATA_DIR", str(root))
    monkeypatch.setenv("BH_OAUTH_WORKSPACE_IDS", '["' + str(workspace) + '"]')
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    password = "synthetic cli operator password"
    result = runner.invoke(
        app,
        ["operator", "create", "--username", "cli-reviewer", "--workspace", str(workspace)],
        input=password + "\n" + password + "\n",
    )
    assert result.exit_code == 0, result.output
    assert password not in result.output
    key = root / "keys" / "otp"
    before = key.read_bytes()
    key.chmod(0o644)
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 2
    assert key.read_bytes() == before
    key.chmod(0o600)


@pytest.mark.asyncio
async def test_demo_directory_failure_does_not_consume_capacity(
    api: ApiRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bhashadesk.demo import DemoService

    settings = api.services.settings.model_copy(update={"demo_enabled": True})
    original = Path.mkdir

    def failed(
        directory: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        if directory.parent.name == "demo":
            raise PermissionError("injected directory failure")
        original(directory, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", failed)
    with pytest.raises(PermissionError):
        await asyncio.to_thread(DemoService(api.services.store, settings).start, api.operator)
    with api.services.store.connection() as connection:
        assert (
            connection.execute("SELECT count(*) FROM demo_runs WHERE status='RUNNING'").fetchone()[
                0
            ]
            == 0
        )


def test_cli_listener_disables_raw_access_logs(
    server_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn
    from fastapi import FastAPI

    from bhashadesk import cli

    calls: list[bool] = []

    def run(application: FastAPI, *, host: str, port: int, workers: int, access_log: bool) -> None:
        assert workers == 1 and not access_log
        calls.append(True)

    monkeypatch.setattr(cli, "_settings", lambda: server_settings)
    monkeypatch.setattr(uvicorn, "run", run)
    assert CliRunner().invoke(app, ["serve"]).exit_code == 0
    assert calls == [True]
