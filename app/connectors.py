"""Sprites Connector Gateway auto-discovery — zero raw credentials in VM."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

DEFAULT_GATEWAY_LIST_URLS = (
    "http://sprite.internal/v1/gateway/list",
    "https://api.sprites.dev/v1/gateway/list",
)

_ENV_OVERRIDES = {
    "pinecone": "PINECONE_GATEWAY_URL",
    "github": "GITHUB_GATEWAY_URL",
    "gemini": "GEMINI_GATEWAY_URL",
}


@dataclass(frozen=True)
class DiscoveredConnector:
    """Safe metadata for a connected Sprites gateway endpoint (never holds secrets)."""

    provider: str
    connection_id: str
    display_name: str
    gateway_base_url: str
    upstream_host: str

    def public_summary(self) -> dict[str, str]:
        parsed = urlparse(self.gateway_base_url)
        return {
            "provider": self.provider,
            "display_name": self.display_name,
            "gateway_host": parsed.netloc,
            "upstream_host": self.upstream_host,
        }


class ConnectorRegistry:
    """Discovers authorized Sprites Connectors without storing any API keys."""

    def __init__(self, timeout: float = 8.0) -> None:
        self._timeout = timeout
        self._connectors: dict[str, DiscoveredConnector] = {}
        self._discovery_source: str = "uninitialized"
        self._last_error: str | None = None

    async def refresh(self) -> None:
        """Populate connector URLs from env overrides first, then Sprite gateway discovery."""
        discovered: dict[str, DiscoveredConnector] = {}

        for provider, env_name in _ENV_OVERRIDES.items():
            override = os.getenv(env_name, "").strip().rstrip("/")
            if override:
                discovered[provider] = DiscoveredConnector(
                    provider=provider,
                    connection_id="env-override",
                    display_name=f"{provider} (env)",
                    gateway_base_url=override,
                    upstream_host=urlparse(override).netloc,
                )

        if len(discovered) == len(_ENV_OVERRIDES):
            self._connectors = discovered
            self._discovery_source = "env"
            self._last_error = None
            return

        list_url = os.getenv("SPRITES_GATEWAY_LIST_URL", "").strip()
        candidates = (list_url,) if list_url else DEFAULT_GATEWAY_LIST_URLS

        last_err: str | None = None
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            for url in candidates:
                try:
                    resp = await client.get(url)
                    if resp.status_code != 200:
                        last_err = f"{url} returned HTTP {resp.status_code}"
                        continue
                    payload = resp.json()
                    for item in payload.get("connections", []):
                        provider = str(item.get("provider", "")).lower().strip()
                        gateway_url = str(item.get("gateway_base_url", "")).rstrip("/")
                        if not provider or not gateway_url:
                            continue
                        if provider in discovered:
                            continue
                        discovered[provider] = DiscoveredConnector(
                            provider=provider,
                            connection_id=str(item.get("id", "")),
                            display_name=str(item.get("display_name", provider)),
                            gateway_base_url=gateway_url,
                            upstream_host=str(item.get("upstream_host", "")),
                        )
                    self._connectors = discovered
                    self._discovery_source = url
                    self._last_error = None
                    logger.info(
                        "Discovered Sprites Connectors from %s: %s",
                        url,
                        sorted(discovered.keys()),
                    )
                    return
                except Exception as exc:  # pragma: no cover - network boundary
                    last_err = f"{url}: {exc}"

        self._connectors = discovered
        self._discovery_source = "env-partial" if discovered else "unavailable"
        self._last_error = last_err
        if last_err:
            logger.warning("Sprites Connector discovery failed: %s", last_err)

    def get(self, provider: str) -> DiscoveredConnector | None:
        return self._connectors.get(provider.lower().strip())

    def gateway_url(self, provider: str) -> str | None:
        conn = self.get(provider)
        return conn.gateway_base_url if conn else None

    def status_summary(self) -> dict[str, object]:
        providers: dict[str, dict[str, object]] = {}
        for name in ("pinecone", "github", "gemini"):
            conn = self._connectors.get(name)
            if conn:
                providers[name] = {
                    "connected": True,
                    **conn.public_summary(),
                }
                continue
            providers[name] = {"connected": False}

        return {
            "discovery_source": self._discovery_source,
            "secrets_in_vm": 0,
            "providers": providers,
            "last_error": self._last_error,
        }
