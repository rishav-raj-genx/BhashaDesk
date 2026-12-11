"""Configuration parsing is offline; listener validation is explicit and synchronous."""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from enum import StrEnum
from pathlib import Path
from typing import Self
from urllib.parse import SplitResult, urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from bhashadesk.errors import ConfigurationError


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class AuthMode(StrEnum):
    STRICT_OAUTH = "strict_oauth"
    DEV_BYPASS = "dev_bypass"


class ProviderMode(StrEnum):
    OFFLINE = "offline"
    FREE_TIER = "free_tier"


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url(value: str) -> SplitResult:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid configured URL") from None
    if (
        len(value) > 2048
        or any(character.isspace() or ord(character) < 32 for character in value)
        or "\\" in value
        or "*" in value
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.query
        or port == 0
    ):
        raise ValueError("Invalid configured URL")
    if parsed.scheme != "https" and not _loopback(parsed.hostname):
        raise ValueError("Non-loopback URLs require HTTPS")
    return parsed


def _host(value: str) -> str:
    if value.startswith("[") != value.endswith("]"):
        raise ValueError("Allowed hosts must have balanced address brackets")
    host = value.removeprefix("[").removesuffix("]")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if len(host) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        ):
            raise ValueError("Allowed hosts must be explicit hostnames or IP addresses") from None
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BH_",
        env_file=None,
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    env: Environment = Environment.DEVELOPMENT
    auth_mode: AuthMode = AuthMode.STRICT_OAUTH
    bind_host: str = "127.0.0.1"
    data_dir: Path = Path("var")
    public_base_url: str | None = None
    console_base_url: str | None = None
    allowed_origins: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = ()
    oauth_issuer: str | None = None
    oauth_audience: str | None = Field(default=None, min_length=1, max_length=2048)
    oauth_jwks_url: str | None = None
    oauth_workspace_ids: tuple[UUID, ...] = ()
    registered_client_ids: tuple[str, ...] = ()
    otp_key_file: Path | None = Field(default=None, repr=False)
    state_key_file: Path | None = Field(default=None, repr=False)
    operator_pepper_file: Path | None = Field(default=None, repr=False)
    provider_mode: ProviderMode = ProviderMode.OFFLINE
    cloud_text_consent: bool = False
    demo_enabled: bool = False
    ocr_timeout_seconds: float = Field(default=30.0, gt=0, le=30, allow_inf_nan=False)
    ocr_model_dir: Path | None = None
    gemini_api_key: SecretStr | None = Field(
        default=None, validation_alias="GEMINI_API_KEY", repr=False
    )
    groq_api_key: SecretStr | None = Field(
        default=None, validation_alias="GROQ_API_KEY", repr=False
    )

    @field_validator("bind_host")
    @classmethod
    def validate_bind(cls, value: str) -> str:
        try:
            ipaddress.ip_address(value)
        except ValueError:
            raise ValueError("Bind host must be a literal IP address") from None
        return value

    @field_validator("public_base_url", "console_base_url", "oauth_issuer", "oauth_jwks_url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is not None:
            _url(value)
        return value

    @field_validator("allowed_origins")
    @classmethod
    def validate_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            if _url(value).path:
                raise ValueError("Origins must not contain paths, including a trailing slash")
        return values

    @field_validator("allowed_hosts")
    @classmethod
    def validate_hosts(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_host(value) for value in values)

    @field_validator("oauth_audience")
    @classmethod
    def validate_audience(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or value != value.strip()):
            raise ValueError("Audience must be nonempty and exact")
        return value

    @field_validator("registered_client_ids")
    @classmethod
    def validate_clients(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(
            not value or len(value) > 2048 or any(ord(char) <= 32 for char in value)
            for value in values
        ):
            raise ValueError("Registered client IDs must be bounded nonempty identifiers")
        return values

    @model_validator(mode="after")
    def safe_modes(self) -> Self:
        if self.provider_mode == ProviderMode.FREE_TIER and not self.cloud_text_consent:
            raise ValueError("Cloud text providers require explicit consent")
        if self.auth_mode == AuthMode.DEV_BYPASS and (
            self.env == Environment.PRODUCTION or not _loopback(self.bind_host)
        ):
            raise ValueError("Development bypass requires a nonproduction loopback bind")
        if self.env == Environment.PRODUCTION:
            for value in (
                self.public_base_url,
                self.console_base_url,
                self.oauth_issuer,
                self.oauth_jwks_url,
                *self.allowed_origins,
            ):
                if value is not None and _url(value).scheme != "https":
                    raise ValueError("Production URLs require HTTPS")
        return self


def load_settings() -> Settings:
    """Read configuration only when called; parsing never opens keys or contacts an issuer."""
    return Settings(_env_file=".env")


def _read_key(path: Path) -> bytes:
    """Read a 32-byte raw key without following a final symlink or accepting unsafe modes."""
    try:
        parent = path.parent.stat()
        if (
            path.is_symlink()
            or any(parent.is_symlink() for parent in path.absolute().parents)
            or parent.st_uid != os.getuid()
            or stat.S_IMODE(parent.st_mode) != 0o700
        ):
            raise ConfigurationError("Secret files require an owner-only 0700 directory.")
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or stat.S_IMODE(metadata.st_mode) != 0o600
                or metadata.st_nlink != 1
            ):
                raise ConfigurationError("Secret files require regular owner-only 0600 files.")
            key = stream.read(33)
    except OSError:
        raise ConfigurationError("A configured secret file is missing or unreadable.") from None
    if len(key) != 32:
        raise ConfigurationError("Each secret file must contain exactly 32 random raw bytes.")
    return key


def validate_server_settings(settings: Settings) -> None:
    """Startup prerequisites only; request peer/Host/Origin checks belong to the transport.

    Call from a worker when starting an async listener: key validation performs file I/O.
    Demo enablement never grants permission to access the real ledger.
    """
    if not settings.public_base_url or not settings.console_base_url:
        raise ConfigurationError("Configure backend and console base URLs before listener startup.")
    public = _url(settings.public_base_url)
    console = _url(settings.console_base_url)
    console_origin = f"{console.scheme}://{console.netloc}"
    public_host = public.hostname
    if (
        not settings.allowed_hosts
        or not settings.allowed_origins
        or public_host not in tuple(host.strip("[]") for host in settings.allowed_hosts)
        or console_origin not in settings.allowed_origins
    ):
        raise ConfigurationError("Configure explicit backend hosts and the trusted console origin.")
    if not settings.oauth_workspace_ids:
        raise ConfigurationError("Configure an explicit UUID workspace allowlist.")
    if settings.auth_mode == AuthMode.STRICT_OAUTH:
        if not settings.oauth_issuer or not settings.oauth_audience or not settings.oauth_jwks_url:
            raise ConfigurationError(
                "Strict OAuth requires issuer, resource audience and JWKS URL."
            )
        if any(
            _url(value).scheme != "https"
            for value in (settings.oauth_issuer, settings.oauth_jwks_url)
        ):
            raise ConfigurationError("Strict OAuth issuer and JWKS URLs require HTTPS.")
    elif any(
        not _loopback(host)
        for host in (
            public_host or "",
            console.hostname or "",
            *(host.strip("[]") for host in settings.allowed_hosts),
            *(_url(origin).hostname or "" for origin in settings.allowed_origins),
        )
    ):
        raise ConfigurationError("Development bypass requires only loopback hosts and origins.")
    paths = (settings.otp_key_file, settings.state_key_file, settings.operator_pepper_file)
    if any(path is None for path in paths):
        raise ConfigurationError("Configure OTP, state and operator pepper secret files.")
    keys = tuple(_read_key(path) for path in paths if path is not None)
    if len(set(keys)) != 3:
        raise ConfigurationError("OTP, state and operator pepper must use distinct secret values.")
