"""Local provisioning and secret-safe command-line workflows."""

from __future__ import annotations

import asyncio
import os
import secrets
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated
from uuid import UUID, uuid4

import typer
from pydantic import SecretStr, ValidationError
from starlette.datastructures import Headers, UploadFile

from bhashadesk.app import Services, create_app
from bhashadesk.demo import DemoService
from bhashadesk.errors import DomainError
from bhashadesk.oauth_client import OAuthClientConfig, authorize_in_browser
from bhashadesk.operator_auth import OperatorAuth
from bhashadesk.settings import ProviderMode, Settings, load_settings, validate_server_settings
from bhashadesk.store import Store
from bhashadesk.uploads import operator_actor, receive_document, validate_document

app = typer.Typer(pretty_exceptions_enable=False)
operator_app = typer.Typer()
app.add_typer(operator_app, name="operator")


def _private(directory: Path) -> None:
    if any(path.is_symlink() for path in (directory, *directory.absolute().parents)):
        raise ValueError("Symlink storage is forbidden")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if stat.S_IMODE(directory.stat().st_mode) != 0o700 or directory.stat().st_uid != os.getuid():
        raise ValueError("Storage permissions must be 0700")


def _settings() -> Settings:
    settings = load_settings()
    return settings.model_copy(
        update={
            name: getattr(settings, name) or settings.data_dir / "keys" / filename
            for name, filename in (
                ("otp_key_file", "otp"),
                ("state_key_file", "state"),
                ("operator_pepper_file", "pepper"),
            )
        }
    )


def _fail(error: Exception) -> None:
    typer.echo("Operation failed; check input, private storage and configuration.", err=True)
    raise typer.Exit(
        4
        if isinstance(error, DomainError) and (error.retryable or error.code == "STORAGE_UNHEALTHY")
        else 2
    ) from None


@app.command("init")
def initialize() -> None:
    try:
        settings = _settings()
        _private(settings.data_dir)
        for path in (settings.otp_key_file, settings.state_key_file, settings.operator_pepper_file):
            if path is None:
                raise ValueError("Missing key path")
            _private(path.parent)
            if path.exists():
                if (
                    path.is_symlink()
                    or not stat.S_ISREG(path.stat().st_mode)
                    or path.stat().st_uid != os.getuid()
                    or stat.S_IMODE(path.stat().st_mode) != 0o600
                    or len(path.read_bytes()) != 32
                ):
                    raise ValueError("Unsafe existing key")
            else:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(secrets.token_bytes(32))
        Store(settings.data_dir / "bhashadesk.sqlite3").initialize()
        typer.echo("Initialized private storage and keys.")
    except (OSError, ValueError, DomainError) as error:
        _fail(error)


@operator_app.command("create")
def create_operator(
    username: Annotated[str, typer.Option("--username")],
    workspace: Annotated[UUID, typer.Option("--workspace")],
    password_fd: Annotated[int | None, typer.Option("--password-fd")] = None,
) -> None:
    try:
        settings = _settings()
        if password_fd is None:
            password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
        else:
            information = os.fstat(password_fd)
            if (
                not stat.S_ISREG(information.st_mode)
                or information.st_mode & 0o077
                or information.st_uid != os.getuid()
            ):
                raise ValueError("Use a protected regular password file descriptor")
            with os.fdopen(os.dup(password_fd), "r") as stream:
                password = stream.read(1025).rstrip("\n")
        auth = OperatorAuth(Store(settings.data_dir / "bhashadesk.sqlite3"), settings)
        auth.create_operator(username, SecretStr(password), workspace)
        typer.echo("Operator created.")
    except (OSError, ValueError, DomainError) as error:
        _fail(error)


@app.command("serve")
def serve() -> None:
    import uvicorn

    try:
        settings = _settings()
        validate_server_settings(settings)
        uvicorn.run(
            create_app(settings), host=settings.bind_host, port=8000, workers=1, access_log=False
        )
    except (OSError, ValueError, DomainError) as error:
        _fail(error)


def _offline_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        provider_mode=ProviderMode.OFFLINE,
        oauth_workspace_ids=(uuid4(),),
        demo_enabled=True,
    )
    keys = root / "keys"
    keys.mkdir(mode=0o700)
    paths = [keys / name for name in ("otp", "state", "pepper")]
    for key in paths:
        key.write_bytes(secrets.token_bytes(32))
        key.chmod(0o600)
    settings = settings.model_copy(
        update=dict(
            zip(("otp_key_file", "state_key_file", "operator_pepper_file"), paths, strict=True)
        )
    )
    return settings


async def _offline(path: Path | None) -> tuple[str, int]:
    temporary = await asyncio.to_thread(TemporaryDirectory, prefix="bhashadesk-cli-")
    try:
        root = await asyncio.to_thread(Path(temporary.name).resolve)
        settings = await asyncio.to_thread(_offline_settings, root)
        services = Services.compose(settings)
        await asyncio.to_thread(services.store.initialize)
        password = SecretStr(secrets.token_urlsafe(32))
        await asyncio.to_thread(
            services.operators.create_operator,
            "local-cli",
            password,
            settings.oauth_workspace_ids[0],
        )
        session = await services.operators.login("local-cli", password, "127.0.0.1")
        if path is None:
            result = await asyncio.to_thread(
                DemoService(services.store, settings).start, session.principal
            )
            return result.model_dump_json(), 0

        def read() -> bytes:
            with path.open("rb") as stream:
                data = stream.read(10_000_001)
            if len(data) > 10_000_000:
                raise ValueError("Receipt exceeds the byte limit")
            return data

        data = await asyncio.to_thread(read)
        media = next(
            (
                kind
                for magic, kind in (
                    (b"%PDF-", "application/pdf"),
                    (b"\x89PNG", "image/png"),
                    (b"\xff\xd8", "image/jpeg"),
                    (b"RIFF", "image/webp"),
                )
                if data.startswith(magic)
            ),
            "",
        )
        await asyncio.to_thread(validate_document, data, media)
        from io import BytesIO

        upload = UploadFile(
            BytesIO(data), filename=path.name, headers=Headers({"content-type": media})
        )
        try:
            record = await receive_document(upload, session.principal, services)
            audit = await services.workflow.audit_document(
                operator_actor(session.principal), record.document_id
            )
            return audit.model_dump_json(), 0 if audit.status.value == "PASS" else 3
        finally:
            await upload.close()
            await services.aclose()
    finally:
        await asyncio.to_thread(temporary.cleanup)


@app.command("audit")
def audit(path: Path, offline: Annotated[bool, typer.Option("--offline")] = False) -> None:
    try:
        if not offline:
            raise ValueError("Choose --offline explicitly")
        output, status = asyncio.run(_offline(path))
        typer.echo(output)
        raise typer.Exit(status)
    except (OSError, ValueError, DomainError) as error:
        _fail(error)


@app.command("demo")
def demo(offline: Annotated[bool, typer.Option("--offline")] = False) -> None:
    try:
        if not offline:
            raise ValueError("Choose --offline explicitly")
        output, status = asyncio.run(_offline(None))
        typer.echo(output)
        raise typer.Exit(status)
    except (OSError, ValueError, DomainError) as error:
        _fail(error)


@app.command("oauth-check")
def oauth_check(client_id: Annotated[str, typer.Option("--client-id")]) -> None:
    try:
        settings = _settings()
        if not settings.oauth_issuer or not settings.oauth_audience:
            raise ValueError("Configure issuer and resource")
        config = OAuthClientConfig(
            issuer=settings.oauth_issuer,
            resource=settings.oauth_audience,
            client_id=client_id,
            redirect_uri="http://127.0.0.1:0/callback",
            allow_dynamic_loopback_port=True,
        )
        asyncio.run(authorize_in_browser(config))
        typer.echo("OAuth exchange verified; token discarded.")
    except (OSError, ValueError, DomainError, ValidationError) as error:
        _fail(error)
