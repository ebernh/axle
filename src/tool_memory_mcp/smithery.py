from __future__ import annotations

import urllib.parse
from typing import Any

from .env import get_env_var
from .http_json import get_json_with_curl_fallback
from .models import RegistryCandidate

SMITHERY_BASE_URL = "https://api.smithery.ai"


class SmitheryClient:
    def __init__(self, api_key: str | None = None, base_url: str = SMITHERY_BASE_URL, timeout_seconds: float = 10.0) -> None:
        self.api_key = api_key or get_env_var("SMITHERY_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        if not self.api_key:
            raise ValueError("SMITHERY_API_KEY is required for Smithery search")

    def search_servers(
        self,
        *,
        query: str,
        page_size: int = 10,
        page: int = 1,
        top_k: int = 50,
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "q": query,
            "pageSize": page_size,
            "page": page,
            "topK": top_k,
        }
        return self._get_json("/servers", params)

    def _get_json(self, path: str, params: dict[str, str | int] | None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return get_json_with_curl_fallback(
            url=url,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "tool-memory-mcp/0.1.0",
            },
            timeout_seconds=self.timeout_seconds,
            error_label="Smithery",
        )


def normalize_smithery_server(server: dict[str, Any]) -> RegistryCandidate | None:
    qualified_name = server.get("qualifiedName")
    if not qualified_name:
        return None

    return RegistryCandidate(
        registry_name=qualified_name,
        title=server.get("displayName"),
        description=server.get("description"),
        version=None,
        status="active" if server.get("isDeployed") else None,
        is_latest=False,
        transport_type="streamable-http" if server.get("remote") else None,
        endpoint_url=None,
        homepage_url=server.get("homepage"),
        repository_url=None,
        repository_source=None,
        repository_subfolder=None,
        requires_auth=False,
        auth_hint=None,
        published_at=server.get("createdAt"),
        updated_at=server.get("createdAt"),
        discovery_source="smithery",
        source_list=["smithery"],
        canonical_source=None,
        canonical_registry_name=None,
        smithery_qualified_name=qualified_name,
        smithery_homepage_url=server.get("homepage"),
        smithery_score=float(server["score"]) if server.get("score") is not None else None,
        smithery_use_count=int(server["useCount"]) if server.get("useCount") is not None else None,
        smithery_verified=bool(server["verified"]) if server.get("verified") is not None else None,
        smithery_is_deployed=bool(server["isDeployed"]) if server.get("isDeployed") is not None else None,
        raw={"smithery": server},
    )
