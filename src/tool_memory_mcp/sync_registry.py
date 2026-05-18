from __future__ import annotations

import argparse
import json

from .server import default_db_path
from .service import ToolMemoryService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync the official MCP Registry into the local tool-memory SQLite catalog."
    )
    parser.add_argument("--page-size", type=int, default=100, help="Registry page size for the sync run.")
    parser.add_argument("--page-budget", type=int, help="Optional limit on how many registry pages to process.")
    parser.add_argument("--refresh-registry-name", help="Refresh one registry tool instead of running a full sync.")
    parser.add_argument("--version", help="Optional exact version when refreshing one registry tool.")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    service = ToolMemoryService(default_db_path())
    try:
        if args.refresh_registry_name:
            payload = service.refresh_registry_tool_metadata(
                args.refresh_registry_name,
                version=args.version,
            )
        else:
            payload = service.sync_registry_to_local_cache(
                page_size=args.page_size,
                page_budget=args.page_budget,
            )
        print(json.dumps(payload, indent=2, sort_keys=True))
    finally:
        service.close()


if __name__ == "__main__":
    main()
