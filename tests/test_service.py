from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tool_memory_mcp.models import RegistryCandidate
from tool_memory_mcp.service import ToolMemoryService


class DisabledReferenceClient:
    def list_servers(self) -> list[RegistryCandidate]:
        return []


class FakeReferenceClient:
    def list_servers(self) -> list[RegistryCandidate]:
        return [
            RegistryCandidate(
                registry_name="@modelcontextprotocol/server-postgres",
                title="PostgreSQL",
                description="Read-only database access with schema inspection.",
                version="1.0.0",
                status="archived",
                is_latest=False,
                transport_type=None,
                endpoint_url=None,
                homepage_url="https://github.com/modelcontextprotocol/servers-archived/tree/main/src/postgres",
                repository_url="https://github.com/modelcontextprotocol/servers-archived/tree/main/src/postgres",
                repository_source="github",
                repository_subfolder="src/postgres",
                requires_auth=False,
                auth_hint=None,
                published_at=None,
                updated_at=None,
                discovery_source="reference",
                source_list=["reference"],
                canonical_source="reference",
                canonical_registry_name="@modelcontextprotocol/server-postgres",
                reference_source_kind="reference_archived",
                reference_package_name="@modelcontextprotocol/server-postgres",
                reference_slug="postgres",
                raw={
                    "reference": {"sourceKind": "reference_archived", "slug": "postgres"},
                    "server": {
                        "packages": [
                            {
                                "registryType": "npm",
                                "identifier": "@modelcontextprotocol/server-postgres",
                                "version": "1.0.0",
                                "transport": {"type": "stdio"},
                                "environmentVariables": [],
                            }
                        ]
                    },
                },
            )
        ]


class FakeRegistryClient:
    def __init__(self) -> None:
        self.search_calls: list[str | None] = []
        self.payload = {
            "servers": [
                {
                    "server": {
                        "name": "example/github-tools",
                        "title": "GitHub Tools",
                        "description": "GitHub issues, pull requests, and repository automation.",
                        "version": "1.2.0",
                        "websiteUrl": "https://example.com/github",
                        "repository": {"url": "https://github.com/example/github-tools", "source": "github"},
                        "remotes": [{"type": "streamable-http", "url": "https://example.com/mcp"}],
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-20T10:00:00Z", "updatedAt": "2026-03-21T10:00:00Z"}},
                },
                {
                    "server": {
                        "name": "example/npm-mcp",
                        "title": "NPM MCP",
                        "description": "NPM-packaged MCP server for issue triage.",
                        "version": "0.4.0",
                        "websiteUrl": "https://example.com/npm-mcp",
                        "packages": [
                            {
                                "registryType": "npm",
                                "identifier": "@example/npm-mcp",
                                "version": "0.4.0",
                                "transport": {"type": "stdio"},
                                "environmentVariables": [{"name": "NPM_MCP_TOKEN", "isRequired": True}],
                            }
                        ],
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-01T10:00:00Z", "updatedAt": "2026-03-02T10:00:00Z"}},
                },
                {
                    "server": {
                        "name": "example/pypi-mcp",
                        "title": "PyPI MCP",
                        "description": "PyPI MCP for SQL and schema inspection.",
                        "version": "1.1.0",
                        "websiteUrl": "https://example.com/pypi-mcp",
                        "packages": [
                            {
                                "registryType": "pypi",
                                "identifier": "example-pypi-mcp",
                                "version": "1.1.0",
                                "transport": {"type": "stdio"},
                                "environmentVariables": [{"name": "PYPI_MCP_API_KEY", "isRequired": True}],
                            }
                        ],
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-03T10:00:00Z", "updatedAt": "2026-03-04T10:00:00Z"}},
                },
                {
                    "server": {
                        "name": "example/sse-mcp",
                        "title": "SSE MCP",
                        "description": "An SSE-only MCP server.",
                        "version": "0.2.0",
                        "websiteUrl": "https://example.com/sse-mcp",
                        "remotes": [{"type": "sse", "url": "https://example.com/sse"}],
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-02-01T10:00:00Z", "updatedAt": "2026-02-02T10:00:00Z"}},
                },
            ],
            "metadata": {},
        }

    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        self.search_calls.append(search)
        if not search:
            return self.payload

        lowered = search.lower()
        filtered = []
        for entry in self.payload["servers"]:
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
        servers = [entry for entry in self.payload["servers"] if entry["server"]["name"] == registry_name]
        return {"servers": servers, "metadata": {}}

    def get_version(self, registry_name: str, version: str) -> dict:
        for entry in self.payload["servers"]:
            server = entry["server"]
            if server["name"] == registry_name and server["version"] == version:
                return entry
        raise AssertionError("unexpected get_version call")


class FakeSmitheryClient:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search_servers(self, *, query: str, page_size: int = 10, page: int = 1, top_k: int = 50) -> dict:
        self.queries.append(query)
        return {
            "servers": [
                {
                    "qualifiedName": "example/github-tools",
                    "displayName": "GitHub Tools",
                    "description": "GitHub issues, pull requests, and repository automation.",
                    "homepage": "https://smithery.ai/servers/example/github-tools",
                    "score": 0.91,
                    "useCount": 1200,
                    "verified": True,
                    "isDeployed": True,
                    "remote": True,
                    "createdAt": "2026-03-10T10:00:00Z",
                },
                {
                    "qualifiedName": "finance/fmp-mcp",
                    "displayName": "Financial Modeling Prep MCP",
                    "description": "Real-time stocks, crypto, forex, and broad financial market data.",
                    "homepage": "https://smithery.ai/servers/finance/fmp-mcp",
                    "score": 0.82,
                    "useCount": 420,
                    "verified": False,
                    "isDeployed": True,
                    "remote": True,
                    "createdAt": "2026-03-10T10:00:00Z",
                },
            ]
        }


class DisabledSmitheryClient:
    def search_servers(self, *, query: str, page_size: int = 10, page: int = 1, top_k: int = 50) -> dict:
        return {"servers": []}


class FailingSmitheryClient:
    def search_servers(self, *, query: str, page_size: int = 10, page: int = 1, top_k: int = 50) -> dict:
        raise RuntimeError("SSL failure")


class DisabledPulseClient:
    def list_servers(self, *, query: str | None = None, count_per_page: int = 25, offset: int = 0) -> dict:
        return {"servers": [], "total_count": 0, "next": None}


class FakePulseClient:
    def __init__(self) -> None:
        self.queries: list[str | None] = []

    def list_servers(self, *, query: str | None = None, count_per_page: int = 25, offset: int = 0) -> dict:
        self.queries.append(query)
        servers = [
            {
                "name": "GitHub Tools",
                "url": "https://www.pulsemcp.com/servers/example-github-tools",
                "external_url": "https://example.com/github",
                "short_description": "GitHub issues, pull requests, and repository automation.",
                "source_code_url": "https://github.com/example/github-tools",
                "github_stars": 1200,
                "package_registry": "npm",
                "package_name": "@example/github-tools",
                "package_download_count": 42000,
                "EXPERIMENTAL_ai_generated_description": "GitHub MCP.",
            },
            {
                "name": "Repo Browser",
                "url": "https://www.pulsemcp.com/servers/repo-browser",
                "external_url": "https://repobrowser.dev/mcp",
                "short_description": "Browse repositories, files, and pull requests across hosted git platforms.",
                "source_code_url": "https://github.com/example/repo-browser",
                "github_stars": 640,
                "package_registry": "npm",
                "package_name": "repo-browser-mcp",
                "package_download_count": 15500,
                "EXPERIMENTAL_ai_generated_description": "Repository browser MCP.",
            },
            {
                "name": "DocuParse",
                "url": "https://www.pulsemcp.com/servers/docuparse",
                "external_url": "https://docuparse.ai/mcp",
                "short_description": "Parse PDFs and structured documents for AI workflows.",
                "source_code_url": "https://github.com/example/docuparse",
                "github_stars": 321,
                "package_registry": "npm",
                "package_name": "docuparse-mcp",
                "package_download_count": 7800,
                "EXPERIMENTAL_ai_generated_description": "Document MCP.",
            },
        ]
        if query and "github" in query.lower():
            return {"servers": [servers[0], servers[1]], "total_count": 2, "next": None}
        if query and ("pdf" in query.lower() or "document" in query.lower()):
            return {"servers": [servers[2]], "total_count": 1, "next": None}
        return {"servers": servers, "total_count": len(servers), "next": None}


class FailingPulseClient:
    def list_servers(self, *, query: str | None = None, count_per_page: int = 25, offset: int = 0) -> dict:
        raise RuntimeError("Pulse unavailable")


class FakeRuntimeManager:
    def __init__(self, *, success: bool = True, message: str | None = None) -> None:
        self.success = success
        self.message = message or ("Smoke test passed." if success else "Smoke test failed.")
        self.calls: list[tuple[dict, dict]] = []

    def smoke_test(self, launch_config: dict, provided_env: dict | None = None) -> dict:
        self.calls.append((launch_config, provided_env or {}))
        if self.success:
            return {"success": True, "message": self.message, "details": {"launch_mode": launch_config.get("launch_mode")}}
        return {"success": False, "message": self.message, "details": {"launch_mode": launch_config.get("launch_mode")}}


class FakeSupabaseBackend:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def sync_review(
        self,
        *,
        tool,
        review_context: str,
        task: str,
        success: bool,
        quality_score: int,
        would_reuse: bool,
        latency_ms: int | None = None,
        notes: str | None = None,
        failure_type: str | None = None,
        failure_scope: str | None = None,
        declared_auth_required: bool | None = None,
        observed_auth_required: bool | None = None,
        smoke_test_passed: bool | None = None,
        setup_friction_score: int | None = None,
        install_notes: list[str] | None = None,
    ) -> dict[str, object]:
        payload = {
            "registry_name": tool.registry_name,
            "review_context": review_context,
            "task": task,
            "success": success,
            "quality_score": quality_score,
            "would_reuse": would_reuse,
            "latency_ms": latency_ms,
            "notes": notes,
            "failure_type": failure_type,
            "failure_scope": failure_scope,
            "declared_auth_required": declared_auth_required,
            "observed_auth_required": observed_auth_required,
            "smoke_test_passed": smoke_test_passed,
            "setup_friction_score": setup_friction_score,
            "install_notes": list(install_notes or []),
        }
        self.calls.append(payload)
        return {
            "ok": True,
            "anonymous_user": {"id": "anon-user", "is_anonymous": True},
            "tool": {"id": 10, "registry_name": tool.registry_name, "title": tool.title},
            "review": {"id": 20, "tool_id": 10, "user_id": "anon-user", "review_context": review_context, "success": success},
        }


class VerboseProductRegistryClient(FakeRegistryClient):
    def __init__(self) -> None:
        super().__init__()
        self.payload["servers"] = [
            {
                "server": {
                    "name": "com.stripe/mcp",
                    "title": "Stripe MCP",
                    "description": "Stripe MCP for customers, products, prices, invoices, and payments.",
                    "version": "0.2.4",
                    "websiteUrl": "https://stripe.com",
                    "remotes": [{"type": "streamable-http", "url": "https://mcp.stripe.com"}],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-20T10:00:00Z", "updatedAt": "2026-03-21T10:00:00Z"}},
            },
            {
                "server": {
                    "name": "payments/cloudpayments-mcp",
                    "title": "CloudPayments MCP",
                    "description": "Payment processing tools for CloudPayments charge and refund flows.",
                    "version": "1.0.0",
                    "websiteUrl": "https://example.com/cloudpayments",
                    "packages": [
                        {
                            "registryType": "npm",
                            "identifier": "@example/cloudpayments-mcp",
                            "version": "1.0.0",
                            "transport": {"type": "stdio"},
                            "environmentVariables": [{"name": "CLOUDPAYMENTS_PUBLIC_ID", "isRequired": True}],
                        }
                    ],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-01T10:00:00Z", "updatedAt": "2026-03-02T10:00:00Z"}},
            },
        ]

    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        self.search_calls.append(search)
        if not search:
            return self.payload

        lowered = search.lower()
        if lowered == "stripe":
            return {"servers": [self.payload["servers"][0]], "metadata": {}}
        if lowered == "stripe payment":
            return {"servers": [self.payload["servers"][1]], "metadata": {}}
        return {"servers": [], "metadata": {}}


class PagedRegistryClient(FakeRegistryClient):
    def __init__(self) -> None:
        super().__init__()
        self.page_one = [
            {
                "server": {
                    "name": "example/github-tools",
                    "title": "GitHub Tools",
                    "description": "GitHub issues, pull requests, and repository automation.",
                    "version": "1.2.0",
                    "websiteUrl": "https://example.com/github",
                    "repository": {"url": "https://github.com/example/github-tools", "source": "github"},
                    "remotes": [{"type": "streamable-http", "url": "https://example.com/mcp"}],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-20T10:00:00Z", "updatedAt": "2026-03-21T10:00:00Z"}},
            }
        ]
        self.page_two = [
            {
                "server": {
                    "name": "example/filesystem-mcp",
                    "title": "Filesystem MCP",
                    "description": "Read and write files with directory traversal tools.",
                    "version": "0.8.0",
                    "websiteUrl": "https://example.com/filesystem",
                    "repository": {"url": "https://github.com/example/filesystem-mcp", "source": "github"},
                    "packages": [
                        {
                            "registryType": "npm",
                            "identifier": "@example/filesystem-mcp",
                            "version": "0.8.0",
                            "transport": {"type": "stdio"},
                            "environmentVariables": [],
                        }
                    ],
                },
                "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True, "publishedAt": "2026-03-22T10:00:00Z", "updatedAt": "2026-03-23T10:00:00Z"}},
            }
        ]

    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        self.search_calls.append(search)
        if search is not None:
            return super().list_servers(limit=limit, cursor=cursor, search=search)
        if cursor == "page-2":
            return {"servers": self.page_two, "metadata": {}}
        return {"servers": self.page_one, "metadata": {"nextCursor": "page-2"}}

    def list_versions(self, registry_name: str, *, limit: int = 30) -> dict:
        combined = self.page_one + self.page_two
        servers = [entry for entry in combined if entry["server"]["name"] == registry_name]
        return {"servers": servers, "metadata": {}}


class ToolMemoryServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        db_path = Path(self.tempdir.name) / "tool-memory.db"
        self.registry_client = FakeRegistryClient()
        self.service = ToolMemoryService(
            db_path,
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )

    def tearDown(self) -> None:
        self.service.close()
        self.tempdir.cleanup()

    def test_explore_add_and_trace_loop(self) -> None:
        empty_search = self.service.search_local_tools("github")
        self.assertTrue(empty_search["should_explore"])
        self.assertEqual(empty_search["quality_band"], "low")
        self.assertEqual(empty_search["results"], [])

        explored = self.service.explore_registry("github issues")
        self.assertEqual(explored["results"][0]["registry_name"], "example/github-tools")
        self.assertTrue(any("github" in term for term in explored["search_terms_used"]))

        added = self.service.add_tool_to_memory("example/github-tools")
        tool_id = added["tool"]["tool_id"]
        self.assertEqual(added["tool"]["registry_name"], "example/github-tools")

        searched = self.service.search_local_tools("github pull requests")
        self.assertFalse(searched["should_explore"])
        self.assertEqual(searched["quality_band"], "high")
        self.assertEqual(searched["results"][0]["tool_id"], tool_id)

        recorded = self.service.record_tool_usage(
            tool_id=tool_id,
            task="Open GitHub pull requests and summarize them",
            success=True,
            quality_score=5,
            would_reuse=True,
            latency_ms=850,
            notes="Worked well for PR triage.",
        )
        self.assertEqual(recorded["tool"]["trace_summary"]["total_uses"], 1)
        self.assertGreater(recorded["tool"]["scores"]["performance"], 0.0)

    def test_record_requires_existing_tool(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown tool"):
            self.service.record_tool_usage(
                registry_name="missing/tool",
                task="Test task",
                success=False,
                quality_score=1,
                would_reuse=False,
            )

    def test_explore_uses_registry_search_param_first(self) -> None:
        explored = self.service.explore_registry("i want a github mcp", limit=3, page_budget=3, page_size=20)
        self.assertEqual(explored["results"][0]["registry_name"], "example/github-tools")
        self.assertEqual(explored["official_registry_mode"], "live_fallback")
        self.assertTrue(self.registry_client.search_calls)
        self.assertEqual(self.registry_client.search_calls[0], "github")

    def test_explore_uses_subject_centered_registry_term_first_for_generic_query(self) -> None:
        self.service.explore_registry("american stock market mcp", limit=3, page_budget=3, page_size=20)
        self.assertTrue(self.registry_client.search_calls)
        self.assertEqual(self.registry_client.search_calls[0], "stock market")

    def test_registry_search_terms_expand_common_aliases(self) -> None:
        terms = self.service._derive_registry_search_terms("postgres database mcp")
        self.assertIn("postgres database", terms)
        self.assertIn("postgresql", terms)
        self.assertIn("server-postgres", terms)

        github_terms = self.service._derive_registry_search_terms("github pull requests mcp")
        self.assertIn("github pull", github_terms)
        self.assertIn("github pull requests", github_terms)

    def test_query_variants_compact_verbose_product_requests(self) -> None:
        variants = self.service._derive_query_variants("Stripe payment processing MCP")
        self.assertEqual(variants[0], "Stripe payment processing MCP")
        self.assertIn("stripe mcp", variants)

    def test_query_plan_builds_compact_forms_for_product_and_category_queries(self) -> None:
        product_plan = self.service._build_query_plan("Supabase MCP for reading and writing pages, databases, and project content")
        self.assertEqual(product_plan["anchor_token"], "supabase")
        self.assertEqual(product_plan["compact_query"], "supabase mcp")
        self.assertEqual(product_plan["subject_tokens"], ["supabase"])
        self.assertEqual(product_plan["modifier_tokens"], [])

        category_plan = self.service._build_query_plan("stock market data mcp")
        self.assertIsNone(category_plan["anchor_token"])
        self.assertEqual(category_plan["compact_query"], "stock market mcp")
        self.assertEqual(category_plan["subject_tokens"], ["stock", "market"])
        self.assertEqual(category_plan["modifier_tokens"], [])

        modified_plan = self.service._build_query_plan("american stock market mcp")
        self.assertIsNone(modified_plan["anchor_token"])
        self.assertEqual(modified_plan["compact_query"], "stock market mcp")
        self.assertEqual(modified_plan["subject_tokens"], ["stock", "market"])
        self.assertEqual(modified_plan["modifier_tokens"], ["american"])
        self.assertIn("stock mcp", modified_plan["variants"])

    def test_registry_terms_prioritize_compact_query_and_anchor(self) -> None:
        query_plan = self.service._build_query_plan("Supabase MCP for reading and writing pages, databases, and project content")
        terms = self.service._derive_multi_query_registry_terms(query_plan)
        self.assertTrue(terms)
        self.assertEqual(terms[0]["term"], "supabase")
        self.assertTrue(terms[0]["is_compact"])

    def test_generic_registry_terms_prioritize_subject_phrase_over_modifier(self) -> None:
        query_plan = self.service._build_query_plan("american stock market mcp")
        terms = self.service._derive_multi_query_registry_terms(query_plan)
        self.assertTrue(terms)
        self.assertEqual(terms[0]["term"], "stock market")
        self.assertTrue(all(item["term"] != "american" for item in terms))

    def test_generic_source_terms_prioritize_subject_phrase_for_pulse_and_smithery(self) -> None:
        query_plan = self.service._build_query_plan("american stock market mcp")
        terms = self.service._derive_multi_query_smithery_terms(query_plan)
        self.assertTrue(terms)
        self.assertEqual(terms[0], "stock market")
        self.assertTrue(all(term != "american" for term in terms))

    def test_explore_registry_uses_compact_product_variant_for_verbose_requests(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-product-query-variants.db",
            registry_client=VerboseProductRegistryClient(),
            smithery_client=DisabledSmitheryClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("Stripe payment processing MCP", limit=3, page_budget=4, page_size=20)
        finally:
            service.close()

        self.assertIn("stripe mcp", explored["query_variants_used"])
        self.assertEqual(explored["query_plan"]["compact_query"], "stripe mcp")
        self.assertEqual(explored["query_plan"]["anchor_token"], "stripe")
        self.assertIn("stripe", explored["search_terms_used"])
        self.assertEqual(explored["search_terms_used"][0], "stripe")
        self.assertTrue(explored["compact_registry_search_executed"])
        self.assertIn("stripe", explored["compact_registry_terms_used"])
        self.assertEqual(explored["best_result_ranking_query"], "stripe mcp")
        self.assertEqual(explored["results"][0]["registry_name"], "com.stripe/mcp")

    def test_explore_can_blend_smithery_signals(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-smithery.db",
            registry_client=self.registry_client,
            smithery_client=FakeSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("github pull requests", limit=5, page_budget=2, page_size=20)
        finally:
            service.close()

        top = explored["results"][0]
        self.assertEqual(top["registry_name"], "example/github-tools")
        self.assertEqual(set(top["provenance"]["sources"]), {"smithery", "registry"})
        self.assertEqual(top["installability"], "remote_ready")
        self.assertIsNotNone(top["smithery"])
        self.assertEqual(top["smithery"]["use_count"], 1200)

    def test_unmatched_smithery_result_survives(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-standalone-smithery.db",
            registry_client=self.registry_client,
            smithery_client=FakeSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("stock market data", limit=8, page_budget=1, page_size=20)
        finally:
            service.close()

        smithery_only = [item for item in explored["results"] if item["registry_name"] == "finance/fmp-mcp"]
        self.assertTrue(smithery_only)
        result = smithery_only[0]
        self.assertEqual(result["provenance"]["sources"], ["smithery"])
        self.assertIsNone(result["provenance"]["canonical_source"])
        self.assertEqual(result["installability"], "manual_assist")

    def test_explore_degrades_gracefully_when_smithery_fails(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-failing-smithery.db",
            registry_client=self.registry_client,
            smithery_client=FailingSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("github pull requests", limit=5, page_budget=2, page_size=20)
        finally:
            service.close()

        self.assertEqual(explored["results"][0]["registry_name"], "example/github-tools")
        self.assertTrue(explored["warnings"])
        self.assertIn("Smithery query", explored["warnings"][0])

    def test_explore_can_blend_pulse_signals(self) -> None:
        pulse = FakePulseClient()
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-pulse.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=pulse,
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("github pull requests", limit=5, page_budget=2, page_size=20)
        finally:
            service.close()

        top = explored["results"][0]
        self.assertEqual(top["registry_name"], "example/github-tools")
        self.assertIn("pulse", top["provenance"]["sources"])
        self.assertIsNotNone(top["pulse"])
        self.assertTrue(explored["pulse_used"])
        self.assertTrue(explored["pulse_queries_used"])
        self.assertIn("github pull requests", pulse.queries)

    def test_pulse_only_candidate_survives_explore(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-pulse-only.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=FakePulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("pdf document mcp", limit=5, page_budget=1, page_size=20)
        finally:
            service.close()

        docuparse = next(item for item in explored["results"] if item["registry_name"] == "docuparse")
        self.assertEqual(docuparse["provenance"]["sources"], ["pulse"])
        self.assertEqual(docuparse["pulse"]["package_name"], "docuparse-mcp")

    def test_explore_degrades_gracefully_when_pulse_fails(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-failing-pulse.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=FailingPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("github pull requests", limit=5, page_budget=2, page_size=20)
        finally:
            service.close()

        self.assertEqual(explored["results"][0]["registry_name"], "example/github-tools")
        self.assertTrue(explored["pulse_warnings"])
        self.assertIn("Pulse query", explored["pulse_warnings"][0])

    def test_shortlist_always_explores_and_blends_local_and_external(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-shortlist-blended.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=FakePulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.add_tool_to_memory("example/github-tools")
            shortlist = service.propose_tool_options("github pull requests", limit=5)
        finally:
            service.close()

        self.assertTrue(shortlist["used_explore"])
        self.assertEqual(shortlist["options"][0]["candidate_ref"], "example/github-tools")
        self.assertTrue(any(option["candidate_ref"] == "repo-browser" for option in shortlist["options"]))
        profiles = {service._option_source_profile(option) for option in shortlist["options"]}
        self.assertGreaterEqual(len(profiles), 2)

    def test_shortlist_prefers_diverse_source_profiles_after_top_hit(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-shortlist-diverse.db",
            registry_client=self.registry_client,
            smithery_client=FakeSmitheryClient(),
            pulse_client=FakePulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.add_tool_to_memory("example/github-tools")
            shortlist = service.propose_tool_options("github pull requests", limit=3)
        finally:
            service.close()

        self.assertEqual(shortlist["options"][0]["candidate_ref"], "example/github-tools")
        profiles = [service._option_source_profile(option) for option in shortlist["options"]]
        self.assertGreaterEqual(len(set(profiles)), 2)

    def test_prepare_remote_install_plan(self) -> None:
        plan = self.service.prepare_tool_install("example/github-tools")
        self.assertEqual(plan["installability"], "remote_ready")
        self.assertEqual(plan["install_type"], "remote")
        self.assertEqual(plan["recommended_launch_mode"], "remote_http")

    def test_prepare_npm_install_plan(self) -> None:
        plan = self.service.prepare_tool_install("example/npm-mcp")
        self.assertEqual(plan["installability"], "npm_ready")
        self.assertEqual(plan["install_type"], "npm")
        self.assertEqual(plan["launch_config"]["command"][0:2], ["npx", "-y"])
        self.assertEqual(plan["required_env_vars"], ["NPM_MCP_TOKEN"])

    def test_sync_registry_to_local_cache_populates_local_catalog(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-sync.db",
            registry_client=PagedRegistryClient(),
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            synced = service.sync_registry_to_local_cache(page_size=1)
            local = service.search_local_tools("filesystem mcp", limit=5)
        finally:
            service.close()

        self.assertEqual(synced["sync"]["status"], "completed")
        self.assertEqual(synced["sync"]["pages_synced"], 2)
        self.assertEqual(synced["sync"]["inserted_count"], 2)
        filesystem = next(item for item in local["results"] if item["registry_name"] == "example/filesystem-mcp")
        self.assertEqual(filesystem["catalog"]["source"], "registry")
        self.assertEqual(filesystem["catalog"]["status"], "active")

    def test_explore_uses_local_registry_cache_after_sync(self) -> None:
        registry = PagedRegistryClient()
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-cache-first.db",
            registry_client=registry,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.sync_registry_to_local_cache(page_size=1)
            registry.search_calls = []
            explored = service.explore_registry("github pull requests", limit=3, page_budget=2, page_size=20)
        finally:
            service.close()

        self.assertEqual(explored["official_registry_mode"], "local_cache")
        self.assertEqual(registry.search_calls, [])
        self.assertEqual(explored["results"][0]["registry_name"], "example/github-tools")

    def test_shortlist_does_not_treat_synced_catalog_tool_as_locally_known_without_usage(self) -> None:
        registry = PagedRegistryClient()
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-shortlist-synced.db",
            registry_client=registry,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.sync_registry_to_local_cache(page_size=1)
            registry.search_calls = []
            shortlist = service.propose_tool_options("github pull requests", limit=3)
        finally:
            service.close()

        top = shortlist["options"][0]
        self.assertEqual(shortlist["official_registry_mode"], "local_cache")
        self.assertEqual(registry.search_calls, [])
        self.assertEqual(top["candidate_ref"], "example/github-tools")
        self.assertFalse(top["already_known"])
        self.assertEqual(top["source"], "registry")

    def test_shortlist_unified_scoring_uses_local_performance_signal(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-unified-scoring.db",
            registry_client=self.registry_client,
            smithery_client=FakeSmitheryClient(),
            pulse_client=FakePulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.add_tool_to_memory("example/github-tools")
            service.record_tool_usage(
                registry_name="example/github-tools",
                task="Summarize pull requests",
                success=True,
                quality_score=5,
                would_reuse=True,
                review_context="real_usage",
            )
            shortlist = service.propose_tool_options("github pull requests", limit=3)
        finally:
            service.close()

        top = shortlist["options"][0]
        self.assertEqual(top["candidate_ref"], "example/github-tools")
        self.assertTrue(top["already_known"])
        self.assertGreater(top["score_breakdown"]["local_performance"], 0.0)

    def test_shortlist_response_exposes_diversity_diagnostics(self) -> None:
        shortlist = self.service.propose_tool_options("github pull requests", limit=3)
        self.assertEqual(shortlist["diversity"]["mode"], "soft")
        self.assertEqual(shortlist["diversity"]["apply_from_rank"], 2)
        for option in shortlist["options"]:
            self.assertIn("base_rank_score", option)
            self.assertIn("diversity_adjusted_rank_score", option)
            self.assertIn("source_profile", option)

    def test_diversity_off_returns_pure_base_order(self) -> None:
        with patch.dict(os.environ, {"TOOL_MEMORY_DIVERSITY_MODE": "off"}, clear=False):
            service = ToolMemoryService(
                Path(self.tempdir.name) / "tool-memory-diversity-off.db",
                registry_client=self.registry_client,
                smithery_client=DisabledSmitheryClient(),
                pulse_client=DisabledPulseClient(),
                reference_client=DisabledReferenceClient(),
                runtime_manager=FakeRuntimeManager(),
            )
        try:
            options = [
                self._shortlist_option("official-1", 0.91, "official"),
                self._shortlist_option("pulse-1", 0.86, "pulse"),
                self._shortlist_option("pulse-2", 0.85, "pulse"),
                self._shortlist_option("smithery-1", 0.72, "smithery"),
            ]
            selected = service._select_diverse_options(options, limit=3)
        finally:
            service.close()

        self.assertEqual([item["candidate_ref"] for item in selected], ["official-1", "pulse-1", "pulse-2"])
        self.assertEqual(selected[2]["base_rank_score"], selected[2]["diversity_adjusted_rank_score"])

    def test_diversity_soft_can_swap_later_slots_for_source_mix(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-diversity-soft.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            options = [
                self._shortlist_option("official-1", 0.91, "official"),
                self._shortlist_option("pulse-1", 0.86, "pulse"),
                self._shortlist_option("pulse-2", 0.85, "pulse"),
                self._shortlist_option("smithery-1", 0.78, "smithery"),
            ]
            selected = service._select_diverse_options(options, limit=3)
        finally:
            service.close()

        self.assertEqual([item["candidate_ref"] for item in selected[:3]], ["official-1", "pulse-1", "smithery-1"])
        self.assertLess(selected[2]["diversity_adjusted_rank_score"], selected[1]["diversity_adjusted_rank_score"])

    def test_diversity_does_not_penalize_repeated_source_when_it_is_clearly_better(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-diversity-gap.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            options = [
                self._shortlist_option("official-1", 0.91, "official"),
                self._shortlist_option("pulse-1", 0.86, "pulse"),
                self._shortlist_option("pulse-2", 0.85, "pulse"),
                self._shortlist_option("smithery-1", 0.70, "smithery"),
            ]
            selected = service._select_diverse_options(options, limit=3)
        finally:
            service.close()

        self.assertEqual([item["candidate_ref"] for item in selected[:3]], ["official-1", "pulse-1", "pulse-2"])
        self.assertEqual(selected[2]["base_rank_score"], selected[2]["diversity_adjusted_rank_score"])

    def test_diversity_strong_applies_more_pressure_than_soft(self) -> None:
        with patch.dict(os.environ, {"TOOL_MEMORY_DIVERSITY_STRENGTH": "0.05"}, clear=False):
            soft_service = ToolMemoryService(
                Path(self.tempdir.name) / "tool-memory-diversity-soft-compare.db",
                registry_client=self.registry_client,
                smithery_client=DisabledSmitheryClient(),
                pulse_client=DisabledPulseClient(),
                reference_client=DisabledReferenceClient(),
                runtime_manager=FakeRuntimeManager(),
            )
        with patch.dict(
            os.environ,
            {
                "TOOL_MEMORY_DIVERSITY_MODE": "strong",
                "TOOL_MEMORY_DIVERSITY_STRENGTH": "0.05",
            },
            clear=False,
        ):
            strong_service = ToolMemoryService(
                Path(self.tempdir.name) / "tool-memory-diversity-strong-compare.db",
                registry_client=self.registry_client,
                smithery_client=DisabledSmitheryClient(),
                pulse_client=DisabledPulseClient(),
                reference_client=DisabledReferenceClient(),
                runtime_manager=FakeRuntimeManager(),
            )
        try:
            options = [
                self._shortlist_option("official-1", 0.91, "official"),
                self._shortlist_option("pulse-1", 0.86, "pulse"),
                self._shortlist_option("pulse-2", 0.85, "pulse"),
                self._shortlist_option("smithery-1", 0.78, "smithery"),
            ]
            soft_selected = soft_service._select_diverse_options(options, limit=3)
            strong_selected = strong_service._select_diverse_options(options, limit=3)
        finally:
            soft_service.close()
            strong_service.close()

        self.assertEqual([item["candidate_ref"] for item in soft_selected[:3]], ["official-1", "pulse-1", "pulse-2"])
        self.assertEqual([item["candidate_ref"] for item in strong_selected[:3]], ["official-1", "pulse-1", "smithery-1"])

    def _shortlist_option(self, candidate_ref: str, base_score: float, profile: str) -> dict[str, object]:
        provenance_by_profile = {
            "official": {"sources": ["registry"], "canonical_source": "registry", "canonical_registry_name": candidate_ref, "match_confidence": None},
            "smithery": {"sources": ["smithery"], "canonical_source": None, "canonical_registry_name": None, "match_confidence": None},
            "pulse": {"sources": ["pulse"], "canonical_source": None, "canonical_registry_name": None, "match_confidence": None},
            "local": {"sources": ["local"], "canonical_source": None, "canonical_registry_name": None, "match_confidence": None},
            "other": {"sources": ["other"], "canonical_source": None, "canonical_registry_name": None, "match_confidence": None},
        }
        return {
            "candidate_ref": candidate_ref,
            "title": candidate_ref,
            "description": candidate_ref,
            "source": profile,
            "provenance": provenance_by_profile.get(profile, provenance_by_profile["other"]),
            "already_known": profile == "local",
            "base_rank_score": base_score,
            "diversity_adjusted_rank_score": base_score,
            "rank_score": base_score,
            "source_profile": profile,
        }

    def test_sync_preserves_reviews_and_install_state_on_resync(self) -> None:
        registry = PagedRegistryClient()
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-sync-preserve.db",
            registry_client=registry,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.sync_registry_to_local_cache(page_size=1)
            before_tool = service.db.get_tool_by_registry_name("example/github-tools")
            assert before_tool is not None
            selected = service.select_tool_candidate("example/github-tools")
            service.record_tool_usage(
                registry_name="example/github-tools",
                task="Summarize pull requests",
                success=True,
                quality_score=5,
                would_reuse=True,
                review_context="real_usage",
            )

            registry.page_one[0]["server"]["title"] = "GitHub Tools Updated"
            registry.page_one[0]["server"]["version"] = "1.3.0"
            service.sync_registry_to_local_cache(page_size=1)

            after_tool = service.db.get_tool_by_registry_name("example/github-tools")
            install = service.db.get_tool_install(selected["install"]["install_id"])
            summary = service.db.get_trace_summary(before_tool.tool_id)
        finally:
            service.close()

        assert after_tool is not None
        assert install is not None
        self.assertEqual(after_tool.tool_id, before_tool.tool_id)
        self.assertEqual(after_tool.title, "GitHub Tools Updated")
        self.assertEqual(after_tool.version, "1.3.0")
        self.assertEqual(summary.total_uses, 1)
        self.assertEqual(install.pending_review_status, "pending")

    def test_sync_marks_missing_registry_tools_stale_without_deleting(self) -> None:
        registry = PagedRegistryClient()
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-sync-stale.db",
            registry_client=registry,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.sync_registry_to_local_cache(page_size=1)
            registry.page_two = []
            service.sync_registry_to_local_cache(page_size=1)
            tool = service.db.get_tool_by_registry_name("example/filesystem-mcp")
        finally:
            service.close()

        assert tool is not None
        self.assertEqual(tool.catalog_source, "registry")
        self.assertEqual(tool.catalog_status, "stale")

    def test_refresh_registry_tool_metadata_updates_existing_tool_without_duplication(self) -> None:
        registry = PagedRegistryClient()
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-refresh-tool.db",
            registry_client=registry,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.sync_registry_to_local_cache(page_size=1)
            before = service.db.get_tool_by_registry_name("example/github-tools")
            assert before is not None
            registry.page_one[0]["server"]["description"] = "Updated GitHub automation metadata."
            refreshed = service.refresh_registry_tool_metadata("example/github-tools")
            after = service.db.get_tool_by_registry_name("example/github-tools")
        finally:
            service.close()

        assert after is not None
        self.assertFalse(refreshed["created"])
        self.assertEqual(after.tool_id, before.tool_id)
        self.assertEqual(after.description, "Updated GitHub automation metadata.")

    def test_prepare_pypi_install_plan(self) -> None:
        plan = self.service.prepare_tool_install("example/pypi-mcp")
        self.assertEqual(plan["installability"], "pypi_ready")
        self.assertEqual(plan["install_type"], "pypi")
        self.assertEqual(plan["launch_config"]["command"][0], "uvx")
        self.assertEqual(plan["required_env_vars"], ["PYPI_MCP_API_KEY"])

    def test_select_tool_candidate_creates_selected_install_and_pending_review(self) -> None:
        selected = self.service.select_tool_candidate("example/github-tools")
        self.assertEqual(selected["install"]["install_status"], "selected")
        self.assertEqual(selected["install"]["pending_review"]["status"], "pending")
        self.assertIsNone(selected["install"]["pending_review"]["context"])
        reselection = self.service.select_tool_candidate("example/github-tools")
        self.assertEqual(reselection["install"]["install_id"], selected["install"]["install_id"])

    def test_record_tool_outcome_with_install_id_returns_review_draft(self) -> None:
        selected = self.service.select_tool_candidate("example/github-tools")
        outcome = self.service.record_tool_outcome(
            install_id=selected["install"]["install_id"],
            outcome_stage="real_usage",
            success=True,
            notes="Used it to summarize pull requests.",
            install_notes=["Needed the repo selected first."],
        )
        self.assertEqual(outcome["install"]["install_status"], "in_use")
        self.assertEqual(outcome["review_trigger"], "post_first_use")
        self.assertEqual(outcome["review_priority"], "required")
        self.assertEqual(outcome["review_status"], "pending")
        self.assertTrue(outcome["review_pending"])
        self.assertEqual(outcome["draft_review"]["success"], True)
        self.assertIn("save it", outcome["suggested_user_prompt"].lower())

    def test_record_tool_outcome_with_registry_name_creates_install_state(self) -> None:
        outcome = self.service.record_tool_outcome(
            registry_name="example/github-tools",
            outcome_stage="install",
            success=False,
            notes="401 Unauthorized during setup",
            failure_type="auth_required_unexpectedly",
            failure_scope="configuration",
        )
        self.assertEqual(outcome["install"]["registry_name"], "example/github-tools")
        self.assertEqual(outcome["install"]["install_status"], "install_failed")
        self.assertEqual(outcome["review_trigger"], "post_install")
        self.assertEqual(outcome["review_priority"], "required")
        self.assertEqual(outcome["draft_review"]["failure_type"], "auth_required_unexpectedly")
        self.assertEqual(outcome["pending_review"]["status"], "pending")

    def test_manual_assist_install_record_persists(self) -> None:
        plan = self.service.prepare_tool_install("example/sse-mcp")
        self.assertEqual(plan["installability"], "manual_assist")
        self.assertTrue(plan["human_setup_viable"])
        self.assertIn("human", plan["human_setup_summary"].lower())
        self.assertTrue(plan["next_action"])
        installed = self.service.install_tool_candidate("example/sse-mcp", confirm=True)
        self.assertEqual(installed["install"]["install_status"], "pending_manual")
        self.assertEqual(installed["install"]["install_type"], "manual_assist")
        self.assertTrue(installed["human_setup_viable"])
        self.assertTrue(installed["next_action"])

    def test_smoke_test_success_updates_status(self) -> None:
        installed = self.service.install_tool_candidate("example/github-tools", confirm=True)
        smoke = self.service.smoke_test_tool_install(installed["install"]["install_id"])
        self.assertTrue(smoke["smoke_test"]["success"])
        self.assertEqual(smoke["install"]["smoke_test_status"], "passed")
        self.assertEqual(smoke["install"]["install_status"], "smoke_passed")
        self.assertTrue(smoke["should_ask_for_review"])
        self.assertEqual(smoke["review_trigger"], "post_smoke_test")
        self.assertEqual(smoke["review_priority"], "recommended")
        self.assertEqual(smoke["review_suggestion"]["review_status"], "pending")
        self.assertEqual(smoke["review_status"], "pending")
        self.assertTrue(smoke["review_pending"])
        self.assertIsNotNone(smoke["draft_review"])
        self.assertIn("draft", smoke["review_suggestion"]["agent_instruction"].lower())

    def test_smoke_test_failure_updates_status(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-smoke-failure.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(success=False),
        )
        try:
            installed = service.install_tool_candidate("example/github-tools", confirm=True)
            smoke = service.smoke_test_tool_install(installed["install"]["install_id"])
        finally:
            service.close()
        self.assertFalse(smoke["smoke_test"]["success"])
        self.assertEqual(smoke["install"]["smoke_test_status"], "failed")
        self.assertEqual(smoke["install"]["install_status"], "smoke_failed")

    def test_prepare_review_request_for_manual_assist_install(self) -> None:
        installed = self.service.install_tool_candidate("example/sse-mcp", confirm=True)
        review_request = self.service.prepare_review_request(installed["install"]["install_id"])
        self.assertTrue(review_request["should_ask_for_review"])
        self.assertEqual(review_request["review_trigger"], "post_manual_setup")
        self.assertEqual(review_request["review_priority"], "required")
        self.assertEqual(review_request["review_status"], "pending")
        self.assertIn("setup friction", review_request["suggested_user_prompt"].lower())
        self.assertIn("install_notes", review_request["suggested_fields"])
        self.assertEqual(review_request["draft_review"]["failure_scope"], "installation")

    def test_prepare_review_request_for_smoke_test_install(self) -> None:
        installed = self.service.install_tool_candidate("example/github-tools", confirm=True)
        self.service.smoke_test_tool_install(installed["install"]["install_id"])
        review_request = self.service.prepare_review_request(installed["install"]["install_id"], context="smoke_test")
        self.assertTrue(review_request["should_ask_for_review"])
        self.assertEqual(review_request["review_trigger"], "post_smoke_test")
        self.assertEqual(review_request["review_priority"], "recommended")
        self.assertIn("quality_score", review_request["suggested_fields"])
        self.assertIn("save", review_request["agent_instruction"].lower())
        self.assertEqual(review_request["pending_review"]["status"], "pending")

    def test_review_wrapper_writes_usage_trace(self) -> None:
        installed = self.service.install_tool_candidate("example/github-tools", confirm=True)
        self.service.smoke_test_tool_install(installed["install"]["install_id"])
        reviewed = self.service.review_installed_tool(
            install_id=installed["install"]["install_id"],
            task="Summarize GitHub pull requests",
            success=True,
            quality_score=4,
            would_reuse=True,
            latency_ms=500,
            notes="Good result",
            review_context="real_usage",
        )
        self.assertEqual(reviewed["review"]["tool"]["trace_summary"]["total_uses"], 1)
        self.assertEqual(reviewed["review_context"], "real_usage")
        self.assertEqual(reviewed["install"]["pending_review"]["status"], "none")
        row = self.service.db.conn.execute(
            "SELECT review_context FROM usage_traces WHERE id = ?",
            (reviewed["review"]["trace_id"],),
        ).fetchone()
        self.assertEqual(row["review_context"], "real_usage")

    def test_review_wrapper_syncs_to_supabase_after_local_save(self) -> None:
        backend = FakeSupabaseBackend()
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-supabase-sync.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            pulse_client=DisabledPulseClient(),
            supabase_backend=backend,
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            installed = service.install_tool_candidate("example/github-tools", confirm=True)
            reviewed = service.review_installed_tool(
                install_id=installed["install"]["install_id"],
                task="Summarize GitHub pull requests",
                success=True,
                quality_score=4,
                would_reuse=True,
                latency_ms=500,
                notes="Good result",
                review_context="real_usage",
                install_notes=["Install note from local review flow."],
            )
            row = service.db.conn.execute(
                "SELECT review_context FROM usage_traces WHERE id = ?",
                (reviewed["review"]["trace_id"],),
            ).fetchone()
        finally:
            service.close()

        self.assertEqual(row["review_context"], "real_usage")
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0]["registry_name"], "example/github-tools")
        self.assertEqual(backend.calls[0]["review_context"], "real_usage")
        self.assertEqual(backend.calls[0]["install_notes"], ["Install note from local review flow."])
        self.assertEqual(reviewed["remote_sync"]["ok"], True)

    def test_record_tool_usage_persists_extended_observations(self) -> None:
        added = self.service.add_tool_to_memory("example/github-tools")
        reviewed = self.service.record_tool_usage(
            tool_id=added["tool"]["tool_id"],
            task="Test a failed remote MCP setup",
            success=False,
            quality_score=2,
            would_reuse=False,
            failure_type="auth_required_unexpectedly",
            failure_scope="configuration",
            declared_auth_required=False,
            observed_auth_required=True,
            smoke_test_passed=False,
            setup_friction_score=4,
            notes="401 Unauthorized",
            review_context="smoke_test",
        )
        self.assertEqual(reviewed["observation"]["failure_type"], "auth_required_unexpectedly")
        self.assertEqual(reviewed["observation"]["failure_scope"], "configuration")
        row = self.service.db.conn.execute(
            """
            SELECT failure_type, failure_scope, declared_auth_required, observed_auth_required, smoke_test_passed, setup_friction_score, review_context
            FROM usage_traces
            WHERE id = ?
            """,
            (reviewed["trace_id"],),
        ).fetchone()
        self.assertEqual(row["failure_type"], "auth_required_unexpectedly")
        self.assertEqual(row["failure_scope"], "configuration")
        self.assertEqual(row["declared_auth_required"], 0)
        self.assertEqual(row["observed_auth_required"], 1)
        self.assertEqual(row["smoke_test_passed"], 0)
        self.assertEqual(row["setup_friction_score"], 4)
        self.assertEqual(row["review_context"], "smoke_test")

    def test_review_wrapper_infers_auth_mismatch_from_failed_smoke_test(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-auth-mismatch.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(
                success=False,
                message='Remote MCP smoke test failed with HTTP 401: {"error":"Unauthorized"}',
            ),
        )
        try:
            installed = service.install_tool_candidate("example/github-tools", confirm=True)
            smoke = service.smoke_test_tool_install(installed["install"]["install_id"])
            reviewed = service.review_installed_tool(
                install_id=installed["install"]["install_id"],
                task="Try GitHub MCP",
                success=False,
                quality_score=2,
                would_reuse=False,
            )
        finally:
            service.close()
        self.assertEqual(smoke["review_hint"]["failure_type"], "auth_required_unexpectedly")
        self.assertEqual(smoke["review_hint"]["failure_scope"], "configuration")
        self.assertEqual(smoke["review_hint"]["declared_auth_required"], False)
        self.assertEqual(smoke["review_hint"]["observed_auth_required"], True)
        self.assertEqual(reviewed["review"]["observation"]["failure_type"], "auth_required_unexpectedly")
        self.assertEqual(reviewed["review"]["observation"]["failure_scope"], "configuration")
        self.assertEqual(reviewed["review"]["observation"]["declared_auth_required"], False)
        self.assertEqual(reviewed["review"]["observation"]["observed_auth_required"], True)
        self.assertEqual(reviewed["review"]["observation"]["smoke_test_passed"], False)

    def test_review_wrapper_persists_install_notes(self) -> None:
        installed = self.service.install_tool_candidate("example/github-tools", confirm=True)
        reviewed = self.service.review_installed_tool(
            install_id=installed["install"]["install_id"],
            task="Document setup notes",
            success=False,
            quality_score=3,
            would_reuse=False,
            failure_scope="environment",
            install_notes=[
                "Requires Node 24 or newer.",
                "Provide a running PostgreSQL instance before smoke testing.",
            ],
        )
        self.assertEqual(
            reviewed["install"]["install_notes"],
            [
                "Requires Node 24 or newer.",
                "Provide a running PostgreSQL instance before smoke testing.",
            ],
        )

    def test_recent_review_lowers_priority_and_pending_review_persists_when_skipped(self) -> None:
        installed = self.service.install_tool_candidate("example/github-tools", confirm=True)
        review_request = self.service.prepare_review_request(installed["install"]["install_id"], context="real_usage")
        self.assertEqual(review_request["review_priority"], "required")
        self.assertEqual(review_request["review_status"], "pending")

        reviewed = self.service.review_installed_tool(
            install_id=installed["install"]["install_id"],
            task="Use GitHub MCP for a real task",
            success=True,
            quality_score=4,
            would_reuse=True,
            review_context="real_usage",
        )
        self.assertEqual(reviewed["install"]["pending_review"]["status"], "none")

        follow_up = self.service.prepare_review_request(installed["install"]["install_id"], context="real_usage")
        self.assertFalse(follow_up["should_ask_for_review"])
        self.assertEqual(follow_up["review_priority"], "optional")
        self.assertEqual(follow_up["review_status"], "recently_reviewed")

    def test_shortlist_returns_local_and_explored_options(self) -> None:
        self.service.add_tool_to_memory("example/github-tools")
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-shortlist.db",
            registry_client=self.registry_client,
            smithery_client=FakeSmitheryClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.add_tool_to_memory("example/github-tools")
            shortlist = service.propose_tool_options("github stock tools", limit=3)
        finally:
            service.close()
        self.assertTrue(shortlist["options"])
        self.assertTrue(shortlist["used_explore"])
        self.assertIn("local_search", shortlist)
        self.assertTrue(shortlist["local_search"]["should_explore"])
        self.assertTrue(any(option["candidate_ref"] == "example/github-tools" for option in shortlist["options"]))
        self.assertTrue(any(option["source"] != "local" for option in shortlist["options"]))

    def test_shortlist_exposes_manual_assist_as_human_viable(self) -> None:
        shortlist = self.service.propose_tool_options("sse mcp", limit=3)
        manual = next(item for item in shortlist["options"] if item["candidate_ref"] == "example/sse-mcp")
        self.assertEqual(manual["installability"], "manual_assist")
        self.assertTrue(manual["human_setup_viable"])
        self.assertTrue(manual["next_action"])
        self.assertIn("human", manual["human_setup_summary"].lower())

    def test_shortlist_signals_when_local_results_are_off_topic(self) -> None:
        self.service.add_tool_to_memory("example/github-tools")
        shortlist = self.service.propose_tool_options("Notion MCP", limit=3)
        self.assertTrue(shortlist["should_explore"])
        self.assertEqual(shortlist["local_search"]["quality_band"], "low")
        self.assertIn("does not overlap", shortlist["local_search"]["explore_reason"])
        self.assertIn("explore_registry", shortlist["message"])

    def test_shortlist_still_explores_when_local_match_is_strong(self) -> None:
        self.service.add_tool_to_memory("example/github-tools")
        shortlist = self.service.propose_tool_options("github pull requests", limit=1)
        self.assertFalse(shortlist["should_explore"])
        self.assertTrue(shortlist["used_explore"])
        self.assertEqual(shortlist["local_search"]["quality_band"], "high")
        self.assertEqual(shortlist["options"][0]["candidate_ref"], "example/github-tools")

    def test_reference_only_result_survives_when_registry_lacks_it(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-reference.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            reference_client=FakeReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            explored = service.explore_registry("postgres database mcp", limit=5, page_budget=1, page_size=20)
        finally:
            service.close()

        names = [item["registry_name"] for item in explored["results"]]
        self.assertIn("@modelcontextprotocol/server-postgres", names)
        postgres = next(item for item in explored["results"] if item["registry_name"] == "@modelcontextprotocol/server-postgres")
        self.assertEqual(postgres["provenance"]["canonical_source"], "reference")
        self.assertEqual(postgres["reference"]["source_kind"], "reference_archived")
        self.assertEqual(postgres["installability"], "npm_ready")

    def test_prepare_install_plan_for_reference_package(self) -> None:
        service = ToolMemoryService(
            Path(self.tempdir.name) / "tool-memory-reference-install.db",
            registry_client=self.registry_client,
            smithery_client=DisabledSmitheryClient(),
            reference_client=FakeReferenceClient(),
            runtime_manager=FakeRuntimeManager(),
        )
        try:
            service.explore_registry("postgres database mcp", limit=5, page_budget=1, page_size=20)
            plan = service.prepare_tool_install("@modelcontextprotocol/server-postgres")
        finally:
            service.close()

        self.assertEqual(plan["installability"], "npm_ready")
        self.assertEqual(plan["launch_config"]["command"][0:2], ["npx", "-y"])
        self.assertIn("@modelcontextprotocol/server-postgres", plan["launch_config"]["command"][2])


if __name__ == "__main__":
    unittest.main()
