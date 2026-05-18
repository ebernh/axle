from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tool_memory_mcp.benchmark import RetrievalBenchmark
from tool_memory_mcp.official_pulse_shortlist_trial import build_service
from tool_memory_mcp.shortlist_benchmark import ShortlistBenchmark
from tool_memory_mcp.service import ToolMemoryService
from tool_memory_mcp.smithery import SmitheryClient


class BenchmarkRegistryClient:
    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        servers = [
            {
                "server": {
                    "name": "com.notion/mcp",
                    "title": "Official Notion MCP server",
                    "description": "Sync and search Notion workspaces.",
                    "version": "1.0.0",
                    "websiteUrl": "https://notion.com",
                    "remotes": [{"type": "streamable-http", "url": "https://mcp.notion.com/mcp"}],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
            },
            {
                "server": {
                    "name": "com.vercel/vercel-mcp",
                    "title": "Vercel",
                    "description": "Deploy and inspect Vercel projects.",
                    "version": "1.0.0",
                    "websiteUrl": "https://vercel.com",
                    "remotes": [{"type": "streamable-http", "url": "https://mcp.vercel.com"}],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
            },
            {
                "server": {
                    "name": "com.auth0/mcp",
                    "title": "Auth0 MCP Server",
                    "description": "Manage Auth0 applications and logs.",
                    "version": "1.0.0",
                    "websiteUrl": "https://auth0.com",
                    "remotes": [{"type": "streamable-http", "url": "https://mcp.auth0.com"}],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
            },
            {
                "server": {
                    "name": "example/github-tools",
                    "title": "GitHub Tools",
                    "description": "GitHub issues and pull requests.",
                    "version": "1.0.0",
                    "websiteUrl": "https://example.com/github",
                    "remotes": [{"type": "streamable-http", "url": "https://example.com/github/mcp"}],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
            },
        ]
        if not search:
            return {"servers": servers, "metadata": {}}
        lowered = search.lower()
        filtered = []
        for entry in servers:
            haystack = " ".join(
                filter(
                    None,
                    [
                        entry["server"].get("name"),
                        entry["server"].get("title"),
                        entry["server"].get("description"),
                    ],
                )
            ).lower()
            if lowered in haystack:
                filtered.append(entry)
        return {"servers": filtered, "metadata": {}}

    def list_versions(self, registry_name: str, *, limit: int = 30) -> dict:
        return {"servers": [], "metadata": {}}

    def get_version(self, registry_name: str, version: str) -> dict:
        raise AssertionError("unexpected get_version call")


class DisabledSmitheryClient:
    def search_servers(self, *, query: str, page_size: int = 10, page: int = 1, top_k: int = 50) -> dict:
        return {"servers": []}


class DisabledReferenceClient:
    def list_servers(self) -> list:
        return []


class RetrievalBenchmarkTest(unittest.TestCase):
    def test_benchmark_scores_keyword_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            service = ToolMemoryService(
                Path(tmpdir) / "benchmark.db",
                registry_client=BenchmarkRegistryClient(),
                smithery_client=DisabledSmitheryClient(),
                reference_client=DisabledReferenceClient(),
            )
            try:
                runner = RetrievalBenchmark(service)
                report = runner.run(
                    [
                        {
                            "id": "notion",
                            "query": "notion mcp",
                            "expected_keywords": ["notion"],
                            "prefer_registry_backed": True,
                            "preferred_registry_names": ["com.notion/mcp"],
                        },
                        {
                            "id": "vercel",
                            "query": "vercel mcp",
                            "expected_keywords": ["vercel"],
                            "prefer_registry_backed": True,
                            "preferred_registry_names": ["com.vercel/vercel-mcp"],
                        },
                        {
                            "id": "auth0",
                            "query": "auth0 mcp",
                            "expected_keywords": ["auth0"],
                            "prefer_registry_backed": True,
                            "preferred_registry_names": ["com.auth0/mcp"],
                        },
                        {
                            "id": "github",
                            "query": "github pull requests mcp",
                            "expected_keywords": ["github", "pull request"],
                            "prefer_registry_backed": True,
                        },
                    ],
                    limit=3,
                )
            finally:
                service.close()

        self.assertEqual(report["summary"]["total_queries"], 4)
        self.assertEqual(report["summary"]["top_result_keyword_hits"], 4)
        self.assertEqual(report["summary"]["preferred_registry_hits"], 3)
        self.assertEqual(report["summary"]["top_preferred_registry_hits"], 3)
        self.assertEqual(report["cases"][0]["results"][0]["registry_name"], "com.notion/mcp")
        self.assertTrue(report["cases"][1]["metrics"]["preferred_registry_hit"])
        self.assertTrue(report["cases"][2]["metrics"]["preferred_registry_hit"])
        self.assertTrue(report["cases"][3]["metrics"]["registry_backed_keyword_hit"])
        self.assertTrue(report["cases"][3]["metrics"]["official_source_keyword_hit"])

    def test_shortlist_benchmark_reports_source_profiles_and_preferred_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            service = ToolMemoryService(
                Path(tmpdir) / "shortlist-benchmark.db",
                registry_client=BenchmarkRegistryClient(),
                smithery_client=DisabledSmitheryClient(),
                reference_client=DisabledReferenceClient(),
            )
            try:
                runner = ShortlistBenchmark(service)
                report = runner.run(
                    [
                        {
                            "id": "notion",
                            "category": "branded",
                            "query": "notion mcp",
                            "expected_keywords": ["notion"],
                            "preferred_candidate_refs": ["com.notion/mcp"],
                        },
                        {
                            "id": "github",
                            "category": "workflow",
                            "query": "github pull requests mcp",
                            "expected_keywords": ["github", "pull request"],
                        },
                    ],
                    limit=3,
                )
            finally:
                service.close()

        self.assertEqual(report["summary"]["total_queries"], 2)
        self.assertEqual(report["summary"]["top_result_keyword_hits"], 2)
        self.assertEqual(report["summary"]["preferred_candidate_hits"], 1)
        self.assertEqual(report["summary"]["top_preferred_candidate_hits"], 1)
        self.assertEqual(report["cases"][0]["diagnostics"]["recommended_candidate_ref"], "com.notion/mcp")
        self.assertEqual(report["cases"][0]["metrics"]["top_source_profile"], "official")
        self.assertIn("source_profile", report["cases"][0]["options"][0])
        self.assertIn("base_rank_score", report["cases"][0]["options"][0])
        self.assertIn("diversity_adjusted_rank_score", report["cases"][0]["options"][0])

    def test_official_pulse_trial_build_service_disables_smithery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            service = build_service(Path(tmpdir) / "official-pulse-trial.db")
            try:
                self.assertIsNotNone(service.smithery)
                payload = service.smithery.search_servers(query="supabase")
                self.assertEqual(payload, {"servers": []})
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()
