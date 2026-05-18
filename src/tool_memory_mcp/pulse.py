from __future__ import annotations

import urllib.parse
from typing import Any

from .http_json import get_json_with_curl_fallback
from .models import RegistryCandidate

PULSE_BASE_URL = "https://api.pulsemcp.com/v0beta"


class PulseClient:
    def __init__(self, base_url: str = PULSE_BASE_URL, timeout_seconds: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def list_servers(
        self,
        *,
        query: str | None = None,
        count_per_page: int = 25,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "count_per_page": min(max(int(count_per_page), 1), 5000),
            "offset": max(int(offset), 0),
        }
        if query:
            params["query"] = query
        return self._get_json("/servers", params)

    def _get_json(self, path: str, params: dict[str, str | int] | None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return get_json_with_curl_fallback(
            url=url,
            headers={
                "Accept": "application/json",
                "User-Agent": "tool-memory-mcp/0.1.0",
            },
            timeout_seconds=self.timeout_seconds,
            error_label="Pulse",
        )


def normalize_pulse_server(server: dict[str, Any]) -> RegistryCandidate | None:
    pulse_url = server.get("url")
    if not isinstance(pulse_url, str) or not pulse_url:
        return None

    pulse_slug = pulse_url.rstrip("/").split("/")[-1]
    if not pulse_slug:
        return None

    short_description = server.get("short_description")
    ai_description = server.get("EXPERIMENTAL_ai_generated_description")
    description = short_description or ai_description

    return RegistryCandidate(
        registry_name=pulse_slug,
        title=server.get("name"),
        description=description,
        version=None,
        status=None,
        is_latest=False,
        transport_type=None,
        endpoint_url=None,
        homepage_url=server.get("external_url") or pulse_url,
        repository_url=server.get("source_code_url"),
        repository_source="github" if isinstance(server.get("source_code_url"), str) and "github.com" in server.get("source_code_url", "") else None,
        repository_subfolder=None,
        requires_auth=False,
        auth_hint=None,
        published_at=None,
        updated_at=None,
        discovery_source="pulse",
        source_list=["pulse"],
        canonical_source=None,
        canonical_registry_name=None,
        pulse_slug=pulse_slug,
        pulse_url=pulse_url,
        pulse_external_url=server.get("external_url"),
        pulse_github_stars=int(server["github_stars"]) if server.get("github_stars") is not None else None,
        pulse_package_registry=server.get("package_registry"),
        pulse_package_name=server.get("package_name"),
        pulse_package_download_count=int(server["package_download_count"]) if server.get("package_download_count") is not None else None,
        pulse_ai_description=ai_description,
        raw={"pulse": server},
    )
