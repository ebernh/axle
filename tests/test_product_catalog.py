from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tool_memory_mcp.product_catalog import ProductCatalogBuilder, score_product_candidate
from tool_memory_mcp.registry import normalize_registry_entry


class FakeRegistryClient:
    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        return {
            "servers": [
                {
                    "server": {
                        "name": "com.notion/mcp",
                        "title": "Official Notion MCP server",
                        "description": "Read and write Notion pages and databases.",
                        "version": "1.0.0",
                        "websiteUrl": "https://developers.notion.com",
                        "remotes": [{"type": "streamable-http", "url": "https://mcp.notion.com/mcp"}],
                    },
                    "_meta": {
                        "io.modelcontextprotocol.registry/official": {
                            "status": "active",
                            "isLatest": True,
                            "publishedAt": "2026-03-20T10:00:00Z",
                            "updatedAt": "2026-03-21T10:00:00Z",
                        }
                    },
                },
                {
                    "server": {
                        "name": "ai.smithery/smithery-notion",
                        "title": "Notion",
                        "description": "Notion workspace integration for pages and databases.",
                        "version": "1.0.0",
                        "websiteUrl": "https://smithery.ai/servers/ai.smithery/smithery-notion",
                        "remotes": [{"type": "streamable-http", "url": "https://smithery.ai/notion"}],
                    },
                    "_meta": {
                        "io.modelcontextprotocol.registry/official": {
                            "status": "active",
                            "isLatest": True,
                            "publishedAt": "2026-03-20T10:00:00Z",
                            "updatedAt": "2026-03-21T10:00:00Z",
                        }
                    },
                },
                {
                    "server": {
                        "name": "finance/stock-market",
                        "title": "Stock Market MCP",
                        "description": "Market prices, quotes, and movers.",
                        "version": "1.0.0",
                        "websiteUrl": "https://example.com/stocks",
                        "remotes": [{"type": "streamable-http", "url": "https://example.com/stocks/mcp"}],
                    },
                    "_meta": {
                        "io.modelcontextprotocol.registry/official": {
                            "status": "active",
                            "isLatest": True,
                            "publishedAt": "2026-03-20T10:00:00Z",
                            "updatedAt": "2026-03-21T10:00:00Z",
                        }
                    },
                },
            ],
            "metadata": {},
        }


class ProductCatalogTest(unittest.TestCase):
    def test_score_prefers_vendor_owned_product_entry(self) -> None:
        entries = FakeRegistryClient().list_servers()["servers"]
        official = score_product_candidate(normalize_registry_entry(entries[0]))
        wrapped = score_product_candidate(normalize_registry_entry(entries[1]))
        self.assertGreater(official["product_score"], wrapped["product_score"])
        self.assertTrue(official["official_vendor_likelihood"])
        self.assertFalse(wrapped["official_vendor_likelihood"])

    def test_builder_returns_deduped_likely_product_entries(self) -> None:
        builder = ProductCatalogBuilder(registry_client=FakeRegistryClient())
        report = builder.build(page_budget=1, page_size=10, min_score=0.3)
        names = [item["registry_name"] for item in report["candidates"]]
        self.assertIn("com.notion/mcp", names)
        self.assertIn("finance/stock-market", names)
        notion = next(item for item in report["candidates"] if item["registry_name"] == "com.notion/mcp")
        self.assertEqual(notion["product_key"], "notion")


if __name__ == "__main__":
    unittest.main()
