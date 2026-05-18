from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .server import default_db_path
from .service import ToolMemoryService


def default_benchmarks_path() -> Path:
    return Path(__file__).resolve().parents[2] / "benchmarks" / "shortlist_regression_queries.json"


class ShortlistBenchmark:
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
        preferred_candidate_refs = {str(item) for item in case.get("preferred_candidate_refs", [])}

        shortlist = self.service.propose_tool_options(query, limit=limit)
        options = shortlist.get("options", [])
        scored_options = [self._score_option(option, expected_keywords) for option in options]

        top_hit = scored_options[0]["keyword_hit"] if scored_options else False
        any_hit = any(item["keyword_hit"] for item in scored_options)
        preferred_hit = any(
            item["option"].get("candidate_ref") in preferred_candidate_refs
            for item in scored_options
        ) if preferred_candidate_refs else None
        top_preferred_hit = (
            bool(scored_options)
            and scored_options[0]["option"].get("candidate_ref") in preferred_candidate_refs
        ) if preferred_candidate_refs else None

        top_source_profile = scored_options[0]["option"].get("source_profile") if scored_options else None
        shortlist_source_profiles = [item["option"].get("source_profile") for item in scored_options]
        shortlist_sources = sorted(
            {
                source
                for item in scored_options
                for source in (((item["option"].get("provenance") or {}).get("sources")) or [])
            }
        )

        return {
            "id": case.get("id"),
            "query": query,
            "category": case.get("category"),
            "notes": case.get("notes"),
            "expected_keywords": expected_keywords,
            "preferred_candidate_refs": sorted(preferred_candidate_refs),
            "metrics": {
                "top_result_keyword_hit": top_hit,
                "any_shortlist_keyword_hit": any_hit,
                "preferred_candidate_hit": preferred_hit,
                "top_preferred_candidate_hit": top_preferred_hit,
                "top_source_profile": top_source_profile,
                "source_profile_count": len(set(profile for profile in shortlist_source_profiles if profile)),
            },
            "diagnostics": {
                "recommended_candidate_ref": shortlist.get("recommended_candidate_ref"),
                "official_registry_mode": shortlist.get("official_registry_mode"),
                "diversity": shortlist.get("diversity"),
                "shortlist_sources": shortlist_sources,
                "shortlist_source_profiles": shortlist_source_profiles,
                "warnings": shortlist.get("warnings", []),
            },
            "options": [
                {
                    "candidate_ref": item["option"].get("candidate_ref"),
                    "title": item["option"].get("title"),
                    "description": item["option"].get("description"),
                    "source": item["option"].get("source"),
                    "source_profile": item["option"].get("source_profile"),
                    "provenance": item["option"].get("provenance"),
                    "installability": item["option"].get("installability"),
                    "base_rank_score": item["option"].get("base_rank_score"),
                    "diversity_adjusted_rank_score": item["option"].get("diversity_adjusted_rank_score"),
                    "keyword_hit": item["keyword_hit"],
                    "matched_keywords": item["matched_keywords"],
                }
                for item in scored_options
            ],
        }

    def _score_option(self, option: dict[str, Any], expected_keywords: list[str]) -> dict[str, Any]:
        haystack = " ".join(
            filter(
                None,
                [
                    str(option.get("candidate_ref") or ""),
                    str(option.get("title") or ""),
                    str(option.get("description") or ""),
                ],
            )
        ).lower()
        matched_keywords = [keyword for keyword in expected_keywords if keyword in haystack]
        return {
            "option": option,
            "keyword_hit": bool(matched_keywords),
            "matched_keywords": matched_keywords,
        }

    def _summarize(self, cases: list[dict[str, Any]]) -> dict[str, Any]:
        total = len(cases)
        top_hits = sum(1 for case in cases if case["metrics"]["top_result_keyword_hit"])
        any_hits = sum(1 for case in cases if case["metrics"]["any_shortlist_keyword_hit"])
        preferred_cases = [case for case in cases if case["metrics"]["preferred_candidate_hit"] is not None]
        preferred_hits = sum(1 for case in preferred_cases if case["metrics"]["preferred_candidate_hit"])
        top_preferred_hits = sum(1 for case in preferred_cases if case["metrics"]["top_preferred_candidate_hit"])
        mixed_profiles = sum(1 for case in cases if case["metrics"]["source_profile_count"] > 1)
        official_top = sum(1 for case in cases if case["metrics"]["top_source_profile"] == "official")
        local_top = sum(1 for case in cases if case["metrics"]["top_source_profile"] == "local")
        smithery_top = sum(1 for case in cases if case["metrics"]["top_source_profile"] == "smithery")
        pulse_top = sum(1 for case in cases if case["metrics"]["top_source_profile"] == "pulse")
        return {
            "total_queries": total,
            "top_result_keyword_hits": top_hits,
            "any_shortlist_keyword_hits": any_hits,
            "preferred_candidate_cases": len(preferred_cases),
            "preferred_candidate_hits": preferred_hits,
            "top_preferred_candidate_hits": top_preferred_hits,
            "mixed_source_profile_shortlists": mixed_profiles,
            "top_source_profile_counts": {
                "official": official_top,
                "local": local_top,
                "smithery": smithery_top,
                "pulse": pulse_top,
            },
        }


def load_benchmarks(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("Benchmark file must contain a JSON list.")
    return [dict(item) for item in payload]


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Shortlist Benchmark",
        "",
        f"- Query count: {report['summary']['total_queries']}",
        f"- Top-result keyword hits: {report['summary']['top_result_keyword_hits']}",
        f"- Any-shortlist keyword hits: {report['summary']['any_shortlist_keyword_hits']}",
        f"- Preferred-candidate cases: {report['summary']['preferred_candidate_cases']}",
        f"- Preferred-candidate hits: {report['summary']['preferred_candidate_hits']}",
        f"- Top preferred-candidate hits: {report['summary']['top_preferred_candidate_hits']}",
        f"- Mixed source-profile shortlists: {report['summary']['mixed_source_profile_shortlists']}",
        "",
    ]
    top_source_counts = report["summary"]["top_source_profile_counts"]
    lines.append(
        "- Top source profiles: "
        f"official={top_source_counts['official']} "
        f"local={top_source_counts['local']} "
        f"smithery={top_source_counts['smithery']} "
        f"pulse={top_source_counts['pulse']}"
    )
    lines.append("")

    for case in report["cases"]:
        lines.append(f"## {case['id']}: {case['query']}")
        if case.get("category"):
            lines.append(f"- Category: {case['category']}")
        if case.get("notes"):
            lines.append(f"- Notes: {case['notes']}")
        lines.append(f"- Top hit: {case['metrics']['top_result_keyword_hit']}")
        lines.append(f"- Any shortlist hit: {case['metrics']['any_shortlist_keyword_hit']}")
        if case["metrics"]["preferred_candidate_hit"] is not None:
            lines.append(f"- Preferred candidate hit: {case['metrics']['preferred_candidate_hit']}")
            lines.append(f"- Top preferred candidate hit: {case['metrics']['top_preferred_candidate_hit']}")
        lines.append(f"- Top source profile: {case['metrics']['top_source_profile']}")
        lines.append(f"- Source profile count: {case['metrics']['source_profile_count']}")
        lines.append(f"- Recommended candidate: {case['diagnostics']['recommended_candidate_ref']}")
        lines.append(f"- Official registry mode: {case['diagnostics']['official_registry_mode']}")
        if case["diagnostics"]["warnings"]:
            lines.append(f"- Warnings: {' | '.join(case['diagnostics']['warnings'])}")
        lines.append("")
        for option in case["options"]:
            lines.append(
                f"- {option['candidate_ref']} | profile={option['source_profile']} | source={option['source']} | "
                f"installability={option['installability']} | base={option['base_rank_score']} | "
                f"adjusted={option['diversity_adjusted_rank_score']} | keyword_hit={option['keyword_hit']} | "
                f"matched={', '.join(option['matched_keywords']) or '-'}"
            )
        lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a shortlist benchmark over real propose_tool_options queries."
    )
    parser.add_argument(
        "--benchmarks-file",
        default=str(default_benchmarks_path()),
        help="Path to a JSON shortlist benchmark file. Defaults to ./benchmarks/shortlist_regression_queries.json",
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
    service = ToolMemoryService(Path(args.db_path).expanduser().resolve())
    try:
        runner = ShortlistBenchmark(service, benchmark_file=benchmark_path)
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
