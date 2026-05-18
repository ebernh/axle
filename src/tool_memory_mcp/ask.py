from __future__ import annotations

import argparse
import json
from pathlib import Path

from .natural_language import NaturalLanguageAssistant
from .openai_api import OpenAIResponsesClient
from .server import default_db_path
from .service import ToolMemoryService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ask the tool-memory MCP in natural language using the OpenAI Responses API."
    )
    parser.add_argument("request", help="Natural-language request, for example: 'I want a stock market MCP'")
    parser.add_argument(
        "--db-path",
        default=str(default_db_path()),
        help="Path to the local SQLite database. Defaults to TOOL_MEMORY_MCP_DB or ./data/tool_memory.db",
    )
    parser.add_argument(
        "--auto-add-best-match",
        action="store_true",
        help="Allow the assistant to add one strong discovered match into local memory automatically.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    service = ToolMemoryService(Path(args.db_path).expanduser().resolve())
    try:
        assistant = NaturalLanguageAssistant(service, OpenAIResponsesClient())
        result = assistant.handle_request(
            args.request,
            auto_add_best_match=bool(args.auto_add_best_match),
        )
    finally:
        service.close()

    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
