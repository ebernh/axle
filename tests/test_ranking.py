from __future__ import annotations

import unittest

from tool_memory_mcp.models import RegistryCandidate
from tool_memory_mcp.ranking import (
    infer_candidate_vendor_token,
    infer_product_anchor,
    rank_registry_candidate,
)


def _candidate(
    registry_name: str,
    *,
    title: str | None,
    description: str,
    endpoint_url: str | None = None,
    homepage_url: str | None = None,
    source_list: list[str] | None = None,
) -> RegistryCandidate:
    return RegistryCandidate(
        registry_name=registry_name,
        title=title,
        description=description,
        version="1.0.0",
        status="active",
        is_latest=True,
        transport_type="streamable-http",
        endpoint_url=endpoint_url,
        homepage_url=homepage_url,
        repository_url=None,
        repository_source=None,
        repository_subfolder=None,
        requires_auth=False,
        auth_hint=None,
        published_at=None,
        updated_at=None,
        discovery_source="+".join(source_list or ["registry"]),
        source_list=source_list or ["registry"],
        canonical_source="registry" if "registry" in (source_list or ["registry"]) else None,
        canonical_registry_name=registry_name,
    )


class RankingTest(unittest.TestCase):
    def test_infer_product_anchor_prefers_brand_token(self) -> None:
        self.assertEqual(
            infer_product_anchor("Notion MCP for reading and writing to Notion workspaces"),
            "notion",
        )
        self.assertIsNone(infer_product_anchor("stock market data mcp"))
        self.assertIsNone(infer_product_anchor("postgres database mcp"))

    def test_infer_candidate_vendor_token_handles_reverse_domain_patterns(self) -> None:
        notion = _candidate(
            "com.notion/mcp",
            title="Official Notion MCP server",
            description="Read and write Notion pages and databases.",
            endpoint_url="https://mcp.notion.com/mcp",
        )
        vercel = _candidate(
            "com.vercel/vercel-mcp",
            title="Vercel",
            description="Deploy and inspect Vercel projects.",
            endpoint_url="https://mcp.vercel.com",
        )
        github_wrapped = _candidate(
            "io.github.someone/notion-mcp",
            title="Notion MCP",
            description="Third-party Notion integration.",
            endpoint_url="https://example.com/notion",
        )

        self.assertEqual(infer_candidate_vendor_token(notion), ("notion", 0.95))
        self.assertEqual(infer_candidate_vendor_token(vercel), ("vercel", 0.95))
        self.assertEqual(infer_candidate_vendor_token(github_wrapped), ("someone", 0.75))

    def test_product_query_bonus_prefers_vendor_owned_candidate(self) -> None:
        official = _candidate(
            "com.notion/mcp",
            title="Official Notion MCP server",
            description="Read and write Notion pages and databases.",
            endpoint_url="https://mcp.notion.com/mcp",
            homepage_url="https://developers.notion.com",
            source_list=["registry"],
        )
        wrapped = _candidate(
            "ai.smithery/smithery-notion",
            title="Notion",
            description="A Notion workspace is a collaborative environment where teams can organize work, manage projects, pages, and databases.",
            endpoint_url="https://smithery.ai/notion",
            homepage_url="https://smithery.ai/servers/ai.smithery/smithery-notion",
            source_list=["smithery", "registry"],
        )

        official_ranked = rank_registry_candidate(
            official,
            "Notion MCP for reading and writing to Notion workspaces",
        )
        wrapped_ranked = rank_registry_candidate(
            wrapped,
            "Notion MCP for reading and writing to Notion workspaces",
        )

        self.assertGreater(official_ranked.discovery_score, wrapped_ranked.discovery_score)
        self.assertGreater(
            official_ranked.score_breakdown["product_query_bonus"],
            wrapped_ranked.score_breakdown["product_query_bonus"],
        )
        self.assertGreater(official_ranked.score_breakdown["product_reverse_domain_bonus"], 0.0)
        self.assertGreater(official_ranked.score_breakdown["product_vendor_hint_bonus"], 0.0)

    def test_product_query_bonus_prefers_vendor_owned_vercel_candidate(self) -> None:
        official = _candidate(
            "com.vercel/vercel-mcp",
            title="Vercel",
            description="Manage Vercel deployments and projects.",
            endpoint_url="https://mcp.vercel.com",
            homepage_url="https://vercel.com",
        )
        wrapped = _candidate(
            "ai.smithery/vercel-helper",
            title="Vercel helper",
            description="Deploy and manage Vercel projects through Smithery.",
            endpoint_url="https://smithery.ai/vercel",
            homepage_url="https://smithery.ai/servers/ai.smithery/vercel-helper",
            source_list=["smithery", "registry"],
        )

        official_ranked = rank_registry_candidate(official, "vercel mcp")
        wrapped_ranked = rank_registry_candidate(wrapped, "vercel mcp")
        self.assertGreater(official_ranked.discovery_score, wrapped_ranked.discovery_score)

    def test_product_query_bonus_prefers_vendor_owned_auth0_candidate(self) -> None:
        official = _candidate(
            "com.auth0/mcp",
            title="Auth0 MCP Server",
            description="Manage Auth0 applications and logs.",
            endpoint_url="https://mcp.auth0.com",
            homepage_url="https://auth0.com",
        )
        wrapped = _candidate(
            "io.github.someone/auth0-tools",
            title="Auth0 tools",
            description="Third-party utilities for Auth0.",
            endpoint_url="https://example.com/auth0",
            homepage_url="https://github.com/someone/auth0-tools",
        )

        official_ranked = rank_registry_candidate(official, "auth0 mcp")
        wrapped_ranked = rank_registry_candidate(wrapped, "auth0 mcp")
        self.assertGreater(official_ranked.discovery_score, wrapped_ranked.discovery_score)

    def test_generic_query_does_not_receive_product_bonus(self) -> None:
        candidate = _candidate(
            "com.notion/mcp",
            title="Official Notion MCP server",
            description="Read and write Notion pages and databases.",
            endpoint_url="https://mcp.notion.com/mcp",
            homepage_url="https://notion.com",
        )
        ranked = rank_registry_candidate(candidate, "stock market data mcp")
        self.assertEqual(ranked.score_breakdown["product_query_bonus"], 0.0)
        self.assertFalse(ranked.score_breakdown["product_query_detected"])

    def test_generic_query_gives_pulse_more_weight_than_branded_query(self) -> None:
        candidate = _candidate(
            "example/stock-finance-mcp",
            title="Stock Finance MCP",
            description="Stock market data, screening, and financial analysis.",
            source_list=["pulse"],
        )
        candidate.pulse_github_stars = 1200
        candidate.pulse_package_download_count = 50000

        generic_ranked = rank_registry_candidate(candidate, "stock market mcp")
        branded_ranked = rank_registry_candidate(candidate, "supabase mcp")

        generic_pulse_bonus = (
            generic_ranked.score_breakdown["pulse_source_bonus"]
            + generic_ranked.score_breakdown["pulse_stars_bonus"]
            + generic_ranked.score_breakdown["pulse_download_bonus"]
        )
        branded_pulse_bonus = (
            branded_ranked.score_breakdown["pulse_source_bonus"]
            + branded_ranked.score_breakdown["pulse_stars_bonus"]
            + branded_ranked.score_breakdown["pulse_download_bonus"]
        )
        self.assertGreater(generic_pulse_bonus, branded_pulse_bonus)


if __name__ == "__main__":
    unittest.main()
