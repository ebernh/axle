from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .server import default_db_path
from .service import ToolMemoryService
from .shortlist_benchmark import (
    ShortlistBenchmark,
    load_benchmarks,
    render_markdown,
)


def default_benchmarks_path() -> Path:
    return Path(__file__).resolve().parents[2] / "benchmarks" / "official_pulse_trial_queries.json"


class DisabledSmitheryClient:
    def search_servers(
        self,
        *,
        query: str,
        page_size: int = 10,
        page: int = 1,
        top_k: int = 50,
    ) -> dict[str, Any]:
        return {"servers": []}


def build_service(db_path: Path) -> ToolMemoryService:
    return ToolMemoryService(
        db_path.expanduser().resolve(),
        smithery_client=DisabledSmitheryClient(),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a shortlist benchmark with Smithery disabled so only the local official cache, Pulse, and local memory participate."
    )
    parser.add_argument(
        "--benchmarks-file",
        default=str(default_benchmarks_path()),
        help="Path to a JSON shortlist benchmark file. Defaults to ./benchmarks/official_pulse_trial_queries.json",
    )
    parser.add_argument("--limit", type=int, default=5, help="How many shortlist options to inspect per query.")
    parser.add_argument(
        "--db-path",
        default=str(default_db_path()),
        help="Path to the local SQLite database. Defaults to TOOL_MEMORY_MCP_DB or ./data/tool_memory.db",
    )
    parser.add_argument("--output", help="Optional path to write the JSON report.")
    parser.add_argument("--markdown-output", help="Optional path to write a markdown report.")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    benchmark_path = Path(args.benchmarks_file).expanduser().resolve()
    benchmarks = load_benchmarks(benchmark_path)
    service = build_service(Path(args.db_path))
    try:
        runner = ShortlistBenchmark(service, benchmark_file=benchmark_path)
        report = runner.run(benchmarks, limit=max(int(args.limit), 1))
    finally:
        service.close()

    report["source_mode"] = {
        "official_registry": "local_cache_or_live_fallback",
        "pulse": "enabled",
        "smithery": "disabled",
    }

    serialized = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized + "\n", encoding="utf-8")
    if args.markdown_output:
        markdown_path = Path(args.markdown_output).expanduser().resolve()
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(render_markdown(report) + "\n", encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
