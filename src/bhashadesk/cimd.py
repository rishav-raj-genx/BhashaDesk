"""Untrusted client metadata and bounded, DNS-pinned public HTTPS retrieval."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
import socket
from collections import OrderedDict
from collections.abc import Callable
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from yarl import URL

from bhashadesk.errors import DomainError

MAX_BODY = 16_384
FETCH_TIMEOUT = 3.0
CACHE_TTL = 300.0
CACHE_CAPACITY = 128


class MetadataError(DomainError):
    def __init__(self) -> None:
        super().__init__("METADATA_REJECTED", "Remote metadata failed security validation.")


class MetadataUnavailable(DomainError):
    def __init__(self) -> None:
        super().__init__(
            "METADATA_UNAVAILABLE", "Remote metadata is unavailable; retry later.", True
        )


class MetadataBusy(DomainError):
    def __init__(self) -> None:
        super().__init__("METADATA_BUSY", "Remote metadata fetch capacity is occupied.", True)


def _url_text(value: str) -> None:
    if (
        not value
        or len(value) > 2048
        or not value.isascii()
        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        or "\\" in value
        or "*" in value
        or "#" in value
        or re.search(r"%(?![0-9a-fA-F]{2})", value)
    ):
        raise ValueError("Invalid metadata URL")
    decoded = unquote(value, errors="strict")
    if any(ord(char) <= 32 or ord(char) == 127 for char in decoded) or "\\" in decoded:
        raise ValueError("Invalid metadata URL encoding")


def public_hostname(url: str) -> str:
    """Reject IP and ambiguous authority spellings before aiohttp sees the URL."""
    try:
        _url_text(url)
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or not url.startswith("https://")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or "%" in parsed.netloc
            or not re.fullmatch(
                r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
                r"[a-zA-Z]{2,63}",
                host,
            )
            or len(host) > 253
            or parsed.netloc.lower() not in {host, f"{host}:443"}
        ):
            raise ValueError("Invalid public metadata authority")
    except (ValueError, UnicodeError):
        raise MetadataError() from None
    return host


def _redirect(value: str) -> str:
    _url_text(value)
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if not host or parsed.username is not None or parsed.password is not None or parsed.port == 0:
        raise ValueError("Invalid redirect URI")
    if parsed.scheme == "https":
        public_hostname(value)
    elif parsed.scheme == "http":
        if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
            raise ValueError("HTTP redirect must be loopback")
    else:
        raise ValueError("Unsupported redirect scheme")
    return value


MetadataString = Annotated[str, Field(min_length=1, max_length=256)]


class ClientMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True, hide_input_in_errors=True)

    client_id: Annotated[str, Field(min_length=1, max_length=2048)]
    redirect_uris: Annotated[tuple[str, ...], Field(min_length=1, max_length=16)]
    client_name: MetadataString | None = None
    token_endpoint_auth_method: Literal[
        "none", "client_secret_basic", "client_secret_post", "private_key_jwt"
    ] = "none"
    grant_types: Annotated[tuple[MetadataString, ...], Field(max_length=16)] = (
        "authorization_code",
    )
    response_types: Annotated[tuple[MetadataString, ...], Field(max_length=16)] = ("code",)

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        public_hostname(value)
        return value

    @field_validator("redirect_uris")
    @classmethod
    def validate_redirects(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values):
            raise ValueError("Duplicate redirects")
        return tuple(_redirect(value) for value in values)


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _constant(value: str) -> object:
    raise ValueError("Nonfinite JSON number")


def _float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Nonfinite JSON number")
    return number


def json_object(data: bytes) -> dict[str, object]:
    try:
        value: object = json.loads(
            data, object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_float
        )
        if not isinstance(value, dict):
            raise ValueError("Expected JSON object")
        return {key: item for key, item in value.items() if isinstance(key, str)}
    except (ValueError, UnicodeError, RecursionError):
        raise MetadataError() from None


class PinnedResolver(AbstractResolver):
    def __init__(self, hostname: str, addresses: tuple[ResolveResult, ...]) -> None:
        self.hostname, self.addresses = hostname, addresses

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        if host.lower() != self.hostname or port != 443:
            raise MetadataError()
        return [item.copy() for item in self.addresses]

    async def close(self) -> None:
        return None


def _connector(resolver: AbstractResolver) -> aiohttp.TCPConnector:
    return aiohttp.TCPConnector(
        resolver=resolver, use_dns_cache=False, force_close=True, limit=1, ssl=True
    )


class PublicJsonFetcher:
    def __init__(
        self,
        *,
        resolver_factory: Callable[[], AbstractResolver] = aiohttp.resolver.DefaultResolver,
        connector_factory: Callable[[AbstractResolver], aiohttp.TCPConnector] = _connector,
    ) -> None:
        self._resolver_factory, self._connector_factory = resolver_factory, connector_factory
        self._active = 0

    async def fetch(self, url: str) -> bytes:
        host = public_hostname(url)
        if self._active >= 4:
            raise MetadataBusy()
        self._active += 1
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                resolver = self._resolver_factory()
                try:
                    resolved = await resolver.resolve(host, 443, socket.AF_UNSPEC)
                finally:
                    await resolver.close()
                if not resolved or len(resolved) > 64:
                    raise MetadataError()
                addresses: list[ResolveResult] = []
                for item in resolved:
                    address = ipaddress.ip_address(item["host"])
                    if (
                        not address.is_global
                        or address.is_multicast
                        or address.is_reserved
                        or address.is_unspecified
                        or (
                            isinstance(address, ipaddress.IPv6Address)
                            and address.ipv4_mapped is not None
                        )
                    ):
                        raise MetadataError()
                    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
                    addresses.append(
                        ResolveResult(
                            hostname=host,
                            host=str(address),
                            port=443,
                            family=family,
                            proto=socket.IPPROTO_TCP,
                            flags=socket.AI_NUMERICHOST,
                        )
                    )
                pinned = PinnedResolver(host, tuple(addresses))
                connector = self._connector_factory(pinned)
                async with (
                    aiohttp.ClientSession(
                        connector=connector,
                        trust_env=False,
                        auto_decompress=False,
                        timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT),
                        cookie_jar=aiohttp.DummyCookieJar(),
                        read_bufsize=MAX_BODY,
                        max_line_size=4096,
                        max_field_size=4096,
                        max_headers=32,
                    ) as session,
                    session.get(
                        URL(url, encoded=True),
                        allow_redirects=False,
                        proxy=None,
                        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                    ) as response,
                ):
                    if (
                        response.status != 200
                        or response.headers.get("Content-Encoding", "identity").lower()
                        != "identity"
                        or response.content_type
                        not in {"application/json", "application/jwk-set+json"}
                        or (
                            response.content_length is not None
                            and response.content_length > MAX_BODY
                        )
                    ):
                        raise MetadataError()
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(4096):
                        if len(body) + len(chunk) > MAX_BODY:
                            raise MetadataError()
                        body.extend(chunk)
                    data = bytes(body)
                    json_object(data)
                    return data
        except (MetadataError, MetadataBusy):
            raise
        except (TimeoutError, aiohttp.ClientError, OSError):
            raise MetadataUnavailable() from None
        except (ValueError, UnicodeError):
            raise MetadataError() from None
        finally:
            self._active -= 1


class ClientMetadataFetcher:
    def __init__(
        self, fetcher: PublicJsonFetcher | None = None, *, clock: Callable[[], float] = monotonic
    ) -> None:
        self._fetcher = fetcher or PublicJsonFetcher()
        self._clock = clock
        self._cache: OrderedDict[str, tuple[float, ClientMetadata]] = OrderedDict()

    async def fetch_client_metadata(self, client_id: str) -> ClientMetadata:
        public_hostname(client_id)
        cached = self._cache.pop(client_id, None)
        if cached is not None and self._clock() < cached[0]:
            self._cache[client_id] = cached
            return cached[1]
        data = await self._fetcher.fetch(client_id)
        try:
            metadata = ClientMetadata.model_validate_json(data)
        except (ValueError, ValidationError, DomainError):
            raise MetadataError() from None
        if metadata.client_id != client_id:
            raise MetadataError()
        self._cache[client_id] = (self._clock() + CACHE_TTL, metadata)
        if len(self._cache) > CACHE_CAPACITY:
            self._cache.popitem(last=False)
        return metadata


_default_fetcher = ClientMetadataFetcher()


async def fetch_client_metadata(client_id: str) -> ClientMetadata:
    return await _default_fetcher.fetch_client_metadata(client_id)
