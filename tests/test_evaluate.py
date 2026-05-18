from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tool_memory_mcp.evaluate import BatchEvaluator, NoSmitheryClient
from tool_memory_mcp.service import ToolMemoryService


class EvalRegistryClient:
    def __init__(self) -> None:
        self.payload = {
            "servers": [
                {
                    "server": {
                        "name": "example/remote-mcp",
                        "title": "Remote MCP",
                        "description": "Remote MCP for deterministic evaluation.",
                        "version": "1.0.0",
                        "websiteUrl": "https://example.com/remote",
                        "remotes": [{"type": "streamable-http", "url": "https://example.com/mcp"}],
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
                },
                {
                    "server": {
                        "name": "example/npm-mcp",
                        "title": "NPM MCP",
                        "description": "stdio MCP launched through npx.",
                        "version": "2.0.0",
                        "packages": [
                            {
                                "registryType": "npm",
                                "identifier": "@example/npm-mcp",
                                "version": "2.0.0",
                                "transport": {"type": "stdio"},
                                "environmentVariables": [],
                            }
                        ],
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
                },
                {
                    "server": {
                        "name": "example/manual-mcp",
                        "title": "Manual MCP",
                        "description": "Requires manual setup.",
                        "version": "0.1.0",
                        "websiteUrl": "https://example.com/manual",
                    },
                    "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active", "isLatest": True}},
                },
            ],
            "metadata": {},
        }

    def list_servers(self, *, limit: int = 30, cursor: str | None = None, search: str | None = None) -> dict:
        return self.payload

    def list_versions(self, registry_name: str, *, limit: int = 30) -> dict:
        servers = [entry for entry in self.payload["servers"] if entry["server"]["name"] == registry_name]
        return {"servers": servers, "metadata": {}}

    def get_version(self, registry_name: str, version: str) -> dict:
        for entry in self.payload["servers"]:
            server = entry["server"]
            if server["name"] == registry_name and server["version"] == version:
                return entry
        raise AssertionError("unexpected get_version call")


class EvalRuntimeManager:
    def smoke_test(self, launch_config: dict, provided_env: dict | None = None) -> dict:
        if launch_config.get("launch_mode") == "remote_http":
            return {"success": True, "message": "Remote MCP responded to initialize and tools/list.", "details": {}}
        return {"success": False, "message": "Timed out waiting for stdio MCP smoke test response.", "details": {}}


class DisabledReferenceClient:
    def list_servers(self) -> list:
        return []


class BatchEvaluatorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        db_path = Path(self.tempdir.name) / "tool-memory-eval.db"
        self.service = ToolMemoryService(
            db_path,
            registry_client=EvalRegistryClient(),
            smithery_client=NoSmitheryClient(),
            reference_client=DisabledReferenceClient(),
            runtime_manager=EvalRuntimeManager(),
        )

    def tearDown(self) -> None:
        self.service.close()
        self.tempdir.cleanup()

    def test_batch_evaluator_runs_prepare_install_smoke_and_review(self) -> None:
        evaluator = BatchEvaluator(self.service)
        report = evaluator.run(limit=5, page_budget=1, page_size=10)

        self.assertEqual(report["summary"]["total"], 2)
        self.assertEqual(report["summary"]["smoke_passed"], 1)
        self.assertEqual(report["summary"]["smoke_failed"], 1)

        refs = [item["candidate_ref"] for item in report["evaluations"]]
        self.assertEqual(refs, ["example/remote-mcp", "example/npm-mcp"])

        remote_eval = report["evaluations"][0]
        self.assertEqual(remote_eval["status"], "smoke_passed")
        self.assertTrue(remote_eval["smoke_test"]["smoke_test"]["success"])
        self.assertTrue(remote_eval["review"]["review"]["observation"]["smoke_test_passed"])

        npm_eval = report["evaluations"][1]
        self.assertEqual(npm_eval["status"], "smoke_failed")
        self.assertEqual(npm_eval["review"]["review"]["observation"]["failure_type"], "endpoint_timeout")
        self.assertEqual(npm_eval["review"]["review"]["observation"]["failure_scope"], "environment")

    def test_batch_evaluator_can_limit_to_remote_ready(self) -> None:
        evaluator = BatchEvaluator(self.service)
        report = evaluator.run(limit=5, page_budget=1, page_size=10, installabilities={"remote_ready"})

        self.assertEqual(report["summary"]["total"], 1)
        self.assertEqual(report["evaluations"][0]["candidate_ref"], "example/remote-mcp")
        self.assertEqual(report["evaluations"][0]["plan"]["installability"], "remote_ready")


if __name__ == "__main__":
    unittest.main()
