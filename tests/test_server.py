from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tool_memory_mcp.server import McpServer
from tool_memory_mcp.service import ToolMemoryService


class StubRegistryClient:
    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        return {"servers": [], "metadata": {}}

    def list_versions(self, registry_name: str, *, limit: int = 30) -> dict:
        return {"servers": [], "metadata": {}}

    def get_version(self, registry_name: str, version: str) -> dict:
        raise AssertionError("not expected")


class StubReferenceClient:
    def list_servers(self) -> list:
        return []


class McpServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        db_path = Path(self.tempdir.name) / "tool-memory.db"
        self.service = ToolMemoryService(
            db_path,
            registry_client=StubRegistryClient(),
            reference_client=StubReferenceClient(),
        )
        self.server = McpServer(self.service)

    def tearDown(self) -> None:
        self.service.close()
        self.tempdir.cleanup()

    def test_initialize(self) -> None:
        response = self.server._process_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        assert response is not None
        self.assertEqual(response["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", response["result"]["capabilities"])

    def test_tools_list(self) -> None:
        response = self.server._process_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        assert response is not None
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertEqual(
            names,
            [
                "search_tool_memory",
                "explore_registry",
                "propose_tool_options",
                "prepare_tool_install",
                "select_tool_candidate",
                "install_tool_candidate",
                "smoke_test_tool_install",
                "record_tool_outcome",
                "prepare_review_request",
                "add_tool_to_memory",
                "sync_registry_cache",
                "refresh_registry_tool_metadata",
                "record_tool_usage",
                "review_installed_tool",
                "natural_language_lookup",
            ],
        )

    def test_search_tools_descriptions_make_explore_optional_for_agents(self) -> None:
        response = self.server._process_message(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}
        )
        assert response is not None
        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        local_description = tools["search_tool_memory"]["description"].lower()
        shortlist_description = tools["propose_tool_options"]["description"].lower()
        explore_description = tools["explore_registry"]["description"].lower()
        natural_language_description = tools["natural_language_lookup"]["description"].lower()
        smoke_description = tools["smoke_test_tool_install"]["description"].lower()
        select_description = tools["select_tool_candidate"]["description"].lower()
        outcome_description = tools["record_tool_outcome"]["description"].lower()
        review_prepare_description = tools["prepare_review_request"]["description"].lower()
        review_save_description = tools["review_installed_tool"]["description"].lower()
        sync_description = tools["sync_registry_cache"]["description"].lower()
        refresh_description = tools["refresh_registry_tool_metadata"]["description"].lower()
        self.assertIn("should usually start with propose_tool_options", local_description)
        self.assertIn("normal starting tool", shortlist_description)
        self.assertIn("specific product or vendor", shortlist_description)
        self.assertIn("stripe mcp", shortlist_description)
        self.assertIn("may call explore_registry", shortlist_description)
        self.assertIn("not satisfied", explore_description)
        self.assertIn("compact branded query", explore_description)
        self.assertIn("chose a candidate", select_description)
        self.assertIn("install/evaluation state", select_description)
        self.assertIn("structured review draft is ready", smoke_description)
        self.assertIn("outside tool-memory-mcp", outcome_description)
        self.assertIn("show it to the human", outcome_description)
        self.assertIn("show the draft", review_prepare_description)
        self.assertIn("clears pending review debt", review_save_description)
        self.assertIn("syncs metadata into the local sqlite catalog", sync_description)
        self.assertIn("preserving local reviews", refresh_description)
        self.assertIn("deprecated", natural_language_description)
        self.assertIn("should usually not use", natural_language_description)


if __name__ == "__main__":
    unittest.main()
