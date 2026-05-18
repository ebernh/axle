from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from .server import default_db_path
from .service import ToolMemoryService


def default_benchmarks_path() -> Path:
    return Path(__file__).resolve().parents[2] / "benchmarks" / "default_queries.json"


class RetrievalBenchmark:
    def __init__(self, service: ToolMemoryService, *, benchmark_file: Path | None = None) -> None:
        self.service = service
        self.benchmark_file = benchmark_file

    def run(self, benchmarks: list[dict[str, Any]], *, limit: int = 5) -> dict[str, Any]:
        cases = [self._run_case(case, limit=limit) for case in benchmarks]
        return {
            "benchmark_file": str(self.benchmark_file or default_benchmarks_path()),
            "limit": limit,
            "cases": cases,
            "summary": self._summarize(cases),
        }

    def _run_case(self, case: dict[str, Any], *, limit: int) -> dict[str, Any]:
        query = str(case["query"])
        expected_keywords = [str(item).lower() for item in case.get("expected_keywords", [])]
        preferred_registry_names = {str(item) for item in case.get("preferred_registry_names", [])}
        explored = self.service.explore_registry(query, limit=limit)
        top_results = explored.get("results", [])
        scored_results = [self._score_result(result, expected_keywords) for result in top_results]

        top_hit = scored_results[0]["keyword_hit"] if scored_results else False
        any_hit = any(item["keyword_hit"] for item in scored_results)
        registry_hit = any(
            item["keyword_hit"] and "registry" in ((item["result"].get("provenance") or {}).get("sources") or [])
            for item in scored_results
        )
        official_hit = any(
            item["keyword_hit"]
            and any(
                source in {"registry", "reference"}
                for source in (((item["result"].get("provenance") or {}).get("sources")) or [])
            )
            for item in scored_results
        )
        installable_hit = any(
            item["keyword_hit"] and item["result"].get("installability") != "manual_assist"
            for item in scored_results
        )
        preferred_registry_hit = any(
            item["result"].get("registry_name") in preferred_registry_names
            for item in scored_results
        ) if preferred_registry_names else None
        top_preferred_registry_hit = (
            bool(scored_results)
            and scored_results[0]["result"].get("registry_name") in preferred_registry_names
        ) if preferred_registry_names else None

        return {
            "id": case.get("id"),
            "query": query,
            "notes": case.get("notes"),
            "prefer_registry_backed": bool(case.get("prefer_registry_backed", False)),
            "expected_keywords": expected_keywords,
            "preferred_registry_names": sorted(preferred_registry_names),
            "metrics": {
                "top_result_keyword_hit": top_hit,
                "any_top_results_keyword_hit": any_hit,
                "registry_backed_keyword_hit": registry_hit,
                "official_source_keyword_hit": official_hit,
                "installable_keyword_hit": installable_hit,
                "preferred_registry_hit": preferred_registry_hit,
                "top_preferred_registry_hit": top_preferred_registry_hit,
            },
            "results": [
                {
                    "registry_name": item["result"].get("registry_name"),
                    "title": item["result"].get("title"),
                    "description": item["result"].get("description"),
                    "source": item["result"].get("discovery_source"),
                    "provenance": item["result"].get("provenance"),
                    "installability": item["result"].get("installability"),
                    "discovery_score": item["result"].get("discovery_score"),
                    "keyword_hit": item["keyword_hit"],
                    "matched_keywords": item["matched_keywords"],
                }
                for item in scored_results
            ],
            "warnings": explored.get("warnings", []),
        }

    def _score_result(self, result: dict[str, Any], expected_keywords: list[str]) -> dict[str, Any]:
        haystack = " ".join(
            filter(
                None,
                [
                    str(result.get("registry_name") or ""),
                    str(result.get("title") or ""),
                    str(result.get("description") or ""),
                ],
            )
        ).lower()
        matched_keywords = [keyword for keyword in expected_keywords if keyword in haystack]
        return {
            "result": result,
            "keyword_hit": bool(matched_keywords),
            "matched_keywords": matched_keywords,
        }

    def _summarize(self, cases: list[dict[str, Any]]) -> dict[str, Any]:
        total = len(cases)
        top_hits = sum(1 for case in cases if case["metrics"]["top_result_keyword_hit"])
        any_hits = sum(1 for case in cases if case["metrics"]["any_top_results_keyword_hit"])
        registry_hits = sum(1 for case in cases if case["metrics"]["registry_backed_keyword_hit"])
        official_hits = sum(1 for case in cases if case["metrics"]["official_source_keyword_hit"])
        installable_hits = sum(1 for case in cases if case["metrics"]["installable_keyword_hit"])
        preferred_cases = [case for case in cases if case["metrics"]["preferred_registry_hit"] is not None]
        preferred_hits = sum(1 for case in preferred_cases if case["metrics"]["preferred_registry_hit"])
        top_preferred_hits = sum(1 for case in preferred_cases if case["metrics"]["top_preferred_registry_hit"])
        return {
            "total_queries": total,
            "top_result_keyword_hits": top_hits,
            "any_result_keyword_hits": any_hits,
            "registry_backed_keyword_hits": registry_hits,
            "official_source_keyword_hits": official_hits,
            "installable_keyword_hits": installable_hits,
            "preferred_registry_cases": len(preferred_cases),
            "preferred_registry_hits": preferred_hits,
            "top_preferred_registry_hits": top_preferred_hits,
        }


def load_benchmarks(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("Benchmark file must contain a JSON list.")
    return [dict(item) for item in payload]


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Retrieval Benchmark",
        "",
        f"- Query count: {report['summary']['total_queries']}",
        f"- Top-result keyword hits: {report['summary']['top_result_keyword_hits']}",
        f"- Any-result keyword hits: {report['summary']['any_result_keyword_hits']}",
        f"- Registry-backed keyword hits: {report['summary']['registry_backed_keyword_hits']}",
        f"- Official-source keyword hits: {report['summary']['official_source_keyword_hits']}",
        f"- Installable keyword hits: {report['summary']['installable_keyword_hits']}",
        f"- Preferred-registry cases: {report['summary']['preferred_registry_cases']}",
        f"- Preferred-registry hits: {report['summary']['preferred_registry_hits']}",
        f"- Top preferred-registry hits: {report['summary']['top_preferred_registry_hits']}",
        "",
    ]
    for case in report["cases"]:
        lines.append(f"## {case['id']}: {case['query']}")
        if case.get("notes"):
            lines.append(f"- Notes: {case['notes']}")
        lines.append(f"- Top hit: {case['metrics']['top_result_keyword_hit']}")
        lines.append(f"- Any hit: {case['metrics']['any_top_results_keyword_hit']}")
        lines.append(f"- Registry-backed hit: {case['metrics']['registry_backed_keyword_hit']}")
        lines.append(f"- Official-source hit: {case['metrics']['official_source_keyword_hit']}")
        lines.append(f"- Installable hit: {case['metrics']['installable_keyword_hit']}")
        if case["metrics"]["preferred_registry_hit"] is not None:
            lines.append(f"- Preferred registry hit: {case['metrics']['preferred_registry_hit']}")
            lines.append(f"- Top preferred registry hit: {case['metrics']['top_preferred_registry_hit']}")
        if case["warnings"]:
            lines.append(f"- Warnings: {' | '.join(case['warnings'])}")
        lines.append("")
        for result in case["results"]:
            lines.append(
                f"- {result['registry_name']} | source={result['source']} | installability={result['installability']} | keyword_hit={result['keyword_hit']} | matched={', '.join(result['matched_keywords']) or '-'}"
            )
        lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a retrieval benchmark over a fixed set of MCP search queries."
    )
    parser.add_argument(
        "--benchmarks-file",
        default=str(default_benchmarks_path()),
        help="Path to a JSON benchmark file. Defaults to ./benchmarks/default_queries.json",
    )
    parser.add_argument("--limit", type=int, default=5, help="How many results to inspect per query.")
    parser.add_argument(
        "--db-path",
        help="Optional SQLite path. If omitted, the benchmark uses a temporary empty database so local history does not affect retrieval.",
    )
    parser.add_argument("--output", help="Optional path to write the JSON report.")
    parser.add_argument("--markdown-output", help="Optional path to write a markdown report.")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    benchmark_path = Path(args.benchmarks_file).expanduser().resolve()
    benchmarks = load_benchmarks(benchmark_path)
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = (
            Path(args.db_path).expanduser().resolve()
            if args.db_path
            else Path(tmpdir) / default_db_path().name
        )
        service = ToolMemoryService(db_path)
        try:
            runner = RetrievalBenchmark(service, benchmark_file=benchmark_path)
            report = runner.run(benchmarks, limit=max(int(args.limit), 1))
        finally:
            service.close()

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
