from __future__ import annotations

import json
from typing import Any

from .openai_api import OpenAIResponsesClient, extract_response_text
from .service import ToolMemoryService

ASSISTANT_INSTRUCTIONS = """
You are a tool-discovery planner for a local MCP server.

Your job is to help a user find the right MCP server for a task.

Rules:
- Treat the user's request as natural language.
- Always search local tool memory first.
- If local matches are weak or empty, explore the official MCP Registry.
- Do not add a tool to local memory unless the user clearly asks to save/add/remember it, or the caller explicitly enables auto_add_best_match.
- Keep the final answer short and practical.
- If you explored, mention the best one or two candidates and why they look relevant.
- If you added a tool, say which tool was saved locally.
""".strip()


class NaturalLanguageAssistant:
    def __init__(
        self,
        service: ToolMemoryService,
        responses_client: OpenAIResponsesClient,
    ) -> None:
        self.service = service
        self.responses_client = responses_client

    def handle_request(
        self,
        request: str,
        *,
        auto_add_best_match: bool = False,
        limit: int = 5,
    ) -> dict[str, Any]:
        if not request.strip():
            raise ValueError("request is required")

        executed_actions: list[dict[str, Any]] = []
        input_items: list[dict[str, Any]] = [{"role": "user", "content": request}]
        tools = self._tool_definitions(limit=limit, allow_add=auto_add_best_match or _looks_like_add_request(request))

        for _ in range(6):
            response = self.responses_client.create_response(
                instructions=self._instructions(auto_add_best_match=auto_add_best_match),
                input_items=input_items,
                tools=tools,
                tool_choice="auto",
            )
            response_output = response.get("output", [])
            function_calls = [item for item in response.get("output", []) if item.get("type") == "function_call"]
            if not function_calls:
                return {
                    "request": request,
                    "actions": executed_actions,
                    "assistant_text": extract_response_text(response),
                    "auto_add_best_match": auto_add_best_match,
                }

            for item in response_output:
                if item.get("type") in {"reasoning", "function_call"}:
                    input_items.append(item)

            for tool_call in function_calls:
                name = str(tool_call["name"])
                arguments = json.loads(tool_call.get("arguments") or "{}")
                result = self._execute_tool(name, arguments)
                executed_actions.append({"tool": name, "arguments": arguments, "result": result})
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": tool_call["call_id"],
                        "output": json.dumps(result),
                    }
                )

        raise RuntimeError("Natural-language assistant exceeded tool-call loop budget")

    def _instructions(self, *, auto_add_best_match: bool) -> str:
        add_rule = (
            "Auto-add is enabled. If exploration finds a strong best match, you may call add_tool_to_memory once."
            if auto_add_best_match
            else "Auto-add is disabled. Do not call add_tool_to_memory unless the user explicitly asks to save/add/remember a tool."
        )
        return f"{ASSISTANT_INSTRUCTIONS}\n\n{add_rule}"

    def _tool_definitions(self, *, limit: int, allow_add: bool) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "name": "search_tool_memory",
                "description": "Search the local SQLite-backed tool memory first.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Capability query for local search."},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                "strict": True,
            },
            {
                "type": "function",
                "name": "explore_registry",
                "description": "Explore the official MCP Registry when local results are weak or empty.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Capability query for registry exploration."},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                "strict": True,
            },
        ]
        if allow_add:
            tools.append(
                {
                    "type": "function",
                    "name": "add_tool_to_memory",
                    "description": "Persist a discovered registry candidate into local tool memory.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "registry_name": {"type": "string", "description": "Exact MCP Registry server name to add."},
                            "version": {"type": "string", "description": "Optional version override."},
                        },
                        "required": ["registry_name"],
                        "additionalProperties": False,
                    },
                    "strict": True,
                }
            )
        return tools

    def _execute_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "search_tool_memory":
            return self.service.search_local_tools(str(arguments["query"]), limit=5)
        if name == "explore_registry":
            return self.service.explore_registry(str(arguments["query"]), limit=5)
        if name == "add_tool_to_memory":
            return self.service.add_tool_to_memory(
                str(arguments["registry_name"]),
                version=str(arguments["version"]) if arguments.get("version") else None,
            )
        raise ValueError(f"Unknown natural-language assistant tool: {name}")


def _looks_like_add_request(request: str) -> bool:
    lowered = request.lower()
    trigger_terms = ("add ", "save ", "remember ", "store ", "keep ")
    return any(term in lowered for term in trigger_terms)
