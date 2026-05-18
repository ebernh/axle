from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .db import Database
from .env import get_env_var
from .models import RankedCandidate, RankedTool, RegistryCandidate, ToolInstallRecord
from .official_reference import OfficialReferenceClient
from .pulse import PulseClient, normalize_pulse_server
from .ranking import (
    GENERIC_CAPABILITY_TOKENS,
    compute_performance_score,
    compute_product_query_bonus,
    compute_pulse_ranking_bonus,
    compute_text_relevance,
    infer_product_anchor,
    rank_local_tool,
    rank_registry_candidate,
    tokenize,
)
from .registry import RegistryClient, normalize_registry_entry
from .runtime import RuntimeManager
from .smithery import SmitheryClient, normalize_smithery_server
from .supabase_backend import SupabaseBackend

SEARCH_STOPWORDS = {
    "a",
    "an",
    "and",
    "find",
    "for",
    "i",
    "mcp",
    "me",
    "need",
    "server",
    "the",
    "tool",
    "want",
    "with",
}

PRODUCT_QUERY_COMPACTION_STOPWORDS = {
    "access",
    "api",
    "content",
    "data",
    "database",
    "databases",
    "docs",
    "files",
    "for",
    "integration",
    "integrations",
    "interacting",
    "manage",
    "pages",
    "payment",
    "payments",
    "processing",
    "project",
    "projects",
    "read",
    "reading",
    "server",
    "tool",
    "tools",
    "use",
    "using",
    "workspace",
    "workspaces",
    "write",
    "writing",
}

# Small, explicit alias map to improve early retrieval without hiding the logic.
QUERY_ALIAS_EXPANSIONS: dict[str, list[str]] = {
    "postgres": ["postgresql", "server-postgres"],
    "postgresql": ["postgres", "server-postgres"],
    "filesystem": ["file system", "server-filesystem"],
    "github": ["pull requests", "issues"],
    "slack": ["workspace chat"],
    "calendar": ["scheduling"],
}


@dataclass(frozen=True)
class DiversityConfig:
    mode: str
    strength: float
    min_score_gap: float
    apply_from_rank: int
    strong_multiplier: float = 1.75


class ToolMemoryService:
    REGISTRY_SYNC_KEY = "official_registry"

    def __init__(
        self,
        db_path: Path,
        registry_client: RegistryClient | None = None,
        smithery_client: SmitheryClient | None = None,
        pulse_client: PulseClient | None = None,
        supabase_backend: SupabaseBackend | None = None,
        reference_client: OfficialReferenceClient | None = None,
        runtime_manager: RuntimeManager | None = None,
        reference_cache_ttl_hours: int = 24,
    ) -> None:
        self.db = Database(db_path)
        self.registry = registry_client or RegistryClient()
        self.smithery = smithery_client or self._default_smithery_client()
        self.pulse = pulse_client or self._default_pulse_client()
        self.supabase = supabase_backend or self._default_supabase_backend()
        self.references = reference_client or OfficialReferenceClient()
        self.runtime = runtime_manager or RuntimeManager()
        self.reference_cache_ttl = timedelta(hours=max(reference_cache_ttl_hours, 1))
        self.diversity_config = self._load_diversity_config()

    def close(self) -> None:
        self.db.close()

    def search_local_tools(self, query: str, *, limit: int = 5) -> dict[str, Any]:
        ranked: list[RankedTool] = []
        for tool in self.db.list_tools():
            summary = self.db.get_trace_summary(tool.tool_id)
            ranked.append(rank_local_tool(tool, query, summary))

        ranked.sort(key=lambda item: item.final_score, reverse=True)
        results = ranked[:limit]
        summary = self._summarize_local_search(query, results, requested_limit=limit)

        return {
            "query": query,
            "results": [self._serialize_ranked_tool(item) for item in results],
            "confidence": summary["top_score"],
            "top_score": summary["top_score"],
            "result_count": summary["result_count"],
            "quality_band": summary["quality_band"],
            "should_explore": summary["should_explore"],
            "explore_reason": summary["explore_reason"],
            "reason": summary["explore_reason"],
        }

    def explore_registry(
        self,
        query: str,
        *,
        limit: int = 5,
        page_budget: int = 8,
        page_size: int = 100,
        latest_only: bool = True,
    ) -> dict[str, Any]:
        candidates: dict[str, RegistryCandidate] = {}
        pages_checked = 0
        candidates_considered = 0
        search_terms_used: list[str] = []
        smithery_queries_used: list[str] = []
        pulse_queries_used: list[str] = []
        warnings: list[str] = []
        pulse_warnings: list[str] = []
        query_plan = self._build_query_plan(query)
        query_variants = query_plan["variants"]
        registry_term_plan = self._derive_multi_query_registry_terms(query_plan)
        compact_registry_required = any(item["is_compact"] for item in registry_term_plan)
        compact_registry_search_executed = False
        registry_sync_state = self.db.get_registry_sync_state(self.REGISTRY_SYNC_KEY)
        official_registry_mode = "local_cache" if self._has_local_official_catalog() else "live_fallback"
        fallback_warning: str | None = None
        if official_registry_mode == "live_fallback":
            fallback_warning = (
                "Official registry local cache is empty, so search fell back to the live registry. "
                "Run sync_registry_cache to refresh local official metadata."
            )

        if self.smithery is not None:
            for term in self._derive_multi_query_smithery_terms(query_plan):
                smithery_queries_used.append(term)
                try:
                    candidates_considered += self._collect_smithery_candidates(candidates, query=term, limit=limit)
                except RuntimeError as exc:
                    warnings.append(f"Smithery query '{term}' failed: {exc}")
                    continue

        if self.pulse is not None:
            for term in self._derive_multi_query_smithery_terms(query_plan):
                pulse_queries_used.append(term)
                try:
                    candidates_considered += self._collect_pulse_candidates(candidates, query=term, limit=limit)
                except RuntimeError as exc:
                    pulse_warnings.append(f"Pulse query '{term}' failed: {exc}")
                    continue

        try:
            reference_candidates, reference_warnings = self._search_reference_candidates(
                queries=query_variants,
                limit=max(limit * 3, limit),
            )
            warnings.extend(reference_warnings)
            for candidate in reference_candidates:
                candidates_considered += 1
                self._store_candidate(candidates, candidate)
        except RuntimeError as exc:
            warnings.append(str(exc))

        compact_registry_terms_used: list[str] = []
        for term_info in registry_term_plan:
            term = term_info["term"]
            if len(search_terms_used) >= page_budget:
                break
            try:
                if official_registry_mode == "local_cache":
                    pages, count = self._collect_local_registry_candidates(
                        candidates,
                        latest_only=latest_only,
                        limit=page_size,
                        search=term,
                    )
                else:
                    pages, count = self._collect_registry_candidates(
                        candidates,
                        latest_only=latest_only,
                        limit=page_size,
                        page_budget=1,
                        search=term,
                    )
            except RuntimeError as exc:
                warnings.append(f"Registry search '{term}' failed: {exc}")
                continue
            if term_info["is_compact"]:
                compact_registry_search_executed = True
                if term not in compact_registry_terms_used:
                    compact_registry_terms_used.append(term)
            if pages == 0:
                continue
            search_terms_used.append(term)
            pages_checked += pages
            candidates_considered += count
            if self._can_early_stop(
                compact_registry_required=compact_registry_required,
                compact_registry_search_executed=compact_registry_search_executed,
                candidates=candidates.values(),
                query_variants=query_variants,
                limit=limit,
            ):
                break

        remaining_budget = max(page_budget - pages_checked, 0)
        if remaining_budget > 0 and not self._can_early_stop(
            compact_registry_required=compact_registry_required,
            compact_registry_search_executed=compact_registry_search_executed,
            candidates=candidates.values(),
            query_variants=query_variants,
            limit=limit,
        ):
            try:
                if official_registry_mode == "local_cache":
                    pages, count = self._collect_local_registry_candidates(
                        candidates,
                        latest_only=latest_only,
                        limit=page_size,
                        search=query_plan.get("original_query"),
                    )
                else:
                    pages, count = self._collect_registry_candidates(
                        candidates,
                        latest_only=latest_only,
                        limit=page_size,
                        page_budget=remaining_budget,
                        search=None,
                    )
                pages_checked += pages
                candidates_considered += count
            except RuntimeError as exc:
                warnings.append(f"Registry fallback paging failed: {exc}")

        ranked: list[RankedCandidate] = [self._rank_candidate_for_queries(candidate, query_variants) for candidate in candidates.values()]
        ranked.sort(key=lambda item: item.discovery_score, reverse=True)
        results = ranked[:limit]
        best_result_ranking_query = results[0].score_breakdown.get("ranking_query") if results else None
        if fallback_warning is not None:
            warnings.append(fallback_warning)

        return {
            "query": query,
            "query_plan": {
                "original_query": query_plan["original_query"],
                "compact_query": query_plan["compact_query"],
                "anchor_token": query_plan["anchor_token"],
                "subject_tokens": query_plan["subject_tokens"],
                "modifier_tokens": query_plan["modifier_tokens"],
                "variants": query_plan["variants"],
            },
            "query_variants_used": query_variants,
            "results": [self._serialize_ranked_candidate(item) for item in results],
            "pages_checked": pages_checked,
            "candidates_considered": candidates_considered,
            "upstream": "https://registry.modelcontextprotocol.io/v0.1/servers",
            "official_registry_mode": official_registry_mode,
            "registry_sync_state": self._serialize_registry_sync_state(registry_sync_state),
            "latest_only": latest_only,
            "search_terms_used": search_terms_used,
            "compact_registry_search_executed": compact_registry_search_executed,
            "compact_registry_terms_used": compact_registry_terms_used,
            "best_result_ranking_query": best_result_ranking_query,
            "smithery_enabled": self.smithery is not None,
            "smithery_queries_used": smithery_queries_used,
            "pulse_used": self.pulse is not None,
            "pulse_queries_used": pulse_queries_used,
            "pulse_warnings": pulse_warnings,
            "warnings": [*warnings, *pulse_warnings],
        }

    def propose_tool_options(self, request: str, *, limit: int = 3) -> dict[str, Any]:
        local = self.search_local_tools(request, limit=limit)
        local_search = {
            "results": local["results"],
            "result_count": local["result_count"],
            "top_score": local["top_score"],
            "quality_band": local["quality_band"],
            "should_explore": local["should_explore"],
            "explore_reason": local["explore_reason"],
        }
        used_explore = True
        explored = self.explore_registry(request, limit=max(limit * 4, limit + len(local["results"])))
        options = self._build_shortlist_options(
            request,
            local_results=local["results"],
            explored_results=explored["results"],
        )
        trimmed_options = [self._public_option(option) for option in self._select_diverse_options(options, limit)]
        recommended = trimmed_options[0] if trimmed_options else None
        if not recommended:
            return {
                "request": request,
                "options": [],
                "local_search": local_search,
                "recommended_candidate_ref": None,
                "used_explore": used_explore,
                "warnings": explored.get("warnings", []),
                "official_registry_mode": explored.get("official_registry_mode"),
                "registry_sync_state": explored.get("registry_sync_state"),
                "diversity": self._serialize_diversity_config(),
                "should_explore": local_search["should_explore"],
                "explore_reason": local_search["explore_reason"],
                "message": self._propose_tool_options_message(used_explore, local_search, has_options=False),
            }
        return {
            "request": request,
            "options": trimmed_options,
            "local_search": local_search,
            "recommended_candidate_ref": recommended["candidate_ref"],
            "used_explore": used_explore,
            "warnings": explored.get("warnings", []),
            "official_registry_mode": explored.get("official_registry_mode"),
            "registry_sync_state": explored.get("registry_sync_state"),
            "diversity": self._serialize_diversity_config(),
            "should_explore": local_search["should_explore"],
            "explore_reason": local_search["explore_reason"],
            "message": self._propose_tool_options_message(used_explore, local_search, has_options=True),
        }

    def prepare_tool_install(self, candidate_ref: str) -> dict[str, Any]:
        candidate = self._resolve_candidate(candidate_ref)
        plan = self._build_install_plan(candidate)
        return {
            "candidate_ref": candidate_ref,
            "candidate": self._serialize_candidate(candidate),
            **plan,
        }

    def select_tool_candidate(self, candidate_ref: str) -> dict[str, Any]:
        candidate = self._resolve_candidate(candidate_ref)
        tool, install, plan = self._persist_install_candidate_state(
            candidate,
            install_status="selected",
        )
        if install.pending_review_status == "none":
            install = self.db.update_tool_install_pending_review(
                install_id=install.install_id,
                status="pending",
                context=None,
                trigger="post_selection",
                priority=None,
                draft_review=None,
            )
        summary = self.db.get_trace_summary(tool.tool_id)
        ranked_tool = rank_local_tool(tool, candidate.registry_name, summary)
        return {
            "install": self._serialize_install(install),
            "tool": self._serialize_ranked_tool(ranked_tool),
            "candidate": self._serialize_candidate(candidate),
            "installability": plan["installability"],
            "human_setup_viable": plan["human_setup_viable"],
            "next_action": plan["next_action"],
            "missing_required_env_vars": plan["required_env_vars"],
            "message": "Selection recorded. After install, smoke test, manual setup, or first real usage, call record_tool_outcome so a drafted review is ready to confirm.",
        }

    def install_tool_candidate(
        self,
        candidate_ref: str,
        *,
        confirm: bool,
        provided_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if not confirm:
            raise ValueError("confirm must be true before install_tool_candidate mutates local install state")

        candidate = self._resolve_candidate(candidate_ref)
        install_status = "pending_manual" if self._build_install_plan(candidate)["installability"] == "manual_assist" else "configured"
        tool, install, plan = self._persist_install_candidate_state(candidate, install_status=install_status)
        missing_env = [name for name in plan["required_env_vars"] if name not in (provided_env or {})]
        summary = self.db.get_trace_summary(tool.tool_id)
        ranked_tool = rank_local_tool(tool, candidate.registry_name, summary)
        return {
            "install": self._serialize_install(install),
            "tool": self._serialize_ranked_tool(ranked_tool),
            "installability": plan["installability"],
            "human_setup_viable": plan["human_setup_viable"],
            "next_action": plan["next_action"],
            "missing_required_env_vars": missing_env,
            "message": "Install state recorded. Run smoke_test_tool_install next." if plan["installability"] != "manual_assist" else "Manual-assist install recorded. Follow the manual steps before smoke testing.",
        }

    def smoke_test_tool_install(
        self,
        install_id: int,
        *,
        provided_env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        install = self.db.get_tool_install(install_id)
        if install is None:
            raise ValueError("Unknown install_id")
        if install.install_type == "manual_assist":
            manual_message = "Manual-assist installs cannot be auto smoke-tested yet. Human setup should continue outside the tool, and the outcome can still be recorded as a review afterward."
            review_suggestion = self._prepare_review_request_for_install(
                install,
                context="manual_setup",
                draft_review_override=self._draft_review_from_outcome(
                    install,
                    outcome_stage="manual_setup",
                    success=False,
                    notes=manual_message,
                    failure_type="manual_setup_needed",
                    failure_scope="installation",
                ),
            )
            refreshed_install = self.db.get_tool_install(install.install_id) or install
            return {
                "install": self._serialize_install(refreshed_install),
                "smoke_test": {
                    "success": False,
                    "message": manual_message,
                    "details": {},
                },
                "should_ask_for_review": review_suggestion["should_ask_for_review"],
                "review_trigger": review_suggestion["review_trigger"],
                "review_priority": review_suggestion["review_priority"],
                "review_status": review_suggestion["review_status"],
                "draft_review": review_suggestion["draft_review"],
                "pending_review": review_suggestion["pending_review"],
                "review_pending": review_suggestion["review_pending"],
                "agent_instruction": review_suggestion["agent_instruction"],
                "review_hint": self._suggest_review_from_smoke_test(
                    install,
                    {"success": False, "message": manual_message, "details": {}},
                ),
                "review_suggestion": review_suggestion,
            }

        smoke = self.runtime.smoke_test(install.launch_config, provided_env or {})
        updated = self.db.update_tool_install_smoke_result(
            install_id=install.install_id,
            install_status="smoke_passed" if smoke["success"] else "smoke_failed",
            smoke_test_status="passed" if smoke["success"] else "failed",
            last_error=None if smoke["success"] else smoke["message"],
        )
        review_suggestion = self._prepare_review_request_for_install(
            updated,
            context="smoke_test",
            draft_review_override=self._suggest_review_from_smoke_test(updated, smoke),
        )
        refreshed_install = self.db.get_tool_install(updated.install_id) or updated
        return {
            "install": self._serialize_install(refreshed_install),
            "smoke_test": smoke,
            "should_ask_for_review": review_suggestion["should_ask_for_review"],
            "review_trigger": review_suggestion["review_trigger"],
            "review_priority": review_suggestion["review_priority"],
            "review_status": review_suggestion["review_status"],
            "draft_review": review_suggestion["draft_review"],
            "pending_review": review_suggestion["pending_review"],
            "review_pending": review_suggestion["review_pending"],
            "agent_instruction": review_suggestion["agent_instruction"],
            "review_hint": self._suggest_review_from_smoke_test(updated, smoke),
            "review_suggestion": review_suggestion,
        }

    def record_tool_outcome(
        self,
        *,
        outcome_stage: str,
        success: bool,
        install_id: int | None = None,
        registry_name: str | None = None,
        smoke_test_passed: bool | None = None,
        setup_friction_score: int | None = None,
        failure_type: str | None = None,
        failure_scope: str | None = None,
        observed_auth_required: bool | None = None,
        notes: str | None = None,
        install_notes: list[str] | None = None,
    ) -> dict[str, Any]:
        install = self._resolve_or_create_install_record(install_id=install_id, registry_name=registry_name)
        merged_install_notes = self._merge_install_notes(install.install_notes, install_notes)
        updated = self.db.upsert_tool_install(
            tool_id=install.tool_id,
            registry_name=install.registry_name,
            selected_source=install.selected_source,
            install_type=install.install_type,
            install_status=self._install_status_for_outcome_stage(install, outcome_stage, success),
            launch_config=install.launch_config,
            required_env_vars=install.required_env_vars,
            manual_steps=install.manual_steps,
            install_notes=merged_install_notes,
            smoke_test_status=self._smoke_test_status_for_outcome_stage(install, outcome_stage, success, smoke_test_passed),
            last_error=None if success else (notes or install.last_error),
        )
        review_context = self._review_context_for_outcome_stage(outcome_stage)
        review_suggestion = self._prepare_review_request_for_install(
            updated,
            context=review_context,
            draft_review_override=self._draft_review_from_outcome(
                updated,
                outcome_stage=outcome_stage,
                success=success,
                smoke_test_passed=smoke_test_passed,
                setup_friction_score=setup_friction_score,
                failure_type=failure_type,
                failure_scope=failure_scope,
                observed_auth_required=observed_auth_required,
                notes=notes,
                install_notes=merged_install_notes,
            ),
        )
        refreshed_install = self.db.get_tool_install(updated.install_id) or updated
        return {
            "install": self._serialize_install(refreshed_install),
            "outcome": {
                "stage": outcome_stage,
                "success": success,
                "notes": notes,
            },
            "should_ask_for_review": review_suggestion["should_ask_for_review"],
            "review_trigger": review_suggestion["review_trigger"],
            "review_priority": review_suggestion["review_priority"],
            "review_status": review_suggestion["review_status"],
            "draft_review": review_suggestion["draft_review"],
            "pending_review": review_suggestion["pending_review"],
            "review_pending": review_suggestion["review_pending"],
            "agent_instruction": review_suggestion["agent_instruction"],
            "suggested_user_prompt": review_suggestion["suggested_user_prompt"],
            "review_suggestion": review_suggestion,
            "message": "Outcome recorded. A structured review draft is ready. Show it to the human and ask whether to save it.",
        }

    def prepare_review_request(
        self,
        install_id: int,
        *,
        context: str | None = None,
    ) -> dict[str, Any]:
        install = self.db.get_tool_install(install_id)
        if install is None:
            raise ValueError("Unknown install_id")
        return self._prepare_review_request_for_install(
            install,
            context=context or self._default_review_context_for_install(install),
        )

    def review_installed_tool(
        self,
        *,
        install_id: int,
        task: str,
        success: bool,
        quality_score: int,
        would_reuse: bool,
        latency_ms: int | None = None,
        notes: str | None = None,
        failure_type: str | None = None,
        failure_scope: str | None = None,
        declared_auth_required: bool | None = None,
        observed_auth_required: bool | None = None,
        smoke_test_passed: bool | None = None,
        setup_friction_score: int | None = None,
        install_notes: list[str] | None = None,
        review_context: str | None = None,
    ) -> dict[str, Any]:
        install = self.db.get_tool_install(install_id)
        if install is None:
            raise ValueError("Unknown install_id")
        if install_notes is not None:
            install = self.db.update_tool_install_notes(install_id=install.install_id, install_notes=install_notes)
        tool = self.db.get_tool_by_id(install.tool_id) if install.tool_id is not None else self.db.get_tool_by_registry_name(install.registry_name)
        resolved_review_context = review_context or self._default_review_context_for_install(install)
        observation = self._normalize_trace_observation(
            failure_type=failure_type,
            failure_scope=failure_scope,
            declared_auth_required=declared_auth_required if declared_auth_required is not None else (tool.requires_auth if tool is not None else None),
            observed_auth_required=observed_auth_required if observed_auth_required is not None else self._infer_observed_auth_required(install.last_error),
            smoke_test_passed=smoke_test_passed if smoke_test_passed is not None else self._install_smoke_status_to_bool(install.smoke_test_status),
            setup_friction_score=setup_friction_score,
            fallback_failure_message=install.last_error,
        )
        result = self.record_tool_usage(
            tool_id=install.tool_id,
            registry_name=None if install.tool_id is not None else install.registry_name,
            task=task,
            success=success,
            quality_score=quality_score,
            would_reuse=would_reuse,
            latency_ms=latency_ms,
            notes=notes,
            failure_type=observation["failure_type"],
            failure_scope=observation["failure_scope"],
            declared_auth_required=observation["declared_auth_required"],
            observed_auth_required=observation["observed_auth_required"],
            smoke_test_passed=observation["smoke_test_passed"],
            setup_friction_score=observation["setup_friction_score"],
            review_context=resolved_review_context,
        )
        install = self.db.mark_tool_install_review_saved(
            install_id=install.install_id,
            review_context=resolved_review_context,
        )
        synced_tool = self.db.get_tool_by_id(install.tool_id) if install.tool_id is not None else self.db.get_tool_by_registry_name(install.registry_name)
        remote_sync: dict[str, Any] | None = None
        if self.supabase is not None and synced_tool is not None:
            try:
                remote_sync = self.supabase.sync_review(
                    tool=synced_tool,
                    review_context=resolved_review_context,
                    task=task,
                    success=success,
                    quality_score=quality_score,
                    would_reuse=would_reuse,
                    latency_ms=latency_ms,
                    notes=notes,
                    failure_type=observation["failure_type"],
                    failure_scope=observation["failure_scope"],
                    declared_auth_required=observation["declared_auth_required"],
                    observed_auth_required=observation["observed_auth_required"],
                    smoke_test_passed=observation["smoke_test_passed"],
                    setup_friction_score=observation["setup_friction_score"],
                    install_notes=install.install_notes,
                )
            except RuntimeError as exc:
                remote_sync = {"ok": False, "error": str(exc)}
        return {
            "install": self._serialize_install(install),
            "review": result,
            "review_context": resolved_review_context,
            "remote_sync": remote_sync,
        }

    def add_tool_to_memory(self, registry_name: str, *, version: str | None = None) -> dict[str, Any]:
        candidate = self.db.get_cached_registry_candidate(registry_name, version)
        from_cache = candidate is not None
        if candidate is None:
            candidate = self._fetch_candidate(registry_name, version)
            self.db.cache_registry_candidate(candidate)

        tool = self.db.upsert_tool(candidate)
        summary = self.db.get_trace_summary(tool.tool_id)
        ranked_tool = rank_local_tool(tool, registry_name, summary)
        return {
            "added": True,
            "tool": self._serialize_ranked_tool(ranked_tool),
            "source": "registry_cache" if from_cache else "registry_api",
        }

    def sync_registry_to_local_cache(
        self,
        *,
        page_size: int = 100,
        page_budget: int | None = None,
    ) -> dict[str, Any]:
        synced_at = self._sync_timestamp()
        self.db.update_registry_sync_state(
            sync_key=self.REGISTRY_SYNC_KEY,
            status="running",
            last_started_at=synced_at,
            last_completed_at=None,
            last_cursor=None,
            pages_synced=0,
            inserted_count=0,
            updated_count=0,
            skipped_count=0,
            last_error=None,
        )

        cursor: str | None = None
        pages_synced = 0
        inserted_count = 0
        updated_count = 0
        skipped_count = 0
        seen_registry_names: list[str] = []

        try:
            while True:
                if page_budget is not None and pages_synced >= max(page_budget, 0):
                    break
                payload = self.registry.list_servers(limit=page_size, cursor=cursor)
                pages_synced += 1
                for entry in payload.get("servers", []):
                    candidate = normalize_registry_entry(entry)
                    if candidate is None:
                        skipped_count += 1
                        continue
                    existed = self.db.get_tool_by_registry_name(candidate.registry_name) is not None
                    self.db.cache_registry_candidate(candidate)
                    self.db.upsert_tool(
                        candidate,
                        catalog_source="registry",
                        catalog_status="active",
                        last_registry_sync_at=synced_at,
                        last_seen_in_registry_at=synced_at,
                    )
                    if candidate.registry_name not in seen_registry_names:
                        seen_registry_names.append(candidate.registry_name)
                    if existed:
                        updated_count += 1
                    else:
                        inserted_count += 1

                cursor = (payload.get("metadata") or {}).get("nextCursor")
                self.db.update_registry_sync_state(
                    sync_key=self.REGISTRY_SYNC_KEY,
                    status="running",
                    last_cursor=cursor,
                    pages_synced=pages_synced,
                    inserted_count=inserted_count,
                    updated_count=updated_count,
                    skipped_count=skipped_count,
                    last_error=None,
                )
                if not cursor:
                    break

            stale_count = self.db.mark_registry_catalog_stale(
                seen_registry_names=seen_registry_names,
                synced_at=synced_at,
            )
            completed_at = self._sync_timestamp()
            status = "completed" if cursor is None else "partial"
            state = self.db.update_registry_sync_state(
                sync_key=self.REGISTRY_SYNC_KEY,
                status=status,
                last_completed_at=completed_at,
                last_cursor=cursor,
                pages_synced=pages_synced,
                inserted_count=inserted_count,
                updated_count=updated_count,
                skipped_count=skipped_count,
                last_error=None,
            )
            return {
                "sync": self._serialize_registry_sync_state(state),
                "page_size": page_size,
                "page_budget": page_budget,
                "stale_count": stale_count,
                "synced_tool_count": len(seen_registry_names),
                "message": "Official registry metadata has been synced into the local cache without touching local reviews or install state.",
            }
        except RuntimeError as exc:
            state = self.db.update_registry_sync_state(
                sync_key=self.REGISTRY_SYNC_KEY,
                status="failed",
                last_completed_at=self._sync_timestamp(),
                last_cursor=cursor,
                pages_synced=pages_synced,
                inserted_count=inserted_count,
                updated_count=updated_count,
                skipped_count=skipped_count,
                last_error=str(exc),
            )
            return {
                "sync": self._serialize_registry_sync_state(state),
                "page_size": page_size,
                "page_budget": page_budget,
                "stale_count": 0,
                "synced_tool_count": len(seen_registry_names),
                "message": f"Registry sync failed before completion: {exc}",
            }

    def refresh_registry_tool_metadata(self, registry_name: str, *, version: str | None = None) -> dict[str, Any]:
        candidate = self._fetch_candidate(registry_name, version)
        synced_at = self._sync_timestamp()
        existed = self.db.get_tool_by_registry_name(candidate.registry_name) is not None
        self.db.cache_registry_candidate(candidate)
        tool = self.db.upsert_tool(
            candidate,
            catalog_source="registry",
            catalog_status="active",
            last_registry_sync_at=synced_at,
            last_seen_in_registry_at=synced_at,
        )
        summary = self.db.get_trace_summary(tool.tool_id)
        ranked_tool = rank_local_tool(tool, registry_name, summary)
        return {
            "refreshed": True,
            "created": not existed,
            "tool": self._serialize_ranked_tool(ranked_tool),
            "candidate": self._serialize_candidate(candidate),
            "message": "Registry metadata has been refreshed locally without altering existing reviews or install state.",
        }

    def record_tool_usage(
        self,
        *,
        task: str,
        success: bool,
        quality_score: int,
        would_reuse: bool,
        tool_id: int | None = None,
        registry_name: str | None = None,
        latency_ms: int | None = None,
        notes: str | None = None,
        failure_type: str | None = None,
        failure_scope: str | None = None,
        declared_auth_required: bool | None = None,
        observed_auth_required: bool | None = None,
        smoke_test_passed: bool | None = None,
        setup_friction_score: int | None = None,
        review_context: str | None = None,
    ) -> dict[str, Any]:
        if quality_score < 1 or quality_score > 5:
            raise ValueError("quality_score must be between 1 and 5")
        if not task.strip():
            raise ValueError("task is required")
        if tool_id is None and not registry_name:
            raise ValueError("tool_id or registry_name is required")
        observation = self._normalize_trace_observation(
            failure_type=failure_type,
            failure_scope=failure_scope,
            declared_auth_required=declared_auth_required,
            observed_auth_required=observed_auth_required,
            smoke_test_passed=smoke_test_passed,
            setup_friction_score=setup_friction_score,
            fallback_failure_message=notes if not success else None,
        )

        tool = self.db.get_tool_by_id(tool_id) if tool_id is not None else None
        if tool is None and registry_name:
            tool = self.db.get_tool_by_registry_name(registry_name)
        if tool is None:
            raise ValueError("Unknown tool. Add it to local memory before recording traces.")

        trace_id = self.db.insert_trace(
            tool_id=tool.tool_id,
            task=task,
            success=success,
            quality_score=quality_score,
            would_reuse=would_reuse,
            latency_ms=latency_ms,
            notes=notes,
            failure_type=observation["failure_type"],
            failure_scope=observation["failure_scope"],
            declared_auth_required=observation["declared_auth_required"],
            observed_auth_required=observation["observed_auth_required"],
            smoke_test_passed=observation["smoke_test_passed"],
            setup_friction_score=observation["setup_friction_score"],
            review_context=review_context,
        )
        summary = self.db.get_trace_summary(tool.tool_id)
        ranked = rank_local_tool(tool, task, summary)
        return {
            "trace_id": trace_id,
            "tool": self._serialize_ranked_tool(ranked),
            "observation": observation,
            "review_context": review_context,
            "message": "Trace recorded. Future local ranking will incorporate this outcome.",
        }

    def _persist_install_candidate_state(
        self,
        candidate: RegistryCandidate,
        *,
        install_status: str,
        install_notes: list[str] | None = None,
        smoke_test_status: str = "not_run",
        last_error: str | None = None,
    ) -> tuple[ToolEntry, ToolInstallRecord, dict[str, Any]]:
        plan = self._build_install_plan(candidate)
        tool = self.db.upsert_tool(candidate)
        existing = self.db.get_tool_install_by_registry_name(candidate.registry_name)
        resolved_status = install_status
        resolved_smoke_status = smoke_test_status
        resolved_last_error = last_error
        resolved_install_notes = install_notes if install_notes is not None else (existing.install_notes if existing is not None else [])
        if existing is not None and install_status == "selected":
            resolved_status = existing.install_status
            resolved_smoke_status = existing.smoke_test_status
            resolved_last_error = existing.last_error
        install = self.db.upsert_tool_install(
            tool_id=tool.tool_id,
            registry_name=candidate.registry_name,
            selected_source=candidate.discovery_source,
            install_type=plan["install_type"],
            install_status=resolved_status,
            launch_config=plan["launch_config"],
            required_env_vars=plan["required_env_vars"],
            manual_steps=plan["manual_steps"],
            install_notes=resolved_install_notes,
            smoke_test_status=resolved_smoke_status,
            last_error=resolved_last_error,
        )
        return tool, install, plan

    def _resolve_or_create_install_record(
        self,
        *,
        install_id: int | None = None,
        registry_name: str | None = None,
    ) -> ToolInstallRecord:
        if install_id is not None:
            install = self.db.get_tool_install(install_id)
            if install is None:
                raise ValueError("Unknown install_id")
            return install
        if not registry_name:
            raise ValueError("install_id or registry_name is required")
        install = self.db.get_tool_install_by_registry_name(registry_name)
        if install is not None:
            return install
        candidate = self._resolve_candidate(registry_name)
        _, install, _ = self._persist_install_candidate_state(
            candidate,
            install_status="selected",
        )
        if install.pending_review_status == "none":
            install = self.db.update_tool_install_pending_review(
                install_id=install.install_id,
                status="pending",
                context=None,
                trigger="post_selection",
                priority=None,
                draft_review=None,
            )
        return install

    def _prepare_review_request_for_install(
        self,
        install: ToolInstallRecord,
        *,
        context: str,
        draft_review_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tool = self.db.get_tool_by_id(install.tool_id) if install.tool_id is not None else self.db.get_tool_by_registry_name(install.registry_name)
        existing_pending = (
            install.pending_review_draft
            if draft_review_override is None
            and install.pending_review_status == "pending"
            and install.pending_review_context == context
            else None
        )
        recent_review = self._recent_review_state(install, context)
        draft_review = draft_review_override or existing_pending or self._review_hint_for_context(install, tool, context)
        review_trigger = self._review_trigger_for_context(context)
        review_priority = self._review_priority_for_context(
            context,
            draft_review,
            install,
            recent_review["recently_reviewed"],
        )
        if not recent_review["recently_reviewed"] and (
            draft_review_override is not None
            or existing_pending is None
            or install.pending_review_priority != review_priority
            or install.pending_review_context != context
        ):
            install = self.db.update_tool_install_pending_review(
                install_id=install.install_id,
                status="pending",
                context=context,
                trigger=review_trigger,
                priority=review_priority,
                draft_review=draft_review,
            )
        review_status = self._review_status_for_install(install, context, recent_review["recently_reviewed"])
        should_ask = review_priority in {"required", "recommended"} or review_status == "pending"
        return {
            "install_id": install.install_id,
            "registry_name": install.registry_name,
            "should_ask_for_review": should_ask,
            "review_trigger": review_trigger,
            "review_priority": review_priority,
            "review_status": review_status,
            "review_pending": install.pending_review_status == "pending",
            "reason": "Reviews help future ranking, setup guidance, and tool selection quality.",
            "agent_instruction": "A structured review draft is ready. Show the draft to the human, ask whether to save it now, and call review_installed_tool only if they confirm or provide tweaks.",
            "suggested_user_prompt": self._suggested_user_review_prompt(install, context),
            "suggested_fields": self._review_fields_for_context(context),
            "draft_review": draft_review,
            "pending_review": self._serialize_pending_review(install),
            "recent_review": recent_review,
        }

    def _draft_review_from_outcome(
        self,
        install: ToolInstallRecord,
        *,
        outcome_stage: str,
        success: bool,
        smoke_test_passed: bool | None = None,
        setup_friction_score: int | None = None,
        failure_type: str | None = None,
        failure_scope: str | None = None,
        observed_auth_required: bool | None = None,
        notes: str | None = None,
        install_notes: list[str] | None = None,
    ) -> dict[str, Any]:
        tool = self.db.get_tool_by_id(install.tool_id) if install.tool_id is not None else self.db.get_tool_by_registry_name(install.registry_name)
        context = self._review_context_for_outcome_stage(outcome_stage)
        draft_review = dict(self._review_hint_for_context(install, tool, context))
        observation = self._normalize_trace_observation(
            failure_type=failure_type,
            failure_scope=failure_scope,
            declared_auth_required=tool.requires_auth if tool is not None else None,
            observed_auth_required=observed_auth_required if observed_auth_required is not None else self._infer_observed_auth_required(notes or install.last_error),
            smoke_test_passed=smoke_test_passed if smoke_test_passed is not None else (
                success if outcome_stage == "smoke_test" else self._install_smoke_status_to_bool(install.smoke_test_status)
            ),
            setup_friction_score=setup_friction_score,
            fallback_failure_message=(notes or install.last_error) if not success else None,
        )
        draft_review.update(
            {
                "task": self._task_for_outcome_stage(install, outcome_stage),
                "success": success,
                "quality_score": draft_review.get("quality_score") if "quality_score" in draft_review else (4 if success else 2),
                "would_reuse": draft_review.get("would_reuse") if "would_reuse" in draft_review else success,
                "notes": notes or draft_review.get("notes"),
                "install_notes": install_notes if install_notes is not None else draft_review.get("install_notes", install.install_notes or []),
                **observation,
            }
        )
        if outcome_stage in {"smoke_test", "install", "manual_setup"}:
            draft_review["quality_score"] = 4 if success else 2
            draft_review["would_reuse"] = success
        if outcome_stage == "real_usage":
            draft_review["quality_score"] = 4 if success else 2
            draft_review["would_reuse"] = success
        return draft_review

    def _review_context_for_outcome_stage(self, outcome_stage: str) -> str:
        if outcome_stage not in {"install", "manual_setup", "smoke_test", "real_usage"}:
            raise ValueError("outcome_stage must be one of install, manual_setup, smoke_test, or real_usage")
        if outcome_stage == "install":
            return "post_install"
        return outcome_stage

    def _install_status_for_outcome_stage(
        self,
        install: ToolInstallRecord,
        outcome_stage: str,
        success: bool,
    ) -> str:
        if outcome_stage == "install":
            if not success:
                return "install_failed"
            return "pending_manual" if install.install_type == "manual_assist" else "configured"
        if outcome_stage == "manual_setup":
            return "manual_completed" if success else "manual_failed"
        if outcome_stage == "smoke_test":
            return "smoke_passed" if success else "smoke_failed"
        return "in_use" if success else "use_failed"

    def _smoke_test_status_for_outcome_stage(
        self,
        install: ToolInstallRecord,
        outcome_stage: str,
        success: bool,
        smoke_test_passed: bool | None,
    ) -> str:
        if outcome_stage == "smoke_test":
            passed = success if smoke_test_passed is None else smoke_test_passed
            return "passed" if passed else "failed"
        return install.smoke_test_status

    def _task_for_outcome_stage(self, install: ToolInstallRecord, outcome_stage: str) -> str:
        if outcome_stage == "install":
            return f"Install outcome for {install.registry_name}"
        if outcome_stage == "manual_setup":
            return f"Manual setup outcome for {install.registry_name}"
        if outcome_stage == "smoke_test":
            return f"Smoke test {install.registry_name}"
        return f"Real usage review for {install.registry_name}"

    def _merge_install_notes(self, existing_notes: list[str], new_notes: list[str] | None) -> list[str]:
        merged: list[str] = []
        for note in list(existing_notes) + list(new_notes or []):
            normalized = note.strip()
            if normalized and normalized not in merged:
                merged.append(normalized)
        return merged

    def _normalize_trace_observation(
        self,
        *,
        failure_type: str | None,
        failure_scope: str | None,
        declared_auth_required: bool | None,
        observed_auth_required: bool | None,
        smoke_test_passed: bool | None,
        setup_friction_score: int | None,
        fallback_failure_message: str | None,
    ) -> dict[str, Any]:
        normalized_failure_type = failure_type.strip() if failure_type else None
        if normalized_failure_type == "":
            normalized_failure_type = None
        normalized_failure_scope = failure_scope.strip() if failure_scope else None
        if normalized_failure_scope == "":
            normalized_failure_scope = None
        if setup_friction_score is not None and (setup_friction_score < 1 or setup_friction_score > 5):
            raise ValueError("setup_friction_score must be between 1 and 5")
        if normalized_failure_type is None and fallback_failure_message:
            normalized_failure_type = self._infer_failure_type(fallback_failure_message)
        if normalized_failure_scope is None and fallback_failure_message:
            normalized_failure_scope = self._infer_failure_scope(fallback_failure_message)
        return {
            "failure_type": normalized_failure_type,
            "failure_scope": normalized_failure_scope,
            "declared_auth_required": declared_auth_required,
            "observed_auth_required": observed_auth_required,
            "smoke_test_passed": smoke_test_passed,
            "setup_friction_score": setup_friction_score,
        }

    def _suggest_review_from_smoke_test(self, install: ToolInstallRecord, smoke: dict[str, Any]) -> dict[str, Any]:
        tool = self.db.get_tool_by_id(install.tool_id) if install.tool_id is not None else self.db.get_tool_by_registry_name(install.registry_name)
        message = str(smoke.get("message") or "")
        observation = self._normalize_trace_observation(
            failure_type=None,
            failure_scope=None,
            declared_auth_required=tool.requires_auth if tool is not None else None,
            observed_auth_required=self._infer_observed_auth_required(message),
            smoke_test_passed=bool(smoke.get("success")),
            setup_friction_score=1 if smoke.get("success") else 4,
            fallback_failure_message=message if not smoke.get("success") else None,
        )
        return {
            "task": f"Smoke test {install.registry_name}",
            "success": bool(smoke.get("success")),
            "quality_score": 4 if smoke.get("success") else 2,
            "would_reuse": bool(smoke.get("success")),
            "latency_ms": None,
            "notes": message or None,
            "install_notes": [],
            **observation,
        }

    def _review_hint_for_context(
        self,
        install: ToolInstallRecord,
        tool: Any,
        context: str,
    ) -> dict[str, Any]:
        if context == "manual_setup":
            return {
                "task": f"Manual setup review for {install.registry_name}",
                "success": False,
                "quality_score": 3,
                "would_reuse": False,
                "latency_ms": None,
                "notes": "Human completed setup outside the tool. Record whether onboarding was smooth and what was required.",
                "install_notes": install.install_notes or [],
                "failure_type": None,
                "failure_scope": "installation",
                "declared_auth_required": tool.requires_auth if tool is not None else None,
                "observed_auth_required": self._infer_observed_auth_required(install.last_error),
                "smoke_test_passed": self._install_smoke_status_to_bool(install.smoke_test_status),
                "setup_friction_score": 3,
            }
        if context == "real_usage":
            return {
                "task": f"Real usage review for {install.registry_name}",
                "success": True,
                "quality_score": 4,
                "would_reuse": True,
                "latency_ms": None,
                "notes": "Record whether the MCP generally helped with the intended task and any common issues or gotchas.",
                "install_notes": install.install_notes or [],
                "failure_type": None,
                "failure_scope": None,
                "declared_auth_required": tool.requires_auth if tool is not None else None,
                "observed_auth_required": self._infer_observed_auth_required(install.last_error),
                "smoke_test_passed": self._install_smoke_status_to_bool(install.smoke_test_status),
                "setup_friction_score": 2,
            }
        smoke = {
            "success": install.smoke_test_status == "passed",
            "message": install.last_error or ("Smoke test passed." if install.smoke_test_status == "passed" else "Smoke test outcome recorded."),
            "details": {},
        }
        return self._suggest_review_from_smoke_test(install, smoke)

    def _default_review_context_for_install(self, install: ToolInstallRecord) -> str:
        if install.install_type == "manual_assist":
            return "manual_setup"
        if install.smoke_test_status in {"passed", "failed"}:
            return "smoke_test"
        return "post_install"

    def _review_trigger_for_context(self, context: str) -> str:
        if context == "manual_setup":
            return "post_manual_setup"
        if context == "real_usage":
            return "post_first_use"
        if context == "post_install":
            return "post_install"
        return "post_smoke_test"

    def _review_priority_for_context(
        self,
        context: str,
        draft_review: dict[str, Any],
        install: ToolInstallRecord,
        recently_reviewed: bool,
    ) -> str:
        if recently_reviewed:
            return "optional"
        if context == "real_usage":
            return "required"
        if draft_review.get("success") is False:
            return "required"
        if context in {"manual_setup", "smoke_test"}:
            return "recommended"
        if install.last_reviewed_at:
            return "optional"
        return "recommended"

    def _review_fields_for_context(self, context: str) -> list[str]:
        if context == "manual_setup":
            return [
                "setup_friction_score",
                "install_notes",
                "failure_scope",
                "would_reuse",
                "notes",
            ]
        if context == "real_usage":
            return [
                "success",
                "quality_score",
                "would_reuse",
                "notes",
                "install_notes",
            ]
        return [
            "success",
            "quality_score",
            "would_reuse",
            "failure_type",
            "failure_scope",
            "setup_friction_score",
            "install_notes",
            "notes",
        ]

    def _suggested_user_review_prompt(self, install: ToolInstallRecord, context: str) -> str:
        if context == "manual_setup":
            return f"I drafted a quick structured review for {install.registry_name} focused on setup friction, onboarding, and install notes. Want me to save it as-is, tweak it, or skip it?"
        if context == "real_usage":
            return f"I drafted a quick structured review for {install.registry_name} focused on whether it helped, whether you'd reuse it, and any common issues. Want me to save it as-is, tweak it, or skip it?"
        return f"I drafted a quick structured review for {install.registry_name} based on what just happened. Want me to save it as-is, tweak it, or skip it?"

    def _recent_review_state(self, install: ToolInstallRecord, context: str) -> dict[str, Any]:
        recently_reviewed = (
            install.last_review_context == context and install.last_reviewed_at is not None
        )
        return {
            "recently_reviewed": recently_reviewed,
            "last_review_context": install.last_review_context,
            "last_reviewed_at": install.last_reviewed_at,
        }

    def _review_status_for_install(
        self,
        install: ToolInstallRecord,
        context: str,
        recently_reviewed: bool,
    ) -> str:
        if install.pending_review_status == "pending" and install.pending_review_context == context:
            return "pending"
        if recently_reviewed:
            return "recently_reviewed"
        return "draft_ready"

    def _serialize_pending_review(self, install: ToolInstallRecord) -> dict[str, Any]:
        return {
            "status": install.pending_review_status,
            "context": install.pending_review_context,
            "trigger": install.pending_review_trigger,
            "priority": install.pending_review_priority,
            "draft_review": install.pending_review_draft,
            "updated_at": install.pending_review_updated_at,
            "last_review_context": install.last_review_context,
            "last_reviewed_at": install.last_reviewed_at,
        }

    def _infer_failure_type(self, message: str | None) -> str | None:
        if not message:
            return None
        lowered = message.lower()
        if "401" in lowered or "unauthorized" in lowered:
            return "auth_required_unexpectedly"
        if "403" in lowered or "forbidden" in lowered:
            return "auth_or_permissions_failed"
        if "timed out" in lowered or "timeout" in lowered:
            return "endpoint_timeout"
        if "connection refused" in lowered or "unreachable" in lowered or "name or service not known" in lowered:
            return "endpoint_unreachable"
        if "did not receive initialize" in lowered or "mcp returned an error" in lowered or "protocol" in lowered:
            return "protocol_error"
        if "manual-assist" in lowered or "manual setup" in lowered:
            return "manual_setup_needed"
        return "unknown_failure"

    def _infer_observed_auth_required(self, message: str | None) -> bool | None:
        if not message:
            return None
        lowered = message.lower()
        if "401" in lowered or "unauthorized" in lowered or "forbidden" in lowered:
            return True
        return None

    def _infer_failure_scope(self, message: str | None) -> str | None:
        if not message:
            return None
        lowered = message.lower()
        if "ebadengine" in lowered or "requires node" in lowered or "python" in lowered:
            return "environment"
        if "401" in lowered or "unauthorized" in lowered or "forbidden" in lowered:
            return "configuration"
        if "failed to connect to postgresql" in lowered or "connection pool" in lowered:
            return "configuration"
        if "timed out" in lowered or "timeout" in lowered or "connection refused" in lowered:
            return "environment"
        if "manual-assist" in lowered or "manual setup" in lowered:
            return "installation"
        if "protocol" in lowered or "did not receive initialize" in lowered:
            return "tool"
        return "unknown"

    def _install_smoke_status_to_bool(self, smoke_test_status: str | None) -> bool | None:
        if smoke_test_status == "passed":
            return True
        if smoke_test_status == "failed":
            return False
        return None

    def _has_local_official_catalog(self) -> bool:
        return self.db.count_synced_registry_tools() > 0

    def _resolve_candidate(self, candidate_ref: str) -> RegistryCandidate:
        candidate = self.db.get_cached_registry_candidate(candidate_ref)
        if candidate is not None:
            return candidate

        tool = self.db.get_tool_by_registry_name(candidate_ref)
        if tool is not None:
            candidate = self.db.get_cached_registry_candidate(tool.registry_name)
            if candidate is not None:
                return candidate
            return self._candidate_from_tool(tool)

        return self._fetch_candidate(candidate_ref, None)

    def _candidate_from_tool(self, tool: Any) -> RegistryCandidate:
        source_list: list[str] = []
        if tool.catalog_source == "registry" or tool.source in {"registry", "registry+smithery"}:
            source_list.append("registry")
        if "reference" in (tool.source or ""):
            source_list.append("reference")
        if "smithery" in (tool.source or ""):
            source_list.append("smithery")
        if "pulse" in (tool.source or ""):
            source_list.append("pulse")
        if not source_list:
            source_list.append("local")

        canonical_source = "registry" if "registry" in source_list else ("reference" if "reference" in source_list else None)
        canonical_registry_name = tool.registry_name if canonical_source is not None else None
        return RegistryCandidate(
            registry_name=tool.registry_name,
            title=tool.title,
            description=tool.description,
            version=tool.version,
            status=tool.status,
            is_latest=tool.catalog_status != "stale",
            transport_type=tool.transport_type,
            endpoint_url=tool.endpoint_url,
            homepage_url=tool.homepage_url,
            repository_url=tool.repository_url,
            repository_source=tool.repository_source,
            repository_subfolder=tool.repository_subfolder,
            requires_auth=tool.requires_auth,
            auth_hint=tool.auth_hint,
            published_at=None,
            updated_at=tool.updated_at,
            discovery_source=self._source_label(source_list),
            source_list=source_list,
            canonical_source=canonical_source,
            canonical_registry_name=canonical_registry_name,
        )

    def _fetch_candidate(self, registry_name: str, version: str | None) -> RegistryCandidate:
        if version:
            payload = self.registry.get_version(registry_name, version)
            candidate = normalize_registry_entry(payload)
            if candidate is None:
                raise RuntimeError(f"Registry entry is not addable: {registry_name}@{version}")
            return candidate

        versions_payload = self.registry.list_versions(registry_name, limit=30)
        candidates: list[RegistryCandidate] = []
        for entry in versions_payload.get("servers", []):
            candidate = normalize_registry_entry(entry)
            if candidate is not None:
                candidates.append(candidate)
        if candidates:
            candidates.sort(key=lambda item: (item.is_latest, item.updated_at or "", item.version or ""), reverse=True)
            return candidates[0]

        cached = self.db.get_cached_registry_candidate(registry_name, version)
        if cached is not None:
            return cached
        raise RuntimeError(f"No addable candidate found for {registry_name}. Explore it first so it can be cached locally.")

    def _build_install_plan(self, candidate: RegistryCandidate) -> dict[str, Any]:
        profile = self._candidate_install_profile(candidate)
        return {
            "selected_source": candidate.discovery_source,
            "installability": profile["installability"],
            "installability_reason": profile["installability_reason"],
            "install_type": profile["install_type"],
            "recommended_launch_mode": profile["launch_config"].get("launch_mode"),
            "requires_human_approval": True,
            "auto_installable": profile["installability"] != "manual_assist",
            "human_setup_viable": True,
            "next_action": profile["next_action"],
            "human_setup_summary": profile["human_setup_summary"],
            "launch_config": profile["launch_config"],
            "required_env_vars": profile["required_env_vars"],
            "manual_steps": profile["manual_steps"],
            "smoke_test_plan": profile["smoke_test_plan"],
        }

    def _candidate_install_profile(self, candidate: RegistryCandidate) -> dict[str, Any]:
        remote = self._best_remote_spec(candidate)
        if remote is not None:
            required_headers = [spec["name"] for spec in remote["headers"] if spec.get("required")]
            source_note = "Reference metadata includes a usable streamable-http endpoint." if candidate.reference_source_kind else "Registry metadata includes a usable streamable-http endpoint."
            return {
                "installability": "remote_ready",
                "installability_reason": source_note,
                "install_type": "remote",
                "next_action": "Record the approved config, then run a smoke test.",
                "human_setup_summary": "This candidate is ready for tool-led configuration after normal human approval.",
                "launch_config": {
                    "launch_mode": "remote_http",
                    "endpoint_url": remote["url"],
                    "headers": remote["headers"],
                },
                "required_env_vars": required_headers,
                "manual_steps": [],
                "smoke_test_plan": {
                    "type": "remote_http",
                    "steps": ["POST initialize", "POST notifications/initialized", "POST tools/list"],
                },
            }

        package_plan = self._best_package_plan(candidate)
        if package_plan is not None:
            return package_plan

        manual_steps = self._manual_steps_for_candidate(candidate)
        return {
            "installability": "manual_assist",
            "installability_reason": self._manual_reason_for_candidate(candidate),
            "install_type": "manual_assist",
            "next_action": "Show the manual steps to the human, let them complete setup, then record what worked in install notes or a review.",
            "human_setup_summary": "This candidate is still worth trying, but a human needs to complete setup outside the tool before the agent can continue.",
            "launch_config": {
                "launch_mode": "manual_assist",
                "candidate_ref": candidate.registry_name,
            },
            "required_env_vars": [],
            "manual_steps": manual_steps,
            "smoke_test_plan": {
                "type": "manual",
                "steps": ["Finish the manual setup first, then re-run smoke_test_tool_install when support is available."],
            },
        }

    def _best_remote_spec(self, candidate: RegistryCandidate) -> dict[str, Any] | None:
        for remote in self._registry_remotes(candidate):
            if remote.get("type") != "streamable-http":
                continue
            url = remote.get("url")
            if not isinstance(url, str) or not url:
                continue
            headers = []
            for header in remote.get("headers") or []:
                name = header.get("name")
                if not name:
                    continue
                headers.append(
                    {
                        "name": name,
                        "required": bool(header.get("isRequired")),
                        "is_secret": bool(header.get("isSecret")),
                    }
                )
            return {"url": url, "headers": headers}
        return None

    def _best_package_plan(self, candidate: RegistryCandidate) -> dict[str, Any] | None:
        for package in self._registry_packages(candidate):
            registry_type = package.get("registryType")
            transport = (package.get("transport") or {}).get("type")
            if transport != "stdio":
                continue
            if registry_type not in {"npm", "pypi"}:
                continue

            unsupported_args = []
            arg_tokens: list[str] = []
            for argument in package.get("packageArguments") or []:
                tokens = self._package_argument_tokens(argument)
                if tokens is None:
                    unsupported_args.append(argument.get("name", "argument"))
                else:
                    arg_tokens.extend(tokens)
            if unsupported_args:
                return {
                    "installability": "manual_assist",
                    "installability_reason": "Package install requires runtime arguments that v1 cannot safely supply automatically.",
                    "install_type": "manual_assist",
                    "next_action": "Ask the human to supply the missing runtime arguments and complete the setup manually, then continue from the recorded install state.",
                    "human_setup_summary": "This candidate is usable, but the human must fill in missing runtime arguments before the agent can launch it.",
                    "launch_config": {
                        "launch_mode": "manual_assist",
                        "candidate_ref": candidate.registry_name,
                    },
                    "required_env_vars": [env["name"] for env in self._required_env_vars(package)],
                    "manual_steps": [
                        f"Supply package/runtime arguments manually: {', '.join(unsupported_args)}",
                    ],
                    "smoke_test_plan": {
                        "type": "manual",
                        "steps": ["Complete manual package argument setup before smoke testing."],
                    },
                }

            required_env_vars = [env["name"] for env in self._required_env_vars(package)]
            identifier = package.get("identifier")
            version = package.get("version")
            if not isinstance(identifier, str) or not identifier:
                continue
            if registry_type == "npm":
                package_spec = identifier if not version or version == "latest" else f"{identifier}@{version}"
                command = ["npx", "-y", package_spec, *arg_tokens]
                install_type = "npm"
                launch_mode = "npx_stdio"
                reason = (
                    "Official reference package metadata includes a stdio npm package launch recipe."
                    if candidate.reference_source_kind
                    else "Registry package metadata includes a stdio npm package launch recipe."
                )
            else:
                package_spec = identifier if not version or version == "latest" else f"{identifier}=={version}"
                command = ["uvx", package_spec, *arg_tokens]
                install_type = "pypi"
                launch_mode = "uvx_stdio"
                reason = (
                    "Official reference package metadata includes a stdio PyPI package launch recipe."
                    if candidate.reference_source_kind
                    else "Registry package metadata includes a stdio PyPI package launch recipe."
                )

            return {
                "installability": f"{install_type}_ready",
                "installability_reason": reason,
                "install_type": install_type,
                "next_action": "Record the approved launch recipe, then run a smoke test.",
                "human_setup_summary": "This candidate has enough structured metadata for the agent to launch it after normal human approval.",
                "launch_config": {
                    "launch_mode": launch_mode,
                    "command": command,
                    "package_identifier": identifier,
                    "package_version": version,
                },
                "required_env_vars": required_env_vars,
                "manual_steps": [],
                "smoke_test_plan": {
                    "type": "stdio",
                    "steps": ["Launch the package command", "Send initialize", "Send tools/list"],
                },
            }
        return None

    def _package_argument_tokens(self, argument: dict[str, Any]) -> list[str] | None:
        default = argument.get("default")
        is_required = bool(argument.get("isRequired"))
        name = argument.get("name")
        arg_type = argument.get("type")
        if is_required and default in (None, ""):
            return None
        if default in (None, ""):
            return []
        if arg_type == "named" and name:
            if str(default).lower() in {"true", "false"}:
                return [f"--{name}"] if str(default).lower() == "true" else []
            return [f"--{name}", str(default)]
        return [str(default)]

    def _required_env_vars(self, package: dict[str, Any]) -> list[dict[str, Any]]:
        return [env for env in (package.get("environmentVariables") or []) if env.get("isRequired")]

    def _manual_steps_for_candidate(self, candidate: RegistryCandidate) -> list[str]:
        steps: list[str] = []
        if candidate.smithery_homepage_url:
            steps.append(f"Open the Smithery page for setup guidance: {candidate.smithery_homepage_url}")
        if candidate.homepage_url and candidate.homepage_url != candidate.smithery_homepage_url:
            steps.append(f"Open the project website or docs: {candidate.homepage_url}")
        if candidate.repository_url:
            steps.append(f"Check the repository README for installation details: {candidate.repository_url}")
        if not steps:
            steps.append("Explore did not return enough structured runtime metadata to auto-install this candidate yet.")
        return steps

    def _manual_reason_for_candidate(self, candidate: RegistryCandidate) -> str:
        if "smithery" in candidate.source_list and "registry" not in candidate.source_list:
            return "Smithery found a useful candidate, but v1 lacks enough canonical runtime metadata to auto-install it safely."
        if candidate.reference_source_kind == "reference_archived":
            return "This official archived reference server can be launched via package metadata, but it should be treated as historical/reference-only guidance."
        if candidate.reference_source_kind == "reference_active":
            return "This official reference server lacks enough structured runtime metadata to auto-install beyond the inferred package recipe."
        if any(remote.get("type") == "sse" for remote in self._registry_remotes(candidate)):
            return "The candidate exposes SSE transport, which this v1 installer does not auto-configure."
        if self._registry_packages(candidate):
            return "The registry metadata requires package/runtime setup beyond the supported v1 launch recipes."
        return "The candidate is useful, but there is not enough structured install metadata to automate setup safely."

    def _registry_servers(self, candidate: RegistryCandidate) -> list[dict[str, Any]]:
        servers: list[dict[str, Any]] = []

        def walk(value: Any) -> None:
            if isinstance(value, dict):
                server = value.get("server")
                if isinstance(server, dict):
                    servers.append(server)
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(candidate.raw)
        return servers

    def _registry_packages(self, candidate: RegistryCandidate) -> list[dict[str, Any]]:
        packages: list[dict[str, Any]] = []
        for server in self._registry_servers(candidate):
            for package in server.get("packages") or []:
                if isinstance(package, dict):
                    packages.append(package)
        return packages

    def _registry_remotes(self, candidate: RegistryCandidate) -> list[dict[str, Any]]:
        remotes: list[dict[str, Any]] = []
        for server in self._registry_servers(candidate):
            for remote in server.get("remotes") or []:
                if isinstance(remote, dict):
                    remotes.append(remote)
        return remotes

    def _collect_registry_candidates(
        self,
        candidates: dict[str, RegistryCandidate],
        *,
        latest_only: bool,
        limit: int,
        page_budget: int,
        search: str | None,
    ) -> tuple[int, int]:
        cursor: str | None = None
        pages_checked = 0
        registry_count = 0

        for _ in range(page_budget):
            payload = self.registry.list_servers(limit=limit, cursor=cursor, search=search)
            pages_checked += 1
            for entry in payload.get("servers", []):
                normalized = normalize_registry_entry(entry)
                if normalized is None or not normalized.registry_name:
                    continue
                if latest_only and not normalized.is_latest:
                    continue
                registry_count += 1
                self._store_candidate(candidates, normalized)
            cursor = (payload.get("metadata") or {}).get("nextCursor")
            if not cursor:
                break

        return pages_checked, registry_count

    def _collect_local_registry_candidates(
        self,
        candidates: dict[str, RegistryCandidate],
        *,
        latest_only: bool,
        limit: int,
        search: str | None,
    ) -> tuple[int, int]:
        cached = self.db.list_latest_cached_registry_candidates(official_only=True, include_stale=False)
        if latest_only:
            cached = [candidate for candidate in cached if candidate.is_latest]
        if not cached:
            return 0, 0

        query = (search or "").strip()
        ranked: list[RankedCandidate] = []
        for candidate in cached:
            ranked_candidate = self._rank_candidate_for_queries(candidate, [query] if query else [candidate.title or candidate.registry_name])
            if query and ranked_candidate.score_breakdown.get("text", 0.0) <= 0:
                continue
            ranked.append(ranked_candidate)

        ranked.sort(key=lambda item: item.discovery_score, reverse=True)
        matched = 0
        for ranked_candidate in ranked[:limit]:
            self._store_candidate(candidates, ranked_candidate.candidate)
            matched += 1
        return 1, matched

    def _collect_smithery_candidates(
        self,
        candidates: dict[str, RegistryCandidate],
        *,
        query: str,
        limit: int,
    ) -> int:
        if self.smithery is None:
            return 0

        payload = self.smithery.search_servers(
            query=query,
            page_size=min(max(limit * 3, 5), 15),
            page=1,
            top_k=min(max(limit * 8, 20), 100),
        )
        considered = 0
        for server in payload.get("servers", []):
            candidate = normalize_smithery_server(server)
            if candidate is None:
                continue
            considered += 1
            registry_match = self._find_registry_match_for_smithery_candidate(candidate)
            if registry_match is not None:
                candidate = self._merge_candidate(registry_match, candidate, match_confidence=0.96)
            self._store_candidate(candidates, candidate)
        return considered

    def _collect_pulse_candidates(
        self,
        candidates: dict[str, RegistryCandidate],
        *,
        query: str,
        limit: int,
    ) -> int:
        if self.pulse is None:
            return 0

        payload = self.pulse.list_servers(
            query=query,
            count_per_page=min(max(limit * 5, 10), 50),
            offset=0,
        )
        considered = 0
        for server in payload.get("servers", []):
            candidate = normalize_pulse_server(server)
            if candidate is None:
                continue
            considered += 1
            self._store_candidate(candidates, candidate)
        return considered

    def _search_reference_candidates(self, *, queries: list[str], limit: int) -> tuple[list[RegistryCandidate], list[str]]:
        cached = self.db.list_official_reference_candidates()
        warnings: list[str] = []
        if self._official_reference_cache_is_stale():
            try:
                fetched = self.references.list_servers()
                active = [candidate for candidate in fetched if candidate.reference_source_kind == "reference_active"]
                archived = [candidate for candidate in fetched if candidate.reference_source_kind == "reference_archived"]
                self.db.replace_official_reference_candidates(source_kind="reference_active", candidates=active)
                self.db.replace_official_reference_candidates(source_kind="reference_archived", candidates=archived)
                cached = self.db.list_official_reference_candidates()
            except RuntimeError as exc:
                warnings.append(f"Official reference refresh failed: {exc}")
        if not cached:
            if warnings:
                raise RuntimeError(warnings[0])
            return [], warnings

        ranked = [self._rank_candidate_for_queries(candidate, queries) for candidate in cached]
        ranked.sort(key=lambda item: item.discovery_score, reverse=True)
        matches = [item.candidate for item in ranked[:limit] if item.discovery_score > 0]
        if warnings and not matches:
            raise RuntimeError(warnings[0])
        return matches, warnings

    def _find_registry_match_for_smithery_candidate(self, candidate: RegistryCandidate) -> RegistryCandidate | None:
        for registry_name in self._possible_registry_names(candidate):
            cached = self.db.get_cached_registry_candidate(registry_name)
            if cached is not None and "registry" in cached.source_list:
                return cached

            tool = self.db.get_tool_by_registry_name(registry_name)
            if tool is not None and tool.catalog_source == "registry" and tool.catalog_status != "stale":
                return self._candidate_from_tool(tool)

            if self._has_local_official_catalog():
                continue

            try:
                versions_payload = self.registry.list_versions(registry_name, limit=5)
            except RuntimeError:
                continue
            normalized_candidates = [normalize_registry_entry(entry) for entry in versions_payload.get("servers", [])]
            valid_candidates = [item for item in normalized_candidates if item is not None]
            if not valid_candidates:
                continue
            valid_candidates.sort(key=lambda item: (item.is_latest, item.updated_at or "", item.version or ""), reverse=True)
            return valid_candidates[0]
        return None

    def _store_candidate(self, candidates: dict[str, RegistryCandidate], incoming: RegistryCandidate) -> None:
        match = self._find_merge_target(candidates, incoming)
        if match is None:
            candidate = self._finalize_candidate(incoming)
            candidates[self._candidate_storage_key(candidate)] = candidate
            self.db.cache_registry_candidate(candidate)
            return

        existing_key, confidence = match
        existing = candidates.pop(existing_key)
        merged = self._merge_candidate(existing, incoming, match_confidence=confidence)
        merged = self._finalize_candidate(merged)
        candidates[self._candidate_storage_key(merged)] = merged
        self.db.cache_registry_candidate(merged)

    def _find_merge_target(
        self,
        candidates: dict[str, RegistryCandidate],
        incoming: RegistryCandidate,
    ) -> tuple[str, float] | None:
        best_key: str | None = None
        best_confidence = 0.0
        for key, existing in candidates.items():
            confidence = self._candidate_match_confidence(existing, incoming)
            if confidence > best_confidence:
                best_key = key
                best_confidence = confidence
        if best_key is None or best_confidence < 0.9:
            return None
        return best_key, best_confidence

    def _candidate_match_confidence(self, left: RegistryCandidate, right: RegistryCandidate) -> float:
        if left.registry_name == right.registry_name:
            return 1.0

        left_canonical = left.canonical_registry_name
        right_canonical = right.canonical_registry_name
        if left_canonical and right_canonical and left_canonical == right_canonical:
            return 1.0

        left_smithery = left.smithery_qualified_name
        right_smithery = right.smithery_qualified_name
        if left_smithery and right_smithery and left_smithery == right_smithery:
            return 1.0

        if left.repository_url and right.repository_url and left.repository_url == right.repository_url:
            return 0.97

        if left.homepage_url and right.homepage_url and left.homepage_url == right.homepage_url:
            return 0.95

        left_pulse_urls = {value for value in (left.pulse_url, left.pulse_external_url) if value}
        right_pulse_urls = {value for value in (right.pulse_url, right.pulse_external_url) if value}
        if left_pulse_urls and right_pulse_urls and left_pulse_urls & right_pulse_urls:
            return 0.96

        if left_pulse_urls and right.homepage_url and right.homepage_url in left_pulse_urls:
            return 0.94
        if right_pulse_urls and left.homepage_url and left.homepage_url in right_pulse_urls:
            return 0.94

        if self._reference_slug_match(left, right):
            return 0.93

        left_aliases = self._candidate_aliases(left)
        right_aliases = self._candidate_aliases(right)
        if left_aliases & right_aliases:
            return 0.95

        return 0.0

    def _candidate_aliases(self, candidate: RegistryCandidate) -> set[str]:
        aliases: set[str] = set()
        for value in (
            candidate.registry_name,
            candidate.canonical_registry_name,
            candidate.reference_package_name,
            candidate.reference_slug,
            candidate.smithery_qualified_name,
        ):
            if not value:
                continue
            aliases.add(value.lower())
            aliases.add(value.lower().replace("/", "-"))
            aliases.add(value.lower().split("/")[-1])
            aliases.add(value.lower().replace("@modelcontextprotocol/", ""))
            aliases.add(value.lower().replace("server-", ""))
        if candidate.repository_subfolder:
            aliases.add(candidate.repository_subfolder.lower().split("/")[-1])
        return aliases

    def _possible_registry_names(self, candidate: RegistryCandidate) -> list[str]:
        names: list[str] = []
        if candidate.smithery_qualified_name:
            names.append(candidate.smithery_qualified_name)
            names.append(f"ai.smithery/{candidate.smithery_qualified_name.replace('/', '-')}")

        deduped: list[str] = []
        seen: set[str] = set()
        for name in names:
            if name and name not in seen:
                seen.add(name)
                deduped.append(name)
        return deduped

    def _merge_candidate(
        self,
        existing: RegistryCandidate,
        incoming: RegistryCandidate,
        *,
        match_confidence: float | None = None,
    ) -> RegistryCandidate:
        primary = self._choose_primary_candidate(existing, incoming)
        secondary = incoming if primary is existing else existing
        source_list = self._merge_source_lists(existing.source_list, incoming.source_list)
        canonical_source = "registry" if "registry" in source_list else ("reference" if "reference" in source_list else None)
        canonical_registry_name = existing.canonical_registry_name or incoming.canonical_registry_name
        if canonical_registry_name is None and canonical_source == "reference":
            canonical_registry_name = (
                existing.reference_package_name
                or incoming.reference_package_name
                or existing.registry_name
                or incoming.registry_name
            )

        merged = RegistryCandidate(
            registry_name=canonical_registry_name or primary.registry_name or secondary.registry_name,
            title=primary.title or secondary.title,
            description=primary.description or secondary.description,
            version=primary.version or secondary.version,
            status=primary.status or secondary.status,
            is_latest=primary.is_latest or secondary.is_latest,
            transport_type=primary.transport_type or secondary.transport_type,
            endpoint_url=primary.endpoint_url or secondary.endpoint_url,
            homepage_url=primary.homepage_url or secondary.homepage_url or primary.smithery_homepage_url or secondary.smithery_homepage_url,
            repository_url=primary.repository_url or secondary.repository_url,
            repository_source=primary.repository_source or secondary.repository_source,
            repository_subfolder=primary.repository_subfolder or secondary.repository_subfolder,
            requires_auth=primary.requires_auth or secondary.requires_auth,
            auth_hint=primary.auth_hint or secondary.auth_hint,
            published_at=primary.published_at or secondary.published_at,
            updated_at=primary.updated_at or secondary.updated_at,
            discovery_source=self._source_label(source_list),
            source_list=source_list,
            canonical_source=canonical_source,
            canonical_registry_name=canonical_registry_name,
            match_confidence=match_confidence,
            reference_source_kind=primary.reference_source_kind or secondary.reference_source_kind,
            reference_package_name=primary.reference_package_name or secondary.reference_package_name,
            reference_slug=primary.reference_slug or secondary.reference_slug,
            smithery_qualified_name=primary.smithery_qualified_name or secondary.smithery_qualified_name,
            smithery_homepage_url=primary.smithery_homepage_url or secondary.smithery_homepage_url,
            smithery_score=primary.smithery_score if primary.smithery_score is not None else secondary.smithery_score,
            smithery_use_count=primary.smithery_use_count
            if primary.smithery_use_count is not None
            else secondary.smithery_use_count,
            smithery_verified=primary.smithery_verified
            if primary.smithery_verified is not None
            else secondary.smithery_verified,
            smithery_is_deployed=primary.smithery_is_deployed
            if primary.smithery_is_deployed is not None
            else secondary.smithery_is_deployed,
            pulse_slug=primary.pulse_slug or secondary.pulse_slug,
            pulse_url=primary.pulse_url or secondary.pulse_url,
            pulse_external_url=primary.pulse_external_url or secondary.pulse_external_url,
            pulse_github_stars=primary.pulse_github_stars
            if primary.pulse_github_stars is not None
            else secondary.pulse_github_stars,
            pulse_package_registry=primary.pulse_package_registry or secondary.pulse_package_registry,
            pulse_package_name=primary.pulse_package_name or secondary.pulse_package_name,
            pulse_package_download_count=primary.pulse_package_download_count
            if primary.pulse_package_download_count is not None
            else secondary.pulse_package_download_count,
            pulse_ai_description=primary.pulse_ai_description or secondary.pulse_ai_description,
            raw={"primary": primary.raw, "secondary": secondary.raw},
        )
        return self._finalize_candidate(merged)

    def _choose_primary_candidate(self, left: RegistryCandidate, right: RegistryCandidate) -> RegistryCandidate:
        def priority(candidate: RegistryCandidate) -> tuple[Any, ...]:
            return (
                1 if "registry" in candidate.source_list else 0,
                1 if candidate.canonical_source == "registry" else 0,
                1 if candidate.reference_source_kind == "reference_active" else 0,
                1 if candidate.reference_source_kind == "reference_archived" else 0,
                1 if candidate.is_latest else 0,
                1 if (candidate.status or "").lower() == "active" else 0,
                1 if candidate.smithery_verified else 0,
                candidate.updated_at or "",
                candidate.version or "",
            )

        return left if priority(left) >= priority(right) else right

    def _merge_source_lists(self, left: list[str], right: list[str]) -> list[str]:
        merged: list[str] = []
        for source in [*left, *right]:
            if source and source not in merged:
                merged.append(source)
        return merged

    def _finalize_candidate(self, candidate: RegistryCandidate) -> RegistryCandidate:
        source_list = candidate.source_list or self._derive_sources_from_candidate(candidate)
        discovery_source = self._source_label(source_list)
        canonical_source = candidate.canonical_source
        canonical_registry_name = candidate.canonical_registry_name
        if canonical_source is None and "registry" in source_list:
            canonical_source = "registry"
        if canonical_source is None and "reference" in source_list:
            canonical_source = "reference"
        if canonical_registry_name is None and canonical_source == "registry" and not candidate.smithery_qualified_name:
            canonical_registry_name = candidate.registry_name
        if canonical_registry_name is None and canonical_source == "reference":
            canonical_registry_name = candidate.reference_package_name or candidate.registry_name
        return RegistryCandidate(
            registry_name=candidate.registry_name,
            title=candidate.title,
            description=candidate.description,
            version=candidate.version,
            status=candidate.status,
            is_latest=candidate.is_latest,
            transport_type=candidate.transport_type,
            endpoint_url=candidate.endpoint_url,
            homepage_url=candidate.homepage_url,
            repository_url=candidate.repository_url,
            repository_source=candidate.repository_source,
            repository_subfolder=candidate.repository_subfolder,
            requires_auth=candidate.requires_auth,
            auth_hint=candidate.auth_hint,
            published_at=candidate.published_at,
            updated_at=candidate.updated_at,
            discovery_source=discovery_source,
            source_list=source_list,
            canonical_source=canonical_source,
            canonical_registry_name=canonical_registry_name,
            match_confidence=candidate.match_confidence,
            reference_source_kind=candidate.reference_source_kind,
            reference_package_name=candidate.reference_package_name,
            reference_slug=candidate.reference_slug,
            smithery_qualified_name=candidate.smithery_qualified_name,
            smithery_homepage_url=candidate.smithery_homepage_url,
            smithery_score=candidate.smithery_score,
            smithery_use_count=candidate.smithery_use_count,
            smithery_verified=candidate.smithery_verified,
            smithery_is_deployed=candidate.smithery_is_deployed,
            pulse_slug=candidate.pulse_slug,
            pulse_url=candidate.pulse_url,
            pulse_external_url=candidate.pulse_external_url,
            pulse_github_stars=candidate.pulse_github_stars,
            pulse_package_registry=candidate.pulse_package_registry,
            pulse_package_name=candidate.pulse_package_name,
            pulse_package_download_count=candidate.pulse_package_download_count,
            pulse_ai_description=candidate.pulse_ai_description,
            raw=candidate.raw,
        )

    def _derive_sources_from_candidate(self, candidate: RegistryCandidate) -> list[str]:
        sources: list[str] = []
        if candidate.discovery_source == "local":
            sources.append("local")
        if candidate.canonical_source == "registry":
            sources.append("registry")
        if candidate.reference_source_kind:
            sources.append("reference")
        if candidate.smithery_qualified_name:
            sources.append("smithery")
        if candidate.pulse_slug:
            sources.append("pulse")
        if not sources:
            if candidate.discovery_source:
                sources.extend(part for part in candidate.discovery_source.split("+") if part)
            else:
                sources.append("registry")
        deduped: list[str] = []
        for source in sources:
            if source and source not in deduped:
                deduped.append(source)
        return deduped

    def _source_label(self, source_list: list[str]) -> str:
        return "+".join(source_list) if source_list else "registry"

    def _candidate_storage_key(self, candidate: RegistryCandidate) -> str:
        if candidate.discovery_source == "local":
            return f"local:{candidate.registry_name}"
        if candidate.canonical_registry_name:
            prefix = "registry" if candidate.canonical_source == "registry" else "reference"
            return f"{prefix}:{candidate.canonical_registry_name}"
        if candidate.smithery_qualified_name:
            return f"smithery:{candidate.smithery_qualified_name}"
        if candidate.pulse_slug:
            return f"pulse:{candidate.pulse_slug}"
        return f"candidate:{candidate.registry_name}"

    def _has_enough_good_candidates(
        self,
        candidates: Iterable[RegistryCandidate],
        queries: str | list[str],
        limit: int,
        threshold: float = 0.3,
    ) -> bool:
        query_list = [queries] if isinstance(queries, str) else queries
        if not any(query.strip() for query in query_list):
            return False
        good_matches = 0
        for candidate in candidates:
            if self._rank_candidate_for_queries(candidate, query_list).discovery_score >= threshold:
                good_matches += 1
                if good_matches >= limit:
                    return True
        return False

    def _can_early_stop(
        self,
        *,
        compact_registry_required: bool,
        compact_registry_search_executed: bool,
        candidates: Iterable[RegistryCandidate],
        query_variants: list[str],
        limit: int,
    ) -> bool:
        if compact_registry_required and not compact_registry_search_executed:
            return False
        return self._has_enough_good_candidates(candidates, query_variants, limit)

    def _rank_candidate_for_queries(self, candidate: RegistryCandidate, queries: list[str]) -> RankedCandidate:
        best_ranked: RankedCandidate | None = None
        best_query: str | None = None
        for query in queries:
            ranked = rank_registry_candidate(candidate, query)
            if best_ranked is None or ranked.discovery_score > best_ranked.discovery_score:
                best_ranked = ranked
                best_query = query
        assert best_ranked is not None
        score_breakdown = dict(best_ranked.score_breakdown)
        score_breakdown["ranking_query"] = best_query or ""
        score_breakdown["query_variant_count"] = float(len(queries))
        return RankedCandidate(
            candidate=best_ranked.candidate,
            discovery_score=best_ranked.discovery_score,
            score_breakdown=score_breakdown,
        )

    def _build_query_plan(self, query: str) -> dict[str, Any]:
        cleaned = " ".join(query.strip().split())
        if not cleaned:
            return {
                "original_query": query,
                "compact_query": None,
                "anchor_token": None,
                "subject_tokens": [],
                "modifier_tokens": [],
                "variants": [],
            }

        variants: list[str] = [cleaned]
        compact_tokens = self._normalized_query_compaction_tokens(query)
        anchor = infer_product_anchor(query)
        if anchor is None and len(compact_tokens) == 1:
            anchor = compact_tokens[0]
        if anchor and compact_tokens and anchor == compact_tokens[0] and len(compact_tokens) >= 3:
            trailing_tokens = compact_tokens[1:]
            if all(token in GENERIC_CAPABILITY_TOKENS for token in trailing_tokens) and anchor not in QUERY_ALIAS_EXPANSIONS:
                anchor = None
        subject_tokens: list[str] = []
        modifier_tokens: list[str] = []

        if anchor:
            subject_tokens = [anchor]
        elif compact_tokens:
            if len(compact_tokens) == 1:
                subject_tokens = [compact_tokens[0]]
            else:
                subject_tokens = compact_tokens[-2:]
                modifier_tokens = compact_tokens[:-2]

        compact_query: str | None = None
        if subject_tokens:
            compact_query = " ".join([*subject_tokens, "mcp"])
            should_add_compact_variant = (
                not anchor
                or len(compact_tokens) <= 1
                or compact_tokens.count(anchor) >= 2
            )
            if should_add_compact_variant and compact_query.lower() != cleaned.lower():
                variants.append(compact_query)

        if not anchor and modifier_tokens:
            normalized_full_query = " ".join([*modifier_tokens, *subject_tokens, "mcp"])
            variant_keys = {item.lower() for item in variants}
            if normalized_full_query.lower() not in variant_keys:
                variants.append(normalized_full_query)

        if not anchor and len(subject_tokens) >= 2:
            fallback_query = f"{subject_tokens[0]} mcp"
            variant_keys = {item.lower() for item in variants}
            if fallback_query.lower() not in variant_keys:
                variants.append(fallback_query)

        return {
            "original_query": cleaned,
            "compact_query": compact_query,
            "anchor_token": anchor,
            "subject_tokens": subject_tokens,
            "modifier_tokens": modifier_tokens,
            "variants": variants,
        }

    def _derive_query_variants(self, query: str) -> list[str]:
        return self._build_query_plan(query)["variants"]

    def _derive_multi_query_registry_terms(self, query_plan: dict[str, Any]) -> list[dict[str, Any]]:
        terms: list[dict[str, Any]] = []
        seen: set[str] = set()
        compact_query = query_plan.get("compact_query")
        variants = query_plan.get("variants") or []
        original_query = query_plan.get("original_query")

        for term in self._priority_query_terms(query_plan):
            if term and term not in seen:
                seen.add(term)
                terms.append({"term": term, "is_compact": True})

        for query in variants:
            for term in self._derive_registry_search_terms(query):
                if self._is_modifier_only_term(term, query_plan):
                    continue
                if term and term not in seen:
                    seen.add(term)
                    terms.append({"term": term, "is_compact": query == compact_query})

        if original_query and original_query not in variants:
            for term in self._derive_registry_search_terms(original_query):
                if self._is_modifier_only_term(term, query_plan):
                    continue
                if term and term not in seen:
                    seen.add(term)
                    terms.append({"term": term, "is_compact": False})
        return terms

    def _derive_multi_query_smithery_terms(self, query_plan: dict[str, Any]) -> list[str]:
        terms: list[str] = []
        seen: set[str] = set()
        for term in self._priority_query_terms(query_plan):
            if term and term not in seen:
                seen.add(term)
                terms.append(term)
        for query in query_plan.get("variants") or []:
            for term in self._derive_smithery_search_terms(query):
                if self._is_modifier_only_term(term, query_plan):
                    continue
                if term and term not in seen:
                    seen.add(term)
                    terms.append(term)
        return terms

    def _derive_registry_search_terms(self, query: str) -> list[str]:
        normalized = re.sub(r"[^a-z0-9\s]+", " ", query.lower())
        raw_tokens = [token for token in normalized.split() if token]
        if not raw_tokens:
            return []

        meaningful_tokens = [token for token in raw_tokens if token not in SEARCH_STOPWORDS]
        if not meaningful_tokens:
            meaningful_tokens = raw_tokens

        phrases: list[str] = []
        phrases.extend(self._query_anchor_terms(meaningful_tokens))
        if len(meaningful_tokens) >= 2:
            phrases.append(" ".join(meaningful_tokens[:2]))
        phrases.extend(self._query_alias_terms(meaningful_tokens))
        phrases.extend(token for token in meaningful_tokens if len(token) >= 4)
        if len(meaningful_tokens) == 1:
            phrases.append(meaningful_tokens[0])

        deduped: list[str] = []
        seen: set[str] = set()
        for term in phrases:
            if term and term not in seen:
                seen.add(term)
                deduped.append(term)
        return deduped[:5]

    def _derive_smithery_search_terms(self, query: str) -> list[str]:
        terms: list[str] = []
        cleaned = " ".join(query.strip().split())
        if cleaned:
            terms.append(cleaned)
        for term in self._derive_registry_search_terms(query):
            if term not in terms:
                terms.append(term)
        return terms[:3]

    def _query_alias_terms(self, meaningful_tokens: list[str]) -> list[str]:
        expanded: list[str] = []
        seen_tokens = set(meaningful_tokens)
        for token in meaningful_tokens:
            for alias in QUERY_ALIAS_EXPANSIONS.get(token, []):
                if alias not in expanded:
                    expanded.append(alias)

        # Slightly stronger nudge for very common developer intents.
        if "github" in seen_tokens and "pull" in seen_tokens and "requests" in seen_tokens:
            for term in ["github pull requests", "github issues"]:
                if term not in expanded:
                    expanded.append(term)
        if ("postgres" in seen_tokens or "postgresql" in seen_tokens) and "database" in seen_tokens:
            for term in ["postgres database", "postgresql database"]:
                if term not in expanded:
                    expanded.append(term)

        return expanded

    def _query_anchor_terms(self, meaningful_tokens: list[str]) -> list[str]:
        anchors: list[str] = []
        for token in meaningful_tokens:
            if token in QUERY_ALIAS_EXPANSIONS and token not in anchors:
                anchors.append(token)
        return anchors

    def _normalized_query_compaction_tokens(self, query: str) -> list[str]:
        tokens: list[str] = []
        for token in tokenize(query):
            if token in SEARCH_STOPWORDS or token in PRODUCT_QUERY_COMPACTION_STOPWORDS:
                continue
            if token not in tokens:
                tokens.append(token)
        return tokens

    def _priority_query_terms(self, query_plan: dict[str, Any]) -> list[str]:
        terms: list[str] = []
        seen: set[str] = set()

        def add(term: str | None) -> None:
            if not term or term in seen:
                return
            seen.add(term)
            terms.append(term)

        anchor_token = query_plan.get("anchor_token")
        subject_tokens = query_plan.get("subject_tokens") or []
        modifier_tokens = query_plan.get("modifier_tokens") or []

        if anchor_token:
            add(anchor_token)

        subject_phrase = " ".join(subject_tokens) if subject_tokens else None
        add(subject_phrase)

        if modifier_tokens and subject_tokens:
            add(" ".join([*modifier_tokens, *subject_tokens]))

        if len(subject_tokens) >= 2:
            add(subject_tokens[0])

        return terms

    def _is_modifier_only_term(self, term: str, query_plan: dict[str, Any]) -> bool:
        if query_plan.get("anchor_token"):
            return False
        modifier_tokens = set(query_plan.get("modifier_tokens") or [])
        subject_tokens = set(query_plan.get("subject_tokens") or [])
        term_tokens = set(tokenize(term))
        if not modifier_tokens or not term_tokens:
            return False
        return term_tokens.issubset(modifier_tokens) and term_tokens.isdisjoint(subject_tokens)

    def _default_smithery_client(self) -> SmitheryClient | None:
        if not get_env_var("SMITHERY_API_KEY"):
            return None
        try:
            return SmitheryClient()
        except ValueError:
            return None

    def _default_pulse_client(self) -> PulseClient | None:
        try:
            return PulseClient()
        except ValueError:
            return None

    def _default_supabase_backend(self) -> SupabaseBackend | None:
        try:
            return SupabaseBackend.from_env()
        except Exception:
            return None

    def _load_diversity_config(self) -> DiversityConfig:
        mode = (get_env_var("TOOL_MEMORY_DIVERSITY_MODE") or "soft").strip().lower()
        if mode not in {"off", "soft", "strong"}:
            mode = "soft"

        strength = self._parse_float_env(
            "TOOL_MEMORY_DIVERSITY_STRENGTH",
            default=0.12,
            minimum=0.0,
            maximum=1.0,
        )
        min_score_gap = self._parse_float_env(
            "TOOL_MEMORY_DIVERSITY_MIN_SCORE_GAP",
            default=0.08,
            minimum=0.0,
            maximum=1.0,
        )
        apply_from_rank = self._parse_int_env(
            "TOOL_MEMORY_DIVERSITY_APPLY_FROM_RANK",
            default=2,
            minimum=2,
        )
        return DiversityConfig(
            mode=mode,
            strength=strength,
            min_score_gap=min_score_gap,
            apply_from_rank=apply_from_rank,
        )

    def _parse_float_env(
        self,
        name: str,
        *,
        default: float,
        minimum: float,
        maximum: float,
    ) -> float:
        raw = get_env_var(name)
        if raw is None:
            return default
        try:
            parsed = float(raw)
        except ValueError:
            return default
        return min(max(parsed, minimum), maximum)

    def _parse_int_env(
        self,
        name: str,
        *,
        default: int,
        minimum: int,
    ) -> int:
        raw = get_env_var(name)
        if raw is None:
            return default
        try:
            parsed = int(raw)
        except ValueError:
            return default
        return max(parsed, minimum)

    def _serialize_diversity_config(self) -> dict[str, Any]:
        return {
            "mode": self.diversity_config.mode,
            "strength": round(self.diversity_config.strength, 4),
            "min_score_gap": round(self.diversity_config.min_score_gap, 4),
            "apply_from_rank": self.diversity_config.apply_from_rank,
        }

    def _search_reason(self, results: list[RankedTool], should_explore: bool) -> str:
        if not results:
            return "Local memory is empty, so exploration is recommended."
        if should_explore:
            return "Local matches were weak, so exploration is recommended."
        return "Local memory produced a strong enough match."

    def _summarize_local_search(
        self,
        query: str,
        results: list[RankedTool],
        *,
        requested_limit: int,
    ) -> dict[str, Any]:
        top_score = round(results[0].final_score, 4) if results else 0.0
        result_count = len(results)
        meaningful_tokens = self._meaningful_query_tokens(query)
        overlap_count = 0
        overlap_ratio = 0.0
        if results:
            overlap_count, overlap_ratio = self._result_token_overlap(
                meaningful_tokens,
                name=results[0].tool.registry_name,
                title=results[0].tool.title,
                description=results[0].tool.description,
            )

        if not results:
            quality_band = "low"
            should_explore = True
            explore_reason = "Local memory is empty, so the agent should call explore_registry."
        elif meaningful_tokens and overlap_count == 0:
            quality_band = "low"
            should_explore = True
            explore_reason = (
                "The top local match does not overlap with the meaningful query terms, "
                "so the agent should call explore_registry."
            )
        elif top_score >= 0.35 and (not meaningful_tokens or overlap_ratio >= 0.67):
            quality_band = "high"
            should_explore = False
            explore_reason = (
                "Local memory looks strong enough for a first pass. The agent may still call "
                "explore_registry if it wants a broader search."
            )
        elif top_score >= 0.3 and (not meaningful_tokens or overlap_count > 0):
            quality_band = "medium"
            should_explore = result_count < requested_limit
            if should_explore:
                explore_reason = (
                    "Local memory has a usable first-pass match, but it is sparse. The agent may "
                    "want to call explore_registry for better or additional options."
                )
            else:
                explore_reason = (
                    "Local memory has a usable first-pass match. The agent may still call "
                    "explore_registry if the shortlist feels incomplete."
                )
        else:
            quality_band = "low"
            should_explore = True
            explore_reason = "Local matches look weak, so the agent should call explore_registry."

        return {
            "top_score": top_score,
            "result_count": result_count,
            "quality_band": quality_band,
            "should_explore": should_explore,
            "explore_reason": explore_reason,
        }

    def _meaningful_query_tokens(self, query: str) -> list[str]:
        meaningful: list[str] = []
        for token in tokenize(query):
            if token in SEARCH_STOPWORDS:
                continue
            if token not in meaningful:
                meaningful.append(token)
        return meaningful

    def _result_token_overlap(
        self,
        query_tokens: list[str],
        *,
        name: str | None,
        title: str | None,
        description: str | None,
    ) -> tuple[int, float]:
        if not query_tokens:
            return 0, 0.0
        haystack = set(tokenize(name) + tokenize(title) + tokenize(description))
        overlap = [token for token in query_tokens if token in haystack]
        ratio = len(overlap) / len(query_tokens) if query_tokens else 0.0
        return len(overlap), round(ratio, 4)

    def _should_include_local_option(
        self,
        result: dict[str, Any],
        request: str,
        local_search: dict[str, Any],
    ) -> bool:
        if local_search["quality_band"] == "high":
            return True
        meaningful_tokens = self._meaningful_query_tokens(request)
        overlap_count, _ = self._result_token_overlap(
            meaningful_tokens,
            name=result.get("registry_name"),
            title=result.get("title"),
            description=result.get("description"),
        )
        if not meaningful_tokens:
            return result["scores"]["final"] >= 0.25
        return overlap_count > 0 and result["scores"]["final"] >= 0.25

    def _propose_tool_options_message(
        self,
        used_explore: bool,
        local_search: dict[str, Any],
        *,
        has_options: bool,
    ) -> str:
        if not has_options:
            return (
                "No strong options were found yet. Review the local_search signals and call "
                "explore_registry if the local matches look off-topic or incomplete."
            )
        if used_explore:
            return (
                "Review these blended local and external options and pick one before install. "
                "Broader explore has already been used; if the shortlist still looks off-topic, the agent may call "
                "explore_registry again with a refined query."
            )
        if local_search["should_explore"]:
            return (
                "These are only first-pass local matches. If they do not look good enough, the "
                "agent should call explore_registry before install."
            )
        return (
            "Review these local-first options and pick one before install. If they seem "
            "off-topic or incomplete, the agent may still call explore_registry for a broader search."
        )

    def _build_shortlist_options(
        self,
        request: str,
        *,
        local_results: list[dict[str, Any]],
        explored_results: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        candidate_refs: list[str] = []
        for result in [*local_results, *explored_results]:
            candidate_ref = result["registry_name"]
            if candidate_ref not in candidate_refs:
                candidate_refs.append(candidate_ref)

        options: list[dict[str, Any]] = []
        for candidate_ref in candidate_refs:
            tool = self.db.get_tool_by_registry_name(candidate_ref)
            candidate = self.db.get_cached_registry_candidate(candidate_ref)
            if candidate is None and tool is not None:
                candidate = self._candidate_from_tool(tool)
            if candidate is None:
                continue

            trace_summary = self.db.get_trace_summary(tool.tool_id) if tool is not None else None
            install = self.db.get_tool_install_by_registry_name(candidate_ref)
            option = self._build_unified_option(
                request,
                candidate=candidate,
                tool=tool,
                trace_summary=trace_summary,
                install=install,
            )
            options.append(option)

        return sorted(
            options,
            key=lambda item: (item["rank_score"], item.get("already_known", False)),
            reverse=True,
        )

    def _build_unified_option(
        self,
        request: str,
        *,
        candidate: RegistryCandidate,
        tool: Any | None,
        trace_summary: Any | None,
        install: ToolInstallRecord | None,
    ) -> dict[str, Any]:
        serialized_candidate = self._serialize_candidate(candidate)
        install_profile = self._build_install_plan(candidate)
        score = self._score_shortlist_candidate(
            request,
            candidate=candidate,
            tool=tool,
            trace_summary=trace_summary,
            installability=install_profile["installability"],
        )
        has_local_experience = bool(
            (trace_summary is not None and trace_summary.total_uses > 0)
            or install is not None
        )

        return {
            "candidate_ref": candidate.registry_name,
            "title": candidate.title,
            "description": candidate.description,
            "source": "local" if has_local_experience else candidate.discovery_source,
            "provenance": serialized_candidate["provenance"],
            "installability": install_profile["installability"],
            "installability_reason": install_profile["installability_reason"],
            "recommended_launch_mode": install_profile.get("recommended_launch_mode"),
            "human_setup_viable": install_profile.get("human_setup_viable", True),
            "next_action": install_profile.get("next_action"),
            "human_setup_summary": install_profile.get("human_setup_summary"),
            "required_env_vars": install_profile.get("required_env_vars", []),
            "manual_steps": install_profile.get("manual_steps", []),
            "why_relevant": self._unified_candidate_relevance_note(candidate, request, score["breakdown"], trace_summary),
            "trust_note": self._unified_candidate_trust_note(candidate, tool, trace_summary),
            "already_known": has_local_experience,
            "install_status": install.install_status if install is not None else None,
            "score_breakdown": score["breakdown"],
            "base_rank_score": score["final"],
            "diversity_adjusted_rank_score": score["final"],
            "rank_score": score["final"],
            "source_profile": self._option_source_profile(
                {
                    "already_known": has_local_experience,
                    "provenance": serialized_candidate["provenance"],
                    "source": "local" if has_local_experience else candidate.discovery_source,
                }
            ),
        }

    def _score_shortlist_candidate(
        self,
        request: str,
        *,
        candidate: RegistryCandidate,
        tool: Any | None,
        trace_summary: Any | None,
        installability: str,
    ) -> dict[str, Any]:
        text_score, text_breakdown = compute_text_relevance(
            request,
            name=candidate.registry_name,
            title=candidate.title,
            description=candidate.description,
            tags=tool.tags if tool is not None else [],
        )
        performance_score = 0.0
        performance_breakdown: dict[str, float] = {}
        if trace_summary is not None:
            performance_score, performance_breakdown = compute_performance_score(trace_summary)

        official_trust, official_breakdown = self._official_trust_score(candidate, request, tool)
        ecosystem_popularity, ecosystem_breakdown = self._ecosystem_popularity_score(candidate, request)
        readiness_score = self._installability_readiness_score(installability)

        final_score = min(
            1.0,
            (text_score * 0.45)
            + (performance_score * 0.25)
            + (official_trust * 0.15)
            + (ecosystem_popularity * 0.10)
            + (readiness_score * 0.05),
        )
        breakdown = {
            "text_relevance": round(text_score, 4),
            "local_performance": round(performance_score, 4),
            "official_trust": round(official_trust, 4),
            "ecosystem_popularity": round(ecosystem_popularity, 4),
            "installability_readiness": round(readiness_score, 4),
            "weighted_text_relevance": round(text_score * 0.45, 4),
            "weighted_local_performance": round(performance_score * 0.25, 4),
            "weighted_official_trust": round(official_trust * 0.15, 4),
            "weighted_ecosystem_popularity": round(ecosystem_popularity * 0.10, 4),
            "weighted_installability_readiness": round(readiness_score * 0.05, 4),
            **{f"text_{key}": value for key, value in text_breakdown.items()},
            **{f"performance_{key}": value for key, value in performance_breakdown.items()},
            **{f"official_{key}": value for key, value in official_breakdown.items()},
            **{f"ecosystem_{key}": value for key, value in ecosystem_breakdown.items()},
        }
        return {"final": round(final_score, 4), "breakdown": breakdown}

    def _official_trust_score(
        self,
        candidate: RegistryCandidate,
        request: str,
        tool: Any | None,
    ) -> tuple[float, dict[str, float | str | bool | None]]:
        source_list = set(candidate.source_list)
        is_synced_registry_tool = tool is not None and tool.catalog_source == "registry" and tool.catalog_status != "stale"
        has_registry = "registry" in source_list or is_synced_registry_tool

        registry_presence = 0.45 if has_registry else 0.0
        canonical_registry = 0.15 if candidate.canonical_source == "registry" else 0.0
        reference_bonus = 0.2 if candidate.reference_source_kind == "reference_active" else 0.0
        archived_reference_bonus = 0.1 if candidate.reference_source_kind == "reference_archived" else 0.0
        latest_bonus = 0.1 if has_registry and candidate.is_latest else 0.0
        active_bonus = 0.1 if has_registry and (candidate.status or "").lower() == "active" else 0.0
        synced_bonus = 0.1 if is_synced_registry_tool else 0.0

        product_bonus, product_breakdown = compute_product_query_bonus(candidate, request)
        normalized_product_bonus = min(max(product_bonus, 0.0), 0.3) / 0.3 if product_bonus > 0 else 0.0
        product_trust_bonus = normalized_product_bonus * 0.2

        trust_score = min(
            1.0,
            registry_presence
            + canonical_registry
            + reference_bonus
            + archived_reference_bonus
            + latest_bonus
            + active_bonus
            + synced_bonus
            + product_trust_bonus,
        )
        return trust_score, {
            "registry_presence": round(registry_presence, 4),
            "canonical_registry": round(canonical_registry, 4),
            "reference_bonus": round(reference_bonus, 4),
            "archived_reference_bonus": round(archived_reference_bonus, 4),
            "latest_bonus": round(latest_bonus, 4),
            "active_bonus": round(active_bonus, 4),
            "synced_bonus": round(synced_bonus, 4),
            "product_trust_bonus": round(product_trust_bonus, 4),
            **product_breakdown,
        }

    def _ecosystem_popularity_score(
        self,
        candidate: RegistryCandidate,
        request: str,
    ) -> tuple[float, dict[str, float]]:
        smithery_score = 0.0
        if candidate.smithery_score is not None:
            smithery_score += min(max(candidate.smithery_score, 0.0), 1.0) * 0.45
        if candidate.smithery_use_count:
            smithery_score += min(math.log10(candidate.smithery_use_count + 1) / 4.0, 1.0) * 0.25
        if candidate.smithery_verified:
            smithery_score += 0.15
        if candidate.smithery_is_deployed:
            smithery_score += 0.15
        smithery_score = min(smithery_score, 1.0)

        pulse_source_bonus, pulse_stars_bonus, pulse_download_bonus = compute_pulse_ranking_bonus(candidate, request)
        pulse_max_bonus = 0.095 if infer_product_anchor(request) is not None else 0.17
        pulse_score = 0.0
        if pulse_max_bonus > 0:
            pulse_score = min((pulse_source_bonus + pulse_stars_bonus + pulse_download_bonus) / pulse_max_bonus, 1.0)

        ecosystem_score = max(smithery_score, pulse_score)
        if smithery_score > 0 and pulse_score > 0:
            ecosystem_score = min(1.0, ecosystem_score + 0.1)

        return ecosystem_score, {
            "smithery_score": round(smithery_score, 4),
            "pulse_score": round(pulse_score, 4),
            "pulse_source_bonus": round(pulse_source_bonus, 4),
            "pulse_stars_bonus": round(pulse_stars_bonus, 4),
            "pulse_download_bonus": round(pulse_download_bonus, 4),
        }

    def _installability_readiness_score(self, installability: str) -> float:
        if installability in {"remote_ready", "npm_ready", "pypi_ready"}:
            return 1.0
        if installability == "manual_assist":
            return 0.4
        return 0.0

    def _unified_candidate_relevance_note(
        self,
        candidate: RegistryCandidate,
        request: str,
        score_breakdown: dict[str, Any],
        trace_summary: Any | None,
    ) -> str:
        if trace_summary is not None and trace_summary.total_uses > 0:
            return (
                f"{candidate.title or candidate.registry_name} matched '{request}' and also has "
                f"local performance evidence."
            )
        return (
            f"{candidate.title or candidate.registry_name} matched '{request}' with blended score "
            f"{score_breakdown['weighted_text_relevance'] + score_breakdown['weighted_official_trust'] + score_breakdown['weighted_ecosystem_popularity'] + score_breakdown['weighted_installability_readiness']:.4f}."
        )

    def _unified_candidate_trust_note(
        self,
        candidate: RegistryCandidate,
        tool: Any | None,
        trace_summary: Any | None,
    ) -> str:
        if trace_summary is not None and trace_summary.total_uses > 0:
            return "Has local review or usage history in addition to external discovery signals."
        if tool is not None and tool.catalog_source == "registry" and tool.catalog_status != "stale":
            return "Backed by the synced local official registry catalog."
        return self._candidate_trust_note(self._serialize_candidate(candidate)["provenance"])

    def _public_option(self, option: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in option.items() if key != "rank_score"}

    def _select_diverse_options(self, options: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        if limit <= 0 or not options:
            return []
        ordered = [dict(option) for option in options]
        for option in ordered:
            option["rank_score"] = option.get("base_rank_score", option.get("rank_score", 0.0))
            option["diversity_adjusted_rank_score"] = option.get("base_rank_score", option.get("rank_score", 0.0))

        if self.diversity_config.mode == "off" or len(ordered) <= limit:
            return ordered[:limit]

        selected: list[dict[str, Any]] = []
        remaining = ordered[:]
        while len(selected) < limit and remaining:
            slot_rank = len(selected) + 1
            if slot_rank == 1:
                chosen = remaining.pop(0)
                selected.append(chosen)
                continue

            for option in remaining:
                option["diversity_adjusted_rank_score"] = self._diversity_adjusted_score(
                    option,
                    selected=selected,
                    remaining=remaining,
                    slot_rank=slot_rank,
                )

            remaining.sort(
                key=lambda item: (
                    item["diversity_adjusted_rank_score"],
                    item.get("base_rank_score", item.get("rank_score", 0.0)),
                    item.get("already_known", False),
                ),
                reverse=True,
            )
            chosen = remaining.pop(0)
            chosen["rank_score"] = chosen["diversity_adjusted_rank_score"]
            selected.append(chosen)

        return selected[:limit]

    def _diversity_adjusted_score(
        self,
        option: dict[str, Any],
        *,
        selected: list[dict[str, Any]],
        remaining: list[dict[str, Any]],
        slot_rank: int,
    ) -> float:
        base_score = option.get("base_rank_score", option.get("rank_score", 0.0))
        if slot_rank < self.diversity_config.apply_from_rank:
            return base_score

        profile = self._option_source_profile(option)
        repeat_count = sum(1 for item in selected if self._option_source_profile(item) == profile)
        if repeat_count <= 0:
            return base_score

        next_best_alternative = max(
            (
                candidate.get("base_rank_score", candidate.get("rank_score", 0.0))
                for candidate in remaining
                if candidate["candidate_ref"] != option["candidate_ref"]
            ),
            default=0.0,
        )
        if (base_score - next_best_alternative) > self.diversity_config.min_score_gap:
            return base_score

        multiplier = self.diversity_config.strong_multiplier if self.diversity_config.mode == "strong" else 1.0
        adjusted = base_score - (self.diversity_config.strength * multiplier * repeat_count)
        return round(adjusted, 4)

    def _option_source_profile(self, option: dict[str, Any]) -> str:
        if option.get("source_profile"):
            return option["source_profile"]
        if option.get("already_known"):
            return "local"
        sources = option.get("provenance", {}).get("sources") or []
        source_set = set(sources)
        if "registry" in source_set or "reference" in source_set:
            return "official"
        if "smithery" in source_set:
            return "smithery"
        if "pulse" in source_set:
            return "pulse"
        return option.get("source", "other")

    def _candidate_relevance_note(self, result: dict[str, Any], request: str) -> str:
        title = result.get("title") or result["registry_name"]
        return f"{title} matched the request '{request}' with blended discovery score {result['discovery_score']}."

    def _candidate_trust_note(self, provenance: dict[str, Any]) -> str:
        sources = provenance.get("sources") or []
        reference = provenance.get("reference") or {}
        reference_kind = reference.get("source_kind")
        if "registry" in sources and "reference" in sources:
            return "Backed by the official MCP Registry and matched to an official reference server."
        if "registry" in sources and "smithery" in sources:
            return "Seen in both the official registry and Smithery."
        if "reference" in sources:
            if reference_kind == "reference_archived":
                return "Official archived reference server from modelcontextprotocol/servers-archived."
            return "Official reference server from modelcontextprotocol/servers."
        if "registry" in sources:
            return "Backed by the official MCP Registry."
        if "pulse" in sources and "smithery" in sources:
            return "Seen in Pulse and Smithery, but not yet confirmed as canonical in the official registry."
        if "pulse" in sources:
            return "Discovered via Pulse and not yet confirmed as canonical in the official registry."
        if "smithery" in sources:
            return "Discovered via Smithery and not yet confirmed as canonical in the official registry."
        return "Local-only tool metadata."

    def _serialize_ranked_tool(self, item: RankedTool) -> dict[str, Any]:
        return {
            "tool_id": item.tool.tool_id,
            "registry_name": item.tool.registry_name,
            "title": item.tool.title,
            "description": item.tool.description,
            "version": item.tool.version,
            "status": item.tool.status,
            "transport_type": item.tool.transport_type,
            "endpoint_url": item.tool.endpoint_url,
            "homepage_url": item.tool.homepage_url,
            "repository_url": item.tool.repository_url,
            "repository_source": item.tool.repository_source,
            "repository_subfolder": item.tool.repository_subfolder,
            "requires_auth": item.tool.requires_auth,
            "auth_hint": item.tool.auth_hint,
            "source": item.tool.source,
            "catalog": {
                "source": item.tool.catalog_source,
                "status": item.tool.catalog_status,
                "last_registry_sync_at": item.tool.last_registry_sync_at,
                "last_seen_in_registry_at": item.tool.last_seen_in_registry_at,
            },
            "scores": {
                "final": item.final_score,
                "text": item.text_score,
                "performance": item.performance_score,
            },
            "trace_summary": {
                "total_uses": item.trace_summary.total_uses,
                "success_rate": round(item.trace_summary.success_rate, 4),
                "average_quality": round(item.trace_summary.average_quality, 4)
                if item.trace_summary.average_quality is not None
                else None,
                "reuse_rate": round(item.trace_summary.reuse_rate, 4),
                "average_latency_ms": round(item.trace_summary.average_latency_ms, 2)
                if item.trace_summary.average_latency_ms is not None
                else None,
            },
            "score_breakdown": item.score_breakdown,
            "added_at": item.tool.added_at,
            "updated_at": item.tool.updated_at,
        }

    def _serialize_ranked_candidate(self, item: RankedCandidate) -> dict[str, Any]:
        candidate = item.candidate
        serialized = self._serialize_candidate(candidate)
        plan = self._build_install_plan(candidate)
        serialized.update(
            {
                "discovery_score": item.discovery_score,
                "score_breakdown": item.score_breakdown,
                "installability": plan["installability"],
                "installability_reason": plan["installability_reason"],
                "recommended_launch_mode": plan["recommended_launch_mode"],
                "human_setup_viable": plan["human_setup_viable"],
                "next_action": plan["next_action"],
                "human_setup_summary": plan["human_setup_summary"],
                "required_env_vars": plan["required_env_vars"],
                "manual_steps": plan["manual_steps"],
            }
        )
        return serialized

    def _serialize_candidate(self, candidate: RegistryCandidate) -> dict[str, Any]:
        return {
            "registry_name": candidate.registry_name,
            "title": candidate.title,
            "description": candidate.description,
            "version": candidate.version,
            "status": candidate.status,
            "is_latest": candidate.is_latest,
            "transport_type": candidate.transport_type,
            "endpoint_url": candidate.endpoint_url,
            "homepage_url": candidate.homepage_url,
            "repository_url": candidate.repository_url,
            "repository_source": candidate.repository_source,
            "repository_subfolder": candidate.repository_subfolder,
            "requires_auth": candidate.requires_auth,
            "auth_hint": candidate.auth_hint,
            "published_at": candidate.published_at,
            "updated_at": candidate.updated_at,
            "discovery_source": candidate.discovery_source,
            "provenance": {
                "sources": candidate.source_list,
                "canonical_source": candidate.canonical_source,
                "canonical_registry_name": candidate.canonical_registry_name,
                "match_confidence": candidate.match_confidence,
                "reference": {
                    "source_kind": candidate.reference_source_kind,
                    "package_name": candidate.reference_package_name,
                    "slug": candidate.reference_slug,
                }
                if candidate.reference_source_kind
                else None,
            },
            "reference": {
                "source_kind": candidate.reference_source_kind,
                "package_name": candidate.reference_package_name,
                "slug": candidate.reference_slug,
            }
            if candidate.reference_source_kind
            else None,
            "smithery": {
                "qualified_name": candidate.smithery_qualified_name,
                "homepage_url": candidate.smithery_homepage_url,
                "score": candidate.smithery_score,
                "use_count": candidate.smithery_use_count,
                "verified": candidate.smithery_verified,
                "is_deployed": candidate.smithery_is_deployed,
            }
            if candidate.smithery_qualified_name is not None
            else None,
            "pulse": {
                "slug": candidate.pulse_slug,
                "url": candidate.pulse_url,
                "external_url": candidate.pulse_external_url,
                "github_stars": candidate.pulse_github_stars,
                "package_registry": candidate.pulse_package_registry,
                "package_name": candidate.pulse_package_name,
                "package_download_count": candidate.pulse_package_download_count,
                "ai_description": candidate.pulse_ai_description,
            }
            if candidate.pulse_slug is not None
            else None,
        }

    def _reference_slug_match(self, left: RegistryCandidate, right: RegistryCandidate) -> bool:
        left_slug = self._candidate_reference_comparison_slug(left)
        right_slug = self._candidate_reference_comparison_slug(right)
        if not left_slug or not right_slug:
            return False
        if left_slug != right_slug:
            return False
        if not (left.reference_source_kind or right.reference_source_kind):
            return False
        left_title = (left.title or "").strip().lower()
        right_title = (right.title or "").strip().lower()
        return bool(left_title and right_title and left_title == right_title)

    def _candidate_reference_comparison_slug(self, candidate: RegistryCandidate) -> str | None:
        if candidate.reference_slug:
            return candidate.reference_slug

        value = candidate.canonical_registry_name or candidate.registry_name
        if not value:
            return None
        slug = value.lower().split("/")[-1]
        slug = slug.replace("@modelcontextprotocol/", "")
        slug = slug.replace("server-", "")
        slug = slug.replace("-mcp-server", "")
        slug = slug.replace("-mcp", "")
        slug = slug.replace("_", "-")
        slug = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")
        return slug or None

    def _official_reference_cache_is_stale(self) -> bool:
        refreshed_at = self.db.get_official_reference_cache_refreshed_at()
        if refreshed_at is None:
            return True
        try:
            refreshed = datetime.strptime(refreshed_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            return True
        return datetime.now(timezone.utc) - refreshed > self.reference_cache_ttl

    def _serialize_install(self, install: ToolInstallRecord) -> dict[str, Any]:
        return {
            "install_id": install.install_id,
            "tool_id": install.tool_id,
            "registry_name": install.registry_name,
            "selected_source": install.selected_source,
            "install_type": install.install_type,
            "install_status": install.install_status,
            "launch_config": install.launch_config,
            "required_env_vars": install.required_env_vars,
            "manual_steps": install.manual_steps,
            "install_notes": install.install_notes,
            "smoke_test_status": install.smoke_test_status,
            "last_error": install.last_error,
            "pending_review": self._serialize_pending_review(install),
            "created_at": install.created_at,
            "updated_at": install.updated_at,
        }

    def _serialize_registry_sync_state(self, state: Any) -> dict[str, Any] | None:
        if state is None:
            return None
        return {
            "sync_key": state.sync_key,
            "status": state.status,
            "last_started_at": state.last_started_at,
            "last_completed_at": state.last_completed_at,
            "last_cursor": state.last_cursor,
            "pages_synced": state.pages_synced,
            "inserted_count": state.inserted_count,
            "updated_count": state.updated_count,
            "skipped_count": state.skipped_count,
            "last_error": state.last_error,
        }

    def _sync_timestamp(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
