from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .registry import normalize_registry_entry
from .server import default_db_path
from .service import ToolMemoryService

SUPPORTED_INSTALLABILITIES = {"remote_ready", "npm_ready", "pypi_ready"}


class NoSmitheryClient:
    def search_servers(self, *, query: str, page_size: int = 10, page: int = 1, top_k: int = 50) -> dict[str, Any]:
        return {"servers": []}


class BatchEvaluator:
    def __init__(self, service: ToolMemoryService) -> None:
        self.service = service

    def run(
        self,
        *,
        limit: int = 5,
        query: str | None = None,
        page_budget: int = 5,
        page_size: int = 50,
        latest_only: bool = True,
        allow_required_env: bool = False,
        installabilities: set[str] | None = None,
    ) -> dict[str, Any]:
        selection = self._select_candidates(
            limit=limit,
            query=query,
            page_budget=page_budget,
            page_size=page_size,
            latest_only=latest_only,
            allow_required_env=allow_required_env,
            installabilities=installabilities or SUPPORTED_INSTALLABILITIES,
        )
        evaluations = [self._evaluate_candidate(item["candidate_ref"]) for item in selection["candidates"]]
        return {
            "query": query,
            "mode": "registry_search" if query else "registry_sample",
            "selection": selection,
            "evaluations": evaluations,
            "summary": self._summarize_evaluations(evaluations),
        }

    def _select_candidates(
        self,
        *,
        limit: int,
        query: str | None,
        page_budget: int,
        page_size: int,
        latest_only: bool,
        allow_required_env: bool,
        installabilities: set[str],
    ) -> dict[str, Any]:
        if query:
            explored = self.service.explore_registry(
                query,
                limit=max(limit * 4, limit),
                page_budget=page_budget,
                page_size=page_size,
                latest_only=latest_only,
            )
            candidates = [
                self._selection_item_from_result(result)
                for result in explored["results"]
                if result["installability"] in installabilities
                and (allow_required_env or not result["required_env_vars"])
            ][:limit]
            return {
                "query": query,
                "candidates": candidates,
                "warnings": explored.get("warnings", []),
                "pages_checked": explored.get("pages_checked", 0),
                "candidates_considered": explored.get("candidates_considered", 0),
            }

        selected: list[dict[str, Any]] = []
        warnings: list[str] = []
        seen: set[str] = set()
        cursor: str | None = None
        pages_checked = 0
        candidates_considered = 0

        for _ in range(page_budget):
            payload = self.service.registry.list_servers(limit=page_size, cursor=cursor, search=None)
            pages_checked += 1
            for entry in payload.get("servers", []):
                candidate = normalize_registry_entry(entry)
                if candidate is None or not candidate.registry_name:
                    continue
                if latest_only and not candidate.is_latest:
                    continue
                candidates_considered += 1
                if candidate.registry_name in seen:
                    continue
                self.service.db.cache_registry_candidate(candidate)
                try:
                    prepared = self.service.prepare_tool_install(candidate.registry_name)
                except Exception as exc:
                    warnings.append(f"Skipping {candidate.registry_name}: {exc}")
                    continue
                if prepared["installability"] not in installabilities:
                    continue
                if not allow_required_env and prepared["required_env_vars"]:
                    continue
                selected.append(self._selection_item_from_plan(prepared))
                seen.add(candidate.registry_name)
                if len(selected) >= limit:
                    break
            if len(selected) >= limit:
                break
            cursor = (payload.get("metadata") or {}).get("nextCursor")
            if not cursor:
                break

        return {
            "query": None,
            "candidates": selected,
            "warnings": warnings,
            "pages_checked": pages_checked,
            "candidates_considered": candidates_considered,
        }

    def _evaluate_candidate(self, candidate_ref: str) -> dict[str, Any]:
        result: dict[str, Any] = {"candidate_ref": candidate_ref}
        try:
            plan = self.service.prepare_tool_install(candidate_ref)
            result["plan"] = plan
            install = self.service.install_tool_candidate(candidate_ref, confirm=True)
            result["install"] = install
            smoke = self.service.smoke_test_tool_install(install["install"]["install_id"])
            result["smoke_test"] = smoke
            review_hint = smoke.get("review_hint")
            if review_hint:
                review = self.service.review_installed_tool(
                    install_id=install["install"]["install_id"],
                    task=str(review_hint["task"]),
                    success=bool(review_hint["success"]),
                    quality_score=int(review_hint["quality_score"]),
                    would_reuse=bool(review_hint["would_reuse"]),
                    latency_ms=review_hint.get("latency_ms"),
                    notes=review_hint.get("notes"),
                    failure_type=review_hint.get("failure_type"),
                    failure_scope=review_hint.get("failure_scope"),
                    declared_auth_required=review_hint.get("declared_auth_required"),
                    observed_auth_required=review_hint.get("observed_auth_required"),
                    smoke_test_passed=review_hint.get("smoke_test_passed"),
                    setup_friction_score=review_hint.get("setup_friction_score"),
                    install_notes=review_hint.get("install_notes"),
                )
                result["review"] = review
            result["status"] = "smoke_passed" if smoke["smoke_test"]["success"] else "smoke_failed"
        except Exception as exc:
            result["status"] = "error"
            result["error"] = str(exc)
        return result

    def _selection_item_from_result(self, result: dict[str, Any]) -> dict[str, Any]:
        return {
            "candidate_ref": result["registry_name"],
            "title": result.get("title"),
            "installability": result.get("installability"),
            "recommended_launch_mode": result.get("recommended_launch_mode"),
            "required_env_vars": result.get("required_env_vars", []),
            "provenance": result.get("provenance"),
        }

    def _selection_item_from_plan(self, prepared: dict[str, Any]) -> dict[str, Any]:
        return {
            "candidate_ref": prepared["candidate_ref"],
            "title": (prepared.get("candidate") or {}).get("title"),
            "installability": prepared.get("installability"),
            "recommended_launch_mode": prepared.get("recommended_launch_mode"),
            "required_env_vars": prepared.get("required_env_vars", []),
            "provenance": (prepared.get("candidate") or {}).get("provenance"),
        }

    def _summarize_evaluations(self, evaluations: list[dict[str, Any]]) -> dict[str, Any]:
        total = len(evaluations)
        passed = sum(1 for item in evaluations if item.get("status") == "smoke_passed")
        failed = sum(1 for item in evaluations if item.get("status") == "smoke_failed")
        errored = sum(1 for item in evaluations if item.get("status") == "error")
        return {
            "total": total,
            "smoke_passed": passed,
            "smoke_failed": failed,
            "errors": errored,
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate a small batch of official MCP Registry servers using install planning, smoke tests, and structured reviews."
    )
    parser.add_argument("--query", help="Optional query to bias candidate selection before evaluation.")
    parser.add_argument("--limit", type=int, default=5, help="How many installable candidates to evaluate.")
    parser.add_argument("--page-budget", type=int, default=5, help="How many registry pages to inspect.")
    parser.add_argument("--page-size", type=int, default=50, help="Registry page size.")
    parser.add_argument(
        "--db-path",
        default=str(default_db_path()),
        help="Path to the local SQLite database. Defaults to TOOL_MEMORY_MCP_DB or ./data/tool_memory.db",
    )
    parser.add_argument(
        "--allow-required-env",
        action="store_true",
        help="Include candidates that declare required environment variables.",
    )
    parser.add_argument(
        "--installability",
        action="append",
        choices=sorted(SUPPORTED_INSTALLABILITIES),
        help="Restrict evaluation to one or more installability classes. Repeatable. Example: --installability remote_ready",
    )
    parser.add_argument(
        "--output",
        help="Optional path to write the full JSON report.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    service = ToolMemoryService(
        Path(args.db_path).expanduser().resolve(),
        smithery_client=NoSmitheryClient(),
    )
    try:
        evaluator = BatchEvaluator(service)
        report = evaluator.run(
            limit=max(int(args.limit), 1),
            query=args.query.strip() if isinstance(args.query, str) and args.query.strip() else None,
            page_budget=max(int(args.page_budget), 1),
            page_size=max(int(args.page_size), 1),
            allow_required_env=bool(args.allow_required_env),
            installabilities=set(args.installability) if args.installability else set(SUPPORTED_INSTALLABILITIES),
        )
    finally:
        service.close()

    serialized = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
