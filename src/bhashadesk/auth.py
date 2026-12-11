"""Strict resource-server access tokens, separate from operator credentials."""

from __future__ import annotations

import asyncio
import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, EllipticCurvePublicKey
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import HTTPException, Request
from jwt.utils import base64url_decode
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from bhashadesk.cimd import (
    ClientMetadataFetcher,
    MetadataError,
    PublicJsonFetcher,
    json_object,
    public_hostname,
)
from bhashadesk.errors import AuthorizationError, ConfigurationError, DomainError
from bhashadesk.metadata import bearer_challenge
from bhashadesk.models import Principal
from bhashadesk.settings import AuthMode, Environment, Settings, load_settings

JWKS_TTL = 300.0
MAX_TOKEN = 16_384
BoundedString = Annotated[str, Field(min_length=1, max_length=256)]


class AuthenticationError(DomainError):
    def __init__(self) -> None:
        super().__init__("INVALID_ACCESS_TOKEN", "A valid resource access token is required.")


class _Header(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    alg: Literal["RS256", "ES256"]
    typ: Literal["at+jwt"]
    kid: BoundedString


class _Claims(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, hide_input_in_errors=True)
    iss: Annotated[str, Field(min_length=1, max_length=2048)]
    aud: Annotated[str, Field(min_length=1, max_length=2048)]
    sub: BoundedString
    exp: Annotated[int, Field(ge=0, le=253402300799)]
    iat: Annotated[int, Field(ge=0, le=253402300799)]
    nbf: Annotated[int, Field(ge=0, le=253402300799)] | None = None
    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    workspace_id: Annotated[str, Field(min_length=36, max_length=36)]
    scope: Annotated[str, Field(max_length=2048)]


class _Jwk(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, hide_input_in_errors=True)
    kid: BoundedString
    kty: Literal["RSA", "EC"]
    alg: Literal["RS256", "ES256"] | None = None
    use: Literal["sig"] | None = None
    key_ops: tuple[Literal["verify"], ...] | None = None
    n: str | None = None
    e: str | None = None
    x: str | None = None
    y: str | None = None
    crv: Literal["P-256"] | None = None

    @model_validator(mode="after")
    def key_binding(self) -> _Jwk:
        if self.key_ops is not None and self.key_ops != ("verify",):
            raise ValueError("JWK does not permit signature verification")
        if self.kty == "RSA":
            if not self.n or not self.e or self.alg not in (None, "RS256"):
                raise ValueError("Invalid RSA signing key")
        elif not self.x or not self.y or self.crv != "P-256" or self.alg not in (None, "ES256"):
            raise ValueError("Invalid EC signing key")
        return self


class _Jwks(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    keys: Annotated[tuple[_Jwk, ...], Field(min_length=1, max_length=32)]


@dataclass(frozen=True)
class VerificationKey:
    kid: str
    algorithm: Literal["RS256", "ES256"]
    key: RSAPublicKey | EllipticCurvePublicKey


def _parse_keys(data: bytes) -> tuple[VerificationKey, ...]:
    try:
        json_object(data)
        jwks = _Jwks.model_validate_json(data)
        if len({item.kid for item in jwks.keys}) != len(jwks.keys):
            raise ValueError("Ambiguous signing key ID")
        keys: list[VerificationKey] = []
        for item in jwks.keys:
            algorithm: Literal["RS256", "ES256"] = "RS256" if item.kty == "RSA" else "ES256"
            key: object = jwt.PyJWK.from_dict(
                item.model_dump(exclude_none=True), algorithm=algorithm
            ).key
            if isinstance(key, RSAPublicKey):
                if not 2048 <= key.key_size <= 8192:
                    raise ValueError("Invalid RSA size")
            elif isinstance(key, EllipticCurvePublicKey):
                if not isinstance(key.curve, SECP256R1):
                    raise ValueError("Invalid EC curve")
            else:
                raise ValueError("Invalid public key")
            keys.append(VerificationKey(item.kid, algorithm, key))
        return tuple(keys)
    except (ValueError, jwt.PyJWTError, MetadataError):
        raise AuthenticationError() from None


def _header(token: str) -> _Header:
    try:
        if not token or len(token) > MAX_TOKEN or len(token.split(".")) != 3:
            raise ValueError("Invalid token encoding")
        encoded_header, payload, _signature = token.split(".")
        if not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in token.split(".")):
            raise ValueError("Invalid token encoding")
        raw = base64url_decode(encoded_header.encode("ascii"))
        json_object(raw)
        _Claims.model_validate(json_object(base64url_decode(payload.encode("ascii"))))
        return _Header.model_validate_json(raw)
    except (ValueError, jwt.PyJWTError, MetadataError):
        raise AuthenticationError() from None


def _verify(token: str, key: VerificationKey, settings: Settings) -> _Claims:
    try:
        raw: object = jwt.decode(
            token,
            key.key,
            algorithms=[key.algorithm],
            issuer=settings.oauth_issuer,
            audience=settings.oauth_audience,
            leeway=30,
            options={
                "require": [
                    "iss",
                    "aud",
                    "sub",
                    "exp",
                    "iat",
                    "client_id",
                    "workspace_id",
                    "scope",
                ],
                "strict_aud": True,
            },
        )
        claims = _Claims.model_validate(raw)
        if (
            claims.iss != settings.oauth_issuer
            or claims.aud != settings.oauth_audience
            or not claims.sub.strip()
            or claims.sub != claims.sub.strip()
            or any(ord(char) <= 32 for char in claims.client_id)
            or claims.exp <= claims.iat
            or (claims.nbf is not None and claims.nbf >= claims.exp)
            or not re.fullmatch(
                r"(?:[\x21\x23-\x5B\x5D-\x7E]+(?: [\x21\x23-\x5B\x5D-\x7E]+)*)?", claims.scope
            )
        ):
            raise ValueError("Invalid issuer contract")
        return claims
    except (ValueError, jwt.PyJWTError):
        raise AuthenticationError() from None


class AccessTokenVerifier:
    def __init__(
        self,
        settings: Settings,
        *,
        fetcher: PublicJsonFetcher | None = None,
        clients: ClientMetadataFetcher | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.settings = settings
        self._fetcher = fetcher or PublicJsonFetcher()
        self._clients = clients or ClientMetadataFetcher(self._fetcher)
        self._clock = clock
        self._keys: tuple[VerificationKey, ...] = ()
        self._expires_at = 0.0
        self._unknown_refresh_after = 0.0
        self._lock = asyncio.Lock()

    async def _key(self, kid: str, algorithm: str) -> VerificationKey:
        async with self._lock:
            expired = self._clock() >= self._expires_at
            match = next((item for item in self._keys if item.kid == kid), None)
            if expired or (match is None and self._clock() >= self._unknown_refresh_after):
                if not expired:
                    self._unknown_refresh_after = self._clock() + 3
                url = self.settings.oauth_jwks_url
                if url is None:
                    raise ConfigurationError("Strict OAuth requires a trusted JWKS URL.")
                data = await self._fetcher.fetch(url)
                keys = await asyncio.to_thread(_parse_keys, data)
                self._keys = keys
                self._expires_at = self._clock() + JWKS_TTL
                match = next((item for item in keys if item.kid == kid), None)
            if match is None or match.algorithm != algorithm:
                raise AuthenticationError()
            return match

    async def verify_access_token(self, token: str, required_scopes: frozenset[str]) -> Principal:
        settings = self.settings
        if not settings.oauth_issuer or not settings.oauth_audience or not settings.oauth_jwks_url:
            raise ConfigurationError("Strict OAuth requires issuer, audience and trusted JWKS.")
        public_hostname(settings.oauth_issuer)
        public_hostname(settings.oauth_jwks_url)
        header = await asyncio.to_thread(_header, token)
        key = await self._key(header.kid, header.alg)
        claims = await asyncio.to_thread(_verify, token, key, settings)
        try:
            workspace_id = UUID(claims.workspace_id)
            if (
                str(workspace_id) != claims.workspace_id
                or workspace_id not in settings.oauth_workspace_ids
            ):
                raise ValueError("Untrusted workspace")
            principal = Principal(
                subject=claims.sub,
                workspace_id=workspace_id,
                client_id=claims.client_id,
                scopes=frozenset(claims.scope.split()),
            )
        except (ValueError, ValidationError):
            raise AuthenticationError() from None
        if not required_scopes.issubset(principal.scopes):
            raise AuthorizationError()
        if claims.client_id.lower().startswith(("http:", "https:")) or "://" in claims.client_id:
            try:
                await self._clients.fetch_client_metadata(claims.client_id)
            except MetadataError:
                raise AuthenticationError() from None
        elif claims.client_id not in settings.registered_client_ids:
            raise AuthenticationError()
        return principal


@lru_cache(maxsize=8)
def _configured_verifier(settings: Settings) -> AccessTokenVerifier:
    return AccessTokenVerifier(settings)


async def verify_access_token(token: str, required_scopes: frozenset[str]) -> Principal:
    settings = await asyncio.to_thread(load_settings)
    return await _configured_verifier(settings).verify_access_token(token, required_scopes)


def _loopback_ip(value: str) -> bool:
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _request_boundary(request: Request, settings: Settings) -> None:
    hosts, origins = request.headers.getlist("host"), request.headers.getlist("origin")
    try:
        if len(hosts) != 1 or len(origins) > 1 or not settings.public_base_url:
            raise ValueError("Missing or ambiguous authority")
        configured = urlsplit(settings.public_base_url)
        if hosts[0] != configured.netloc or configured.hostname not in {
            host.strip("[]") for host in settings.allowed_hosts
        }:
            raise ValueError("Untrusted host")
        if origins and origins[0] not in settings.allowed_origins:
            raise ValueError("Untrusted origin")
    except ValueError:
        raise AuthorizationError() from None


def _dev_principal(request: Request, settings: Settings, scopes: frozenset[str]) -> Principal:
    peer = request.client
    host = urlsplit(settings.public_base_url or "").hostname or ""
    origins = request.headers.getlist("origin")
    if (
        settings.env not in {Environment.DEVELOPMENT, Environment.TEST}
        or settings.auth_mode != AuthMode.DEV_BYPASS
        or not _loopback_ip(settings.bind_host)
        or peer is None
        or not _loopback_ip(peer.host)
        or (host != "localhost" and not _loopback_ip(host))
        or len(origins) != 1
        or len(settings.oauth_workspace_ids) != 1
        or not scopes.issubset({"mcp:read", "mcp:write"})
        or any(
            name.lower() == "forwarded"
            or name.lower().startswith("x-forwarded-")
            or name.lower() == "x-real-ip"
            for name in request.headers
        )
    ):
        raise AuthorizationError()
    origin_host = urlsplit(origins[0]).hostname or ""
    if origin_host != "localhost" and not _loopback_ip(origin_host):
        raise AuthorizationError()
    return Principal(
        subject="local-development",
        client_id="local-development",
        workspace_id=settings.oauth_workspace_ids[0],
        scopes=frozenset({"mcp:read", "mcp:write"}),
    )


async def require_mcp_principal(request: Request, scopes: frozenset[str]) -> Principal:
    configured: object = getattr(request.app.state, "auth", None)
    if configured is None:
        configured = _configured_verifier(await asyncio.to_thread(load_settings))
    if not isinstance(configured, AccessTokenVerifier):
        raise ConfigurationError("Application auth service is not configured.")
    settings = configured.settings
    try:
        _request_boundary(request, settings)
        if settings.auth_mode == AuthMode.DEV_BYPASS:
            return _dev_principal(request, settings, scopes)
        authorization = request.headers.getlist("authorization")
        if len(authorization) != 1:
            raise AuthenticationError()
        match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_.-]+)", authorization[0])
        if match is None:
            raise AuthenticationError()
        return await configured.verify_access_token(match[1], scopes)
    except AuthenticationError:
        raise HTTPException(
            status_code=401,
            detail="A valid resource access token is required.",
            headers={"WWW-Authenticate": bearer_challenge(settings)},
        ) from None
    except AuthorizationError:
        raise HTTPException(status_code=403, detail="This operation is not authorized.") from None
