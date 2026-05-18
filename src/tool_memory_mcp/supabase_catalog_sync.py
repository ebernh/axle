from __future__ import annotations

import argparse
import json
from pathlib import Path

from .registry import RegistryClient
from .supabase_backend import SupabaseBackend


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync the official MCP Registry into the shared Supabase tools catalog."
    )
    parser.add_argument("--page-size", type=int, default=100, help="Registry page size. Defaults to 100.")
    parser.add_argument(
        "--page-budget",
        type=int,
        default=None,
        help="Optional maximum number of registry pages to sync.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    backend = SupabaseBackend.from_env()
    if backend is None:
        raise RuntimeError("SUPABASE_URL, SUPABASE_ANON_KEY, and SUPABASE_SERVICE_ROLE_KEY are required for catalog sync.")

    result = backend.sync_official_catalog(
        registry_client=RegistryClient(),
        page_size=max(int(args.page_size), 1),
        page_budget=args.page_budget,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
