"""RFC 9728 descriptions use configured identity, never request Host headers."""

from typing import Literal

from bhashadesk.errors import ConfigurationError
from bhashadesk.models import DomainModel
from bhashadesk.settings import Settings


class ProtectedResourceMetadata(DomainModel):
    resource: str
    authorization_servers: tuple[str, ...]
    scopes_supported: tuple[str, ...] = ("mcp:read", "mcp:write")
    bearer_methods_supported: tuple[Literal["header"], ...] = ("header",)


def protected_resource_metadata(settings: Settings) -> ProtectedResourceMetadata:
    if not settings.public_base_url or not settings.oauth_issuer:
        raise ConfigurationError("Configure public resource URL and external OAuth issuer.")
    return ProtectedResourceMetadata(
        resource=settings.public_base_url.rstrip("/") + "/mcp",
        authorization_servers=(settings.oauth_issuer,),
    )


def bearer_challenge(settings: Settings) -> str:
    if not settings.public_base_url:
        raise ConfigurationError("Configure public resource URL.")
    # Preserve any configured deployment path per RFC 9728 section 3.
    from urllib.parse import urlsplit

    parsed = urlsplit(settings.public_base_url)
    path = parsed.path.rstrip("/") + "/mcp"
    metadata_url = f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-protected-resource{path}"
    return f'Bearer resource_metadata="{metadata_url}"'
