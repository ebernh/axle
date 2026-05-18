from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tool_memory_mcp.models import RegistryCandidate
from tool_memory_mcp.registry import normalize_registry_entry
from tool_memory_mcp.supabase_backend import SupabaseBackend


class FakeCatalogRegistryClient:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str | None]] = []

    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        self.calls.append((limit, cursor))
        if cursor == "page-2":
            return {
                "servers": [
                    {
                        "server": {
                            "name": "com.vercel/mcp",
                            "title": "Vercel",
                            "description": "Deploy Vercel projects.",
                            "version": "1.1.0",
                            "websiteUrl": "https://vercel.com",
                            "repository": {"url": "https://github.com/vercel/mcp", "source": "github"},
                            "remotes": [{"type": "streamable-http", "url": "https://mcp.vercel.com"}],
                        },
                        "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-01T00:00:00Z", "updatedAt": "2026-03-02T00:00:00Z"}},
                    }
                ],
                "metadata": {},
            }
        return {
            "servers": [
                {
                    "server": {
                        "name": "com.supabase/mcp",
                        "title": "Supabase",
                        "description": "Supabase MCP server",
                        "version": "1.0.0",
                        "websiteUrl": "https://supabase.com",
                        "repository": {"url": "https://github.com/supabase/mcp", "source": "github"},
                        "remotes": [{"type": "streamable-http", "url": "https://mcp.supabase.com"}],
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-02-01T00:00:00Z", "updatedAt": "2026-02-02T00:00:00Z"}},
                }
            ],
            "metadata": {"nextCursor": "page-2"},
        }


class FakeCatalogBackend(SupabaseBackend):
    def __init__(self) -> None:
        super().__init__(
            supabase_url="https://example.supabase.co",
            anon_key="anon-key",
            session_path=Path("/tmp/fake-supabase-session.json"),
            service_role_key="service-role",
        )
        self.catalog_rows: list[dict] = []
        self.batch_sizes: list[int] = []

    def upsert_catalog_candidates(self, candidates: list[RegistryCandidate], *, synced_at: str) -> list[dict]:
        self.batch_sizes.append(len(candidates))
        rows = [self._catalog_tool_payload(candidate, synced_at=synced_at) for candidate in candidates]
        self.catalog_rows.extend(rows)
        return rows


class SupabaseCatalogSyncTest(unittest.TestCase):
    def test_catalog_payload_preserves_registry_metadata(self) -> None:
        candidate = normalize_registry_entry(
            {
                "server": {
                    "name": "com.supabase/mcp",
                    "title": "Supabase",
                    "description": "Supabase MCP server",
                    "version": "1.0.0",
                    "websiteUrl": "https://supabase.com",
                    "repository": {"url": "https://github.com/supabase/mcp", "source": "github"},
                    "remotes": [{"type": "streamable-http", "url": "https://mcp.supabase.com"}],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-02-01T00:00:00Z", "updatedAt": "2026-02-02T00:00:00Z"}},
            }
        )
        assert candidate is not None
        backend = FakeCatalogBackend()
        payload = backend._catalog_tool_payload(candidate, synced_at="2026-04-03T00:00:00Z")
        self.assertEqual(payload["registry_name"], "com.supabase/mcp")
        self.assertEqual(payload["catalog_source"], "registry")
        self.assertEqual(payload["catalog_status"], "active")
        self.assertEqual(payload["transport_type"], "streamable-http")
        self.assertEqual(payload["endpoint_url"], "https://mcp.supabase.com")
        self.assertEqual(payload["metadata"]["canonical_registry_name"], "com.supabase/mcp")

    def test_sync_official_catalog_pages_and_counts_results(self) -> None:
        backend = FakeCatalogBackend()
        result = backend.sync_official_catalog(
            registry_client=FakeCatalogRegistryClient(),
            page_size=50,
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["pages_synced"], 2)
        self.assertEqual(result["synced_tool_count"], 2)
        self.assertEqual(len(backend.catalog_rows), 2)
        self.assertEqual(backend.batch_sizes, [1, 1])


if __name__ == "__main__":
    unittest.main()
