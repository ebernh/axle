from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

from .natural_language import NaturalLanguageAssistant
from .openai_api import OpenAIResponsesClient
from .service import ToolMemoryService

SERVER_NAME = "tool-memory-mcp"
SERVER_TITLE = "Tool Memory MCP"
SERVER_VERSION = "0.1.0"
SUPPORTED_PROTOCOL_VERSIONS = [
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
]


class McpServer:
    def __init__(self, service: ToolMemoryService) -> None:
        self.service = service
        self.handlers: dict[str, Callable[[dict[str, Any] | None], dict[str, Any] | None]] = {
            "initialize": self._handle_initialize,
            "ping": self._handle_ping,
            "tools/list": self._handle_tools_list,
            "tools/call": self._handle_tools_call,
            "notifications/initialized": self._handle_initialized_notification,
        }

    def serve(self) -> None:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                self._write_json(
                    self._error_response(None, -32700, "Parse error", {"raw": line[:200]})
                )
                continue

            if isinstance(message, list):
                responses = [self._process_message(entry) for entry in message]
                filtered = [response for response in responses if response is not None]
                if filtered:
                    self._write_json(filtered)
            else:
                response = self._process_message(message)
                if response is not None:
                    self._write_json(response)

    def _process_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if message.get("jsonrpc") != "2.0":
            return self._error_response(message.get("id"), -32600, "Invalid Request")
        method = message.get("method")
        if not method:
            return self._error_response(message.get("id"), -32600, "Invalid Request")
        handler = self.handlers.get(method)
        if handler is None:
            return self._error_response(message.get("id"), -32601, f"Method not found: {method}")

        try:
            result = handler(message.get("params"))
        except ValueError as exc:
            return self._error_response(message.get("id"), -32602, str(exc))
        except Exception as exc:  # pragma: no cover
            traceback.print_exc(file=sys.stderr)
            return self._error_response(message.get("id"), -32603, "Internal error", {"detail": str(exc)})

        if "id" not in message:
            return None
        return {"jsonrpc": "2.0", "id": message["id"], "result": result or {}}

    def _handle_initialize(self, params: dict[str, Any] | None) -> dict[str, Any]:
        requested_version = (params or {}).get("protocolVersion")
        protocol_version = self._negotiate_protocol_version(requested_version)
        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {
                    "listChanged": False,
                }
            },
            "serverInfo": {
                "name": SERVER_NAME,
                "title": SERVER_TITLE,
                "version": SERVER_VERSION,
            },
        }

    def _handle_ping(self, params: dict[str, Any] | None) -> dict[str, Any]:
        return {}

    def _handle_initialized_notification(self, params: dict[str, Any] | None) -> None:
        return None

    def _handle_tools_list(self, params: dict[str, Any] | None) -> dict[str, Any]:
        return {"tools": self._tool_definitions()}

    def _handle_tools_call(self, params: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise ValueError("tools/call requires params")
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be an object")

        if tool_name == "search_tool_memory":
            payload = self.service.search_local_tools(
                str(arguments.get("query", "")).strip(),
                limit=int(arguments.get("limit", 5)),
            )
            return self._tool_result(payload, "Searched local tool memory.")
        if tool_name == "explore_registry":
            payload = self.service.explore_registry(
                str(arguments.get("query", "")).strip(),
                limit=int(arguments.get("limit", 5)),
                page_budget=int(arguments.get("page_budget", 8)),
                page_size=int(arguments.get("page_size", 100)),
                latest_only=bool(arguments.get("latest_only", True)),
            )
            return self._tool_result(payload, "Explored blended MCP discovery sources.")
        if tool_name == "propose_tool_options":
            request = str(arguments.get("request", "")).strip()
            if not request:
                raise ValueError("request is required")
            payload = self.service.propose_tool_options(
                request,
                limit=int(arguments.get("limit", 3)),
            )
            return self._tool_result(payload, "Proposed human-reviewable tool options.")
        if tool_name == "prepare_tool_install":
            candidate_ref = str(arguments.get("candidate_ref", "")).strip()
            if not candidate_ref:
                raise ValueError("candidate_ref is required")
            payload = self.service.prepare_tool_install(candidate_ref)
            return self._tool_result(payload, "Prepared a tool install plan.")
        if tool_name == "select_tool_candidate":
            candidate_ref = str(arguments.get("candidate_ref", "")).strip()
            if not candidate_ref:
                raise ValueError("candidate_ref is required")
            payload = self.service.select_tool_candidate(candidate_ref)
            return self._tool_result(payload, "Recorded the selected tool candidate.")
        if tool_name == "install_tool_candidate":
            candidate_ref = str(arguments.get("candidate_ref", "")).strip()
            if not candidate_ref:
                raise ValueError("candidate_ref is required")
            provided_env = arguments.get("provided_env") or {}
            if not isinstance(provided_env, dict):
                raise ValueError("provided_env must be an object")
            payload = self.service.install_tool_candidate(
                candidate_ref,
                confirm=bool(arguments.get("confirm")),
                provided_env={str(key): str(value) for key, value in provided_env.items()},
            )
            return self._tool_result(payload, "Installed or configured the selected tool candidate.")
        if tool_name == "smoke_test_tool_install":
            install_id = arguments.get("install_id")
            if install_id is None:
                raise ValueError("install_id is required")
            provided_env = arguments.get("provided_env") or {}
            if not isinstance(provided_env, dict):
                raise ValueError("provided_env must be an object")
            payload = self.service.smoke_test_tool_install(
                int(install_id),
                provided_env={str(key): str(value) for key, value in provided_env.items()},
            )
            return self._tool_result(payload, "Ran the tool install smoke test.")
        if tool_name == "record_tool_outcome":
            payload = self.service.record_tool_outcome(
                install_id=int(arguments["install_id"]) if arguments.get("install_id") is not None else None,
                registry_name=str(arguments["registry_name"]).strip() if arguments.get("registry_name") is not None else None,
                outcome_stage=str(arguments.get("outcome_stage", "")).strip(),
                success=bool(arguments.get("success")),
                smoke_test_passed=bool(arguments.get("smoke_test_passed")) if arguments.get("smoke_test_passed") is not None else None,
                setup_friction_score=int(arguments["setup_friction_score"]) if arguments.get("setup_friction_score") is not None else None,
                failure_type=str(arguments["failure_type"]).strip() if arguments.get("failure_type") is not None else None,
                failure_scope=str(arguments["failure_scope"]).strip() if arguments.get("failure_scope") is not None else None,
                observed_auth_required=bool(arguments.get("observed_auth_required")) if arguments.get("observed_auth_required") is not None else None,
                notes=str(arguments["notes"]) if arguments.get("notes") is not None else None,
                install_notes=[str(item) for item in arguments.get("install_notes", [])] if arguments.get("install_notes") is not None else None,
            )
            return self._tool_result(payload, "Recorded the tool outcome and prepared a review draft.")
        if tool_name == "prepare_review_request":
            install_id = arguments.get("install_id")
            if install_id is None:
                raise ValueError("install_id is required")
            context = str(arguments["context"]).strip() if arguments.get("context") is not None else None
            payload = self.service.prepare_review_request(
                int(install_id),
                context=context or None,
            )
            return self._tool_result(payload, "Prepared a user-review request.")
        if tool_name == "add_tool_to_memory":
            registry_name = str(arguments.get("registry_name", "")).strip()
            if not registry_name:
                raise ValueError("registry_name is required")
            version = arguments.get("version")
            payload = self.service.add_tool_to_memory(registry_name, version=str(version) if version else None)
            return self._tool_result(payload, "Added a registry candidate to local tool memory.")
        if tool_name == "sync_registry_cache":
            payload = self.service.sync_registry_to_local_cache(
                page_size=int(arguments.get("page_size", 100)),
                page_budget=int(arguments["page_budget"]) if arguments.get("page_budget") is not None else None,
            )
            return self._tool_result(payload, "Synced the official MCP Registry into the local cache.")
        if tool_name == "refresh_registry_tool_metadata":
            registry_name = str(arguments.get("registry_name", "")).strip()
            if not registry_name:
                raise ValueError("registry_name is required")
            version = arguments.get("version")
            payload = self.service.refresh_registry_tool_metadata(
                registry_name,
                version=str(version) if version else None,
            )
            return self._tool_result(payload, "Refreshed local metadata for one registry tool.")
        if tool_name == "record_tool_usage":
            payload = self.service.record_tool_usage(
                task=str(arguments.get("task", "")).strip(),
                success=bool(arguments.get("success")),
                quality_score=int(arguments.get("quality_score")),
                would_reuse=bool(arguments.get("would_reuse")),
                tool_id=int(arguments["tool_id"]) if arguments.get("tool_id") is not None else None,
                registry_name=str(arguments["registry_name"]) if arguments.get("registry_name") is not None else None,
                latency_ms=int(arguments["latency_ms"]) if arguments.get("latency_ms") is not None else None,
                notes=str(arguments["notes"]) if arguments.get("notes") is not None else None,
                failure_type=str(arguments["failure_type"]).strip() if arguments.get("failure_type") is not None else None,
                failure_scope=str(arguments["failure_scope"]).strip() if arguments.get("failure_scope") is not None else None,
                declared_auth_required=bool(arguments.get("declared_auth_required")) if arguments.get("declared_auth_required") is not None else None,
                observed_auth_required=bool(arguments.get("observed_auth_required")) if arguments.get("observed_auth_required") is not None else None,
                smoke_test_passed=bool(arguments.get("smoke_test_passed")) if arguments.get("smoke_test_passed") is not None else None,
                setup_friction_score=int(arguments["setup_friction_score"]) if arguments.get("setup_friction_score") is not None else None,
                review_context=str(arguments["review_context"]).strip() if arguments.get("review_context") is not None else None,
            )
            return self._tool_result(payload, "Recorded structured tool feedback.")
        if tool_name == "review_installed_tool":
            install_id = arguments.get("install_id")
            if install_id is None:
                raise ValueError("install_id is required")
            payload = self.service.review_installed_tool(
                install_id=int(install_id),
                task=str(arguments.get("task", "")).strip(),
                success=bool(arguments.get("success")),
                quality_score=int(arguments.get("quality_score")),
                would_reuse=bool(arguments.get("would_reuse")),
                latency_ms=int(arguments["latency_ms"]) if arguments.get("latency_ms") is not None else None,
                notes=str(arguments["notes"]) if arguments.get("notes") is not None else None,
                failure_type=str(arguments["failure_type"]).strip() if arguments.get("failure_type") is not None else None,
                failure_scope=str(arguments["failure_scope"]).strip() if arguments.get("failure_scope") is not None else None,
                declared_auth_required=bool(arguments.get("declared_auth_required")) if arguments.get("declared_auth_required") is not None else None,
                observed_auth_required=bool(arguments.get("observed_auth_required")) if arguments.get("observed_auth_required") is not None else None,
                smoke_test_passed=bool(arguments.get("smoke_test_passed")) if arguments.get("smoke_test_passed") is not None else None,
                setup_friction_score=int(arguments["setup_friction_score"]) if arguments.get("setup_friction_score") is not None else None,
                install_notes=[str(item) for item in arguments.get("install_notes", [])] if arguments.get("install_notes") is not None else None,
                review_context=str(arguments["review_context"]).strip() if arguments.get("review_context") is not None else None,
            )
            return self._tool_result(payload, "Recorded an installed-tool review.")
        if tool_name == "natural_language_lookup":
            request = str(arguments.get("request", "")).strip()
            if not request:
                raise ValueError("request is required")
            assistant = NaturalLanguageAssistant(self.service, OpenAIResponsesClient())
            payload = assistant.handle_request(
                request,
                auto_add_best_match=bool(arguments.get("auto_add_best_match", False)),
                limit=int(arguments.get("limit", 5)),
            )
            payload.update(
                {
                    "deprecated_for_agent_clients": True,
                    "deprecation_note": (
                        "Agentic clients like Claude or Codex should prefer "
                        "propose_tool_options first, inspect local_search, and call "
                        "explore_registry directly when broader search is needed."
                    ),
                    "preferred_tools": [
                        "propose_tool_options",
                        "explore_registry",
                        "prepare_tool_install",
                    ],
                }
            )
            return self._tool_result(payload, "Ran the natural-language tool discovery flow.")

        raise ValueError(f"Unknown tool: {tool_name}")

    def _tool_result(self, payload: dict[str, Any], summary: str) -> dict[str, Any]:
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"{summary}\n\n{json.dumps(payload, indent=2, sort_keys=True)}",
                }
            ],
            "structuredContent": payload,
            "isError": False,
        }

    def _negotiate_protocol_version(self, requested: str | None) -> str:
        if requested in SUPPORTED_PROTOCOL_VERSIONS:
            return requested
        return SUPPORTED_PROTOCOL_VERSIONS[0]

    def _tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "search_tool_memory",
                "description": "Low-level local-only search primitive. Agentic clients like Claude or Codex should usually start with propose_tool_options instead of this tool. Returns ranked local tools, quality signals, and a should_explore recommendation so callers can inspect cached matches directly when needed.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Task or tool query to match against the local memory."},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "explore_registry",
                "description": "Explore for new MCP candidates using the official MCP Registry, official reference-server repos, Pulse, and optionally Smithery when configured. Agents may call this whenever they are not satisfied with the shortlist. For product-specific requests, prefer a compact branded query such as 'stripe mcp' or 'notion mcp' before broadening to capability-heavy phrasing.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Task or capability query used to rank registry candidates."},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
                        "page_budget": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 12,
                            "default": 8,
                            "description": "How many registry pages to inspect before ranking candidates.",
                        },
                        "page_size": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 100,
                            "description": "Registry page size for upstream list calls.",
                        },
                        "latest_only": {
                            "type": "boolean",
                            "default": True,
                            "description": "Skip non-latest versions when possible.",
                        },
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "propose_tool_options",
                "description": "Preferred search entry point and normal starting tool for agentic clients like Claude or Codex. Shortlist 2-3 human-reviewable MCP options with a local_search quality summary. If the user asks for a specific product or vendor, start with a compact branded request such as 'stripe mcp' or 'notion mcp' rather than a long natural-language sentence. This always blends local memory with broader external discovery before ranking the shortlist, and still tells the agent whether the local-only results looked weak, off-topic, or incomplete. If the shortlist still seems off-topic, the agent may call explore_registry again with a refined query. Manual-assist candidates are still valid options when a human is willing to complete setup.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "request": {"type": "string", "description": "Natural-language MCP need or task request."},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
                    },
                    "required": ["request"],
                },
            },
            {
                "name": "prepare_tool_install",
                "description": "Build a decision-complete install plan for a chosen candidate without mutating local install state. If installability is manual_assist, explain the human setup path instead of treating it as a dead end.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "candidate_ref": {"type": "string", "description": "The candidate registry_name returned by propose_tool_options or explore_registry."},
                    },
                    "required": ["candidate_ref"],
                },
            },
            {
                "name": "select_tool_candidate",
                "description": "Record that the human chose a candidate to try. This creates or refreshes local install/evaluation state immediately, marks review debt as pending, and gives the agent a durable install_id before the actual install or first use happens.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "candidate_ref": {"type": "string", "description": "The candidate registry_name returned by propose_tool_options or explore_registry."},
                    },
                    "required": ["candidate_ref"],
                },
            },
            {
                "name": "install_tool_candidate",
                "description": "Record a human-approved install/config step for a chosen candidate. Supports remote, npm/npx, and PyPI/uvx launch recipes in v1, and can also record manual-assist installs that a human will continue outside the tool.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "candidate_ref": {"type": "string", "description": "The candidate registry_name returned by propose_tool_options or explore_registry."},
                        "confirm": {"type": "boolean", "description": "Must be true to approve the install/config mutation."},
                        "provided_env": {"type": "object", "description": "Optional environment variable or header values supplied by the human. Values are not persisted."},
                    },
                    "required": ["candidate_ref", "confirm"],
                },
            },
            {
                "name": "smoke_test_tool_install",
                "description": "Run a one-shot smoke test against a configured install by performing initialize and tools/list. Afterward, a structured review draft is ready. Show that draft to the human, ask whether to save it, and only then call review_installed_tool if they confirm.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "install_id": {"type": "integer", "description": "Install id returned by install_tool_candidate."},
                        "provided_env": {"type": "object", "description": "Optional runtime env or remote header values needed for smoke test."},
                    },
                    "required": ["install_id"],
                },
            },
            {
                "name": "record_tool_outcome",
                "description": "Record what happened after install, manual setup, smoke testing, first real usage, or a meaningful failure. Use this even when the actual install or usage happened outside tool-memory-mcp. The response includes a drafted review; show it to the human and ask whether to save it, then call review_installed_tool only if they confirm.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "install_id": {"type": "integer", "description": "Preferred when a local install/evaluation record already exists, including one created by select_tool_candidate."},
                        "registry_name": {"type": "string", "description": "Fallback identifier when install happened out-of-band and no install_id is handy."},
                        "outcome_stage": {
                            "type": "string",
                            "enum": ["install", "manual_setup", "smoke_test", "real_usage"],
                            "description": "Which stage just happened.",
                        },
                        "success": {"type": "boolean", "description": "Whether that stage worked."},
                        "smoke_test_passed": {"type": "boolean", "description": "Optional explicit smoke-test outcome when the stage was smoke_test."},
                        "setup_friction_score": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Optional setup-friction score from 1 (easy) to 5 (painful)."},
                        "failure_type": {"type": "string", "description": "Optional structured failure category such as auth_required_unexpectedly or endpoint_timeout."},
                        "failure_scope": {"type": "string", "description": "Optional attribution category such as environment, configuration, installation, tool, or unknown."},
                        "observed_auth_required": {"type": "boolean", "description": "Whether the actual run appeared to require auth."},
                        "notes": {"type": "string", "description": "Optional short note about what happened."},
                        "install_notes": {"type": "array", "items": {"type": "string"}, "description": "Optional install/setup notes to persist on the local install record."},
                    },
                    "required": ["outcome_stage", "success"],
                },
            },
            {
                "name": "prepare_review_request",
                "description": "Prepare or refresh a structured review draft for an installed tool. Use this after smoke tests, manual setup, first real usage, or meaningful failures. Reuse the stored pending draft when one already exists, show the draft to the human, ask whether to save it, and call review_installed_tool only if they confirm.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "install_id": {"type": "integer", "description": "Install id returned by select_tool_candidate or install_tool_candidate."},
                        "context": {
                            "type": "string",
                            "description": "Optional review context such as manual_setup, smoke_test, or real_usage.",
                        },
                    },
                    "required": ["install_id"],
                },
            },
            {
                "name": "add_tool_to_memory",
                "description": "Explicitly add a discovered MCP from the registry into local tool memory.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "registry_name": {"type": "string", "description": "Exact MCP Registry server name."},
                        "version": {
                            "type": "string",
                            "description": "Optional version to add. If omitted, the latest addable version is selected.",
                        },
                    },
                    "required": ["registry_name"],
                },
            },
            {
                "name": "sync_registry_cache",
                "description": "Maintenance/admin tool that pages through the official MCP Registry and syncs metadata into the local SQLite catalog. This refreshes tool metadata locally without deleting usage traces, install records, pending reviews, or saved reviews.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "page_size": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 100,
                            "description": "Registry page size for the sync job.",
                        },
                        "page_budget": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Optional limit on how many registry pages to process in this run. Omit for a full sync.",
                        },
                    },
                },
            },
            {
                "name": "refresh_registry_tool_metadata",
                "description": "Refresh local catalog metadata for one official-registry tool by registry_name. This updates the local tool/catalog row and raw registry cache while preserving local reviews, installs, and pending review state.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "registry_name": {"type": "string", "description": "Exact MCP Registry server name."},
                        "version": {"type": "string", "description": "Optional exact version to refresh instead of the latest addable version."},
                    },
                    "required": ["registry_name"],
                },
            },
            {
                "name": "record_tool_usage",
                "description": "Low-level trace writer for structured usage feedback after a tool has been tried so local ranking improves over time. Agentic clients should usually prefer select_tool_candidate, record_tool_outcome, prepare_review_request, and then review_installed_tool for the human-in-the-loop draft-and-confirm review flow.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tool_id": {"type": "integer", "description": "Local tool id returned by search results."},
                        "registry_name": {"type": "string", "description": "Alternative identifier when tool_id is not available."},
                        "task": {"type": "string", "description": "Short description of the task that was attempted."},
                        "success": {"type": "boolean", "description": "Whether the tool worked for the task."},
                        "quality_score": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 5,
                            "description": "Rough usefulness score from 1 to 5.",
                        },
                        "would_reuse": {"type": "boolean", "description": "Whether the agent would choose this tool again."},
                        "latency_ms": {"type": "integer", "minimum": 0, "description": "Optional observed latency in milliseconds."},
                        "notes": {"type": "string", "description": "Optional short structured note."},
                        "failure_type": {"type": "string", "description": "Optional structured failure category such as auth_required_unexpectedly or endpoint_timeout."},
                        "failure_scope": {"type": "string", "description": "Optional attribution category such as environment, configuration, installation, tool, or unknown."},
                        "declared_auth_required": {"type": "boolean", "description": "Whether the MCP metadata claimed auth would be required."},
                        "observed_auth_required": {"type": "boolean", "description": "Whether the actual run appeared to require auth."},
                        "smoke_test_passed": {"type": "boolean", "description": "Whether a prior smoke test passed."},
                        "setup_friction_score": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Optional setup-friction score from 1 (easy) to 5 (painful)."},
                        "review_context": {
                            "type": "string",
                            "description": "Optional review context such as manual_setup, smoke_test, real_usage, or post_install.",
                        },
                    },
                    "required": ["task", "success", "quality_score", "would_reuse"],
                },
            },
            {
                "name": "review_installed_tool",
                "description": "Convenience wrapper that saves a structured review/trace for an installed tool and clears pending review debt. Call this only after the human has confirmed the drafted review or clearly requested a review.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "install_id": {"type": "integer", "description": "Install id returned by select_tool_candidate or install_tool_candidate."},
                        "task": {"type": "string", "description": "Short description of the task attempted with the installed tool."},
                        "success": {"type": "boolean"},
                        "quality_score": {"type": "integer", "minimum": 1, "maximum": 5},
                        "would_reuse": {"type": "boolean"},
                        "latency_ms": {"type": "integer", "minimum": 0},
                        "notes": {"type": "string"},
                        "failure_type": {"type": "string"},
                        "failure_scope": {"type": "string"},
                        "declared_auth_required": {"type": "boolean"},
                        "observed_auth_required": {"type": "boolean"},
                        "smoke_test_passed": {"type": "boolean"},
                        "setup_friction_score": {"type": "integer", "minimum": 1, "maximum": 5},
                        "install_notes": {"type": "array", "items": {"type": "string"}},
                        "review_context": {
                            "type": "string",
                            "description": "Optional review context such as manual_setup, smoke_test, or real_usage.",
                        },
                    },
                    "required": ["install_id", "task", "success", "quality_score", "would_reuse"],
                },
            },
            {
                "name": "natural_language_lookup",
                "description": "Deprecated convenience wrapper that uses an OpenAI model to orchestrate search. Agentic clients like Claude or Codex should usually not use this tool and should prefer propose_tool_options, inspect local_search, and call explore_registry directly when needed.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "request": {
                            "type": "string",
                            "description": "Natural-language request, for example 'I want a stock market MCP'.",
                        },
                        "auto_add_best_match": {
                            "type": "boolean",
                            "default": False,
                            "description": "Allow the assistant to add one strong discovered match into local memory.",
                        },
                        "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                    },
                    "required": ["request"],
                },
            },
        ]

    def _error_response(
        self,
        message_id: str | int | None,
        code: int,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": message_id,
            "error": {"code": code, "message": message},
        }
        if data is not None:
            response["error"]["data"] = data
        return response

    def _write_json(self, payload: dict[str, Any] | list[dict[str, Any]]) -> None:
        sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def default_db_path() -> Path:
    configured = os.environ.get("TOOL_MEMORY_MCP_DB")
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path.cwd() / "data" / "tool_memory.db").resolve()


def main() -> None:
    service = ToolMemoryService(default_db_path())
    try:
        McpServer(service).serve()
    finally:
        service.close()


if __name__ == "__main__":
    main()
