from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tool_memory_mcp.natural_language import NaturalLanguageAssistant
from tool_memory_mcp.service import ToolMemoryService


class FakeRegistryClient:
    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        payload = {
            "servers": [
                {
                    "server": {
                        "name": "finance/stock-market",
                        "title": "Stock Market MCP",
                        "description": "Stock prices, company data, quotes, and market movers.",
                        "version": "1.0.0",
                        "websiteUrl": "https://example.com/stocks",
                        "repository": {"url": "https://github.com/example/stocks", "source": "github"},
                        "remotes": [{"type": "streamable-http", "url": "https://example.com/mcp"}],
                    },
                    "_meta": {
                        "io.modelcontextprotocol.registry/official": {
                            "status": "active",
                            "isLatest": True,
                            "publishedAt": "2026-03-20T10:00:00Z",
                            "updatedAt": "2026-03-21T10:00:00Z",
                        }
                    },
                }
            ],
            "metadata": {},
        }
        if not search:
            return payload

        lowered = search.lower()
        filtered = []
        for entry in payload["servers"]:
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
        return self.list_servers()

    def get_version(self, registry_name: str, version: str) -> dict:
        return self.list_servers()["servers"][0]


class FakeResponsesClient:
    def __init__(self) -> None:
        self.calls = 0

    def create_response(self, *, instructions, input_items, tools, tool_choice="auto", max_output_tokens=800):
        self.calls += 1
        if self.calls == 1:
            return {
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_1",
                        "name": "search_tool_memory",
                        "arguments": '{"query":"stock market mcp"}',
                    }
                ]
            }
        if self.calls == 2:
            return {
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_2",
                        "name": "explore_registry",
                        "arguments": '{"query":"stock market mcp"}',
                    }
                ]
            }
        return {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "I searched local memory first, then explored the registry and found Stock Market MCP as the best candidate.",
                        }
                    ],
                }
            ],
            "output_text": "I searched local memory first, then explored the registry and found Stock Market MCP as the best candidate.",
        }


class DisabledSmitheryClient:
    def search_servers(self, *, query: str, page_size: int = 10, page: int = 1, top_k: int = 50) -> dict:
        return {"servers": []}


class DisabledReferenceClient:
    def list_servers(self) -> list:
        return []


class NaturalLanguageAssistantTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        db_path = Path(self.tempdir.name) / "tool-memory.db"
        self.service = ToolMemoryService(
            db_path,
            registry_client=FakeRegistryClient(),
            smithery_client=DisabledSmitheryClient(),
            reference_client=DisabledReferenceClient(),
        )

    def tearDown(self) -> None:
        self.service.close()
        self.tempdir.cleanup()

    def test_request_triggers_search_then_explore(self) -> None:
        assistant = NaturalLanguageAssistant(self.service, FakeResponsesClient())
        result = assistant.handle_request("i want stock market mcp")
        self.assertEqual(
            [action["tool"] for action in result["actions"]],
            ["search_tool_memory", "explore_registry"],
        )
        self.assertIn("best candidate", result["assistant_text"])

    def test_server_marks_natural_language_lookup_as_deprecated_for_agents(self) -> None:
        from tool_memory_mcp.server import McpServer

        server = McpServer(self.service)
        with patch("tool_memory_mcp.server.OpenAIResponsesClient", return_value=FakeResponsesClient()):
            response = server._process_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "natural_language_lookup",
                        "arguments": {"request": "i want stock market mcp", "auto_add_best_match": False},
                    },
                }
            )
        assert response is not None
        payload = response["result"]["structuredContent"]
        self.assertTrue(payload["deprecated_for_agent_clients"])
        self.assertIn("propose_tool_options", payload["preferred_tools"])
        self.assertIn("Claude", payload["deprecation_note"])


if __name__ == "__main__":
    unittest.main()
