from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .models import RegistryCandidate

REGISTRY_BASE_URL = "https://registry.modelcontextprotocol.io"
OFFICIAL_META_KEY = "io.modelcontextprotocol.registry/official"
SKIP_STATUSES = {"deleted", "deprecated", "archived"}


class RegistryClient:
    def __init__(self, base_url: str = REGISTRY_BASE_URL, timeout_seconds: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def list_servers(
        self,
        *,
        limit: int = 30,
        cursor: str | None = None,
        search: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        if search:
            params["search"] = search
        return self._get_json("/v0.1/servers", params)

    def list_versions(self, registry_name: str, *, limit: int = 30) -> dict[str, Any]:
        encoded_name = urllib.parse.quote(registry_name, safe="")
        return self._get_json(f"/v0.1/servers/{encoded_name}/versions", {"limit": limit})

    def get_version(self, registry_name: str, version: str) -> dict[str, Any]:
        encoded_name = urllib.parse.quote(registry_name, safe="")
        encoded_version = urllib.parse.quote(version, safe="")
        return self._get_json(f"/v0.1/servers/{encoded_name}/versions/{encoded_version}", None)

    def _get_json(self, path: str, params: dict[str, str | int] | None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url,
            method="GET",
            headers={"Accept": "application/json", "User-Agent": "tool-memory-mcp/0.1.0"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Registry request failed with HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Registry request failed: {exc.reason}") from exc


def normalize_registry_entry(entry: dict[str, Any]) -> RegistryCandidate | None:
    server = entry.get("server") or {}
    meta = (entry.get("_meta") or {}).get(OFFICIAL_META_KEY) or {}

    status = meta.get("status")
    if isinstance(status, str) and status.lower() in SKIP_STATUSES:
        return None

    remotes = server.get("remotes") or []
    primary_remote = remotes[0] if remotes else {}
    headers = primary_remote.get("headers") or []
    required_headers = [header for header in headers if header.get("isRequired")]

    auth_hint = None
    if required_headers:
        header_names = ", ".join(header.get("name", "header") for header in required_headers)
        auth_hint = f"Requires headers: {header_names}"

    repository = server.get("repository") or {}

    return RegistryCandidate(
        registry_name=server.get("name") or "",
        title=server.get("title"),
        description=server.get("description"),
        version=server.get("version"),
        status=status,
        is_latest=bool(meta.get("isLatest", False)),
        transport_type=primary_remote.get("type"),
        endpoint_url=primary_remote.get("url"),
        homepage_url=server.get("websiteUrl"),
        repository_url=repository.get("url"),
        repository_source=repository.get("source"),
        repository_subfolder=repository.get("subfolder"),
        requires_auth=bool(required_headers),
        auth_hint=auth_hint,
        published_at=meta.get("publishedAt"),
        updated_at=meta.get("updatedAt"),
        discovery_source="registry",
        source_list=["registry"],
        canonical_source="registry",
        canonical_registry_name=server.get("name") or "",
        raw=entry,
    )
