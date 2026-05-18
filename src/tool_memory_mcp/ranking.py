from __future__ import annotations

import json
import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from .models import RankedCandidate, RankedTool, RegistryCandidate, ToolEntry, TraceSummary

TOKEN_RE = re.compile(r"[a-z0-9]+")
QUERY_STOPLIKE_TOKENS = {
    "a",
    "an",
    "and",
    "for",
    "in",
    "into",
    "mcp",
    "of",
    "on",
    "server",
    "the",
    "to",
    "tool",
    "tools",
    "with",
}
GENERIC_CAPABILITY_TOKENS = {
    "api",
    "calendar",
    "chat",
    "content",
    "data",
    "database",
    "databases",
    "docs",
    "files",
    "filesystem",
    "integration",
    "integrations",
    "issues",
    "markdown",
    "market",
    "pages",
    "payments",
    "pull",
    "requests",
    "read",
    "reading",
    "scheduling",
    "search",
    "sqlite",
    "sql",
    "stock",
    "stocks",
    "mysql",
    "postgres",
    "postgresql",
    "workspace",
    "workspaces",
    "write",
    "writing",
}
AGGREGATOR_TOKENS = {"github", "gitlab", "smithery"}
REVERSE_DOMAIN_GENERIC_PARTS = {
    "ai",
    "app",
    "build",
    "chat",
    "ci",
    "cloud",
    "co",
    "com",
    "dev",
    "eu",
    "io",
    "mcp",
    "net",
    "org",
    "www",
}


def tokenize(text: str | None) -> list[str]:
    if not text:
        return []
    return TOKEN_RE.findall(text.lower())


def compute_text_relevance(
    query: str,
    *,
    name: str | None,
    title: str | None,
    description: str | None,
    tags: Iterable[str] | None = None,
) -> tuple[float, dict[str, float]]:
    query = query.strip().lower()
    if not query:
        return 0.0, {"exact_match": 0.0, "token_match": 0.0}

    query_tokens = tokenize(query)
    if not query_tokens:
        return 0.0, {"exact_match": 0.0, "token_match": 0.0}

    name_text = (name or "").lower()
    title_text = (title or "").lower()
    description_text = (description or "").lower()
    tag_text = " ".join(tags or []).lower()

    exact_match = 0.0
    if query in name_text:
        exact_match += 0.5
    if query in title_text:
        exact_match += 0.25
    if query in description_text:
        exact_match += 0.15
    if query in tag_text:
        exact_match += 0.1

    weighted_hits = 0.0
    max_weighted_hits = float(len(query_tokens) * 7.0)
    for token in query_tokens:
        if token in name_text:
            weighted_hits += 3.0
        if token in title_text:
            weighted_hits += 2.0
        if token in description_text:
            weighted_hits += 1.5
        if token in tag_text:
            weighted_hits += 0.5

    token_match = min(weighted_hits / max_weighted_hits, 1.0) if max_weighted_hits else 0.0
    score = min(exact_match + token_match, 1.0)
    return score, {"exact_match": round(exact_match, 4), "token_match": round(token_match, 4)}


def compute_performance_score(summary: TraceSummary) -> tuple[float, dict[str, float]]:
    if summary.total_uses == 0:
        return 0.0, {"confidence": 0.0, "success": 0.0, "quality": 0.0, "reuse": 0.0}

    quality = ((summary.average_quality or 0.0) / 5.0) if summary.average_quality is not None else 0.0
    raw_score = (summary.success_rate * 0.45) + (quality * 0.35) + (summary.reuse_rate * 0.20)
    confidence = min(math.log2(summary.total_uses + 1) / math.log2(6), 1.0)
    score = raw_score * confidence
    return score, {
        "confidence": round(confidence, 4),
        "success": round(summary.success_rate, 4),
        "quality": round(quality, 4),
        "reuse": round(summary.reuse_rate, 4),
    }


def rank_local_tool(tool: ToolEntry, query: str, summary: TraceSummary) -> RankedTool:
    text_score, text_breakdown = compute_text_relevance(
        query,
        name=tool.registry_name,
        title=tool.title,
        description=tool.description,
        tags=tool.tags,
    )
    performance_score, perf_breakdown = compute_performance_score(summary)
    if query.strip():
        final_score = (text_score * 0.8) + (performance_score * 0.2)
    else:
        final_score = max(performance_score, text_score)
    return RankedTool(
        tool=tool,
        text_score=round(text_score, 4),
        performance_score=round(performance_score, 4),
        final_score=round(final_score, 4),
        trace_summary=summary,
        score_breakdown={
            "text": round(text_score, 4),
            "performance": round(performance_score, 4),
            **{f"text_{k}": v for k, v in text_breakdown.items()},
            **{f"perf_{k}": v for k, v in perf_breakdown.items()},
        },
    )


def rank_registry_candidate(candidate: RegistryCandidate, query: str) -> RankedCandidate:
    score, breakdown = compute_text_relevance(
        query,
        name=candidate.registry_name,
        title=candidate.title,
        description=candidate.description,
        tags=[],
    )
    product_bonus, product_breakdown = compute_product_query_bonus(candidate, query)
    registry_bonus = 0.06 if "registry" in candidate.source_list else 0.0
    reference_bonus = 0.05 if candidate.reference_source_kind == "reference_active" else 0.0
    archived_reference_bonus = 0.025 if candidate.reference_source_kind == "reference_archived" else 0.0
    merged_bonus = 0.03 if ("registry" in candidate.source_list and "smithery" in candidate.source_list) else 0.0
    official_merge_bonus = 0.02 if ("registry" in candidate.source_list and "reference" in candidate.source_list) else 0.0
    freshness_bonus = 0.05 if candidate.is_latest and "registry" in candidate.source_list else 0.0
    latest_bonus = 0.05 if (candidate.status or "").lower() == "active" and "registry" in candidate.source_list else 0.0
    smithery_score_bonus = min(max(candidate.smithery_score or 0.0, 0.0), 1.0) * 0.15
    smithery_use_bonus = 0.0
    if candidate.smithery_use_count:
        smithery_use_bonus = min(math.log10(candidate.smithery_use_count + 1) / 4.0, 1.0) * 0.1
    smithery_verified_bonus = 0.05 if candidate.smithery_verified else 0.0
    smithery_deployed_bonus = 0.03 if candidate.smithery_is_deployed else 0.0
    pulse_source_bonus, pulse_stars_bonus, pulse_download_bonus = compute_pulse_ranking_bonus(candidate, query)
    final_score = min(
        score
        + product_bonus
        + registry_bonus
        + reference_bonus
        + archived_reference_bonus
        + merged_bonus
        + official_merge_bonus
        + freshness_bonus
        + latest_bonus
        + smithery_score_bonus
        + smithery_use_bonus
        + smithery_verified_bonus
        + smithery_deployed_bonus
        + pulse_source_bonus
        + pulse_stars_bonus
        + pulse_download_bonus,
        1.0,
    )
    return RankedCandidate(
        candidate=candidate,
        discovery_score=round(final_score, 4),
        score_breakdown={
            "text": round(score, 4),
            "product_query_bonus": round(product_bonus, 4),
            "registry_bonus": registry_bonus,
            "reference_bonus": reference_bonus,
            "archived_reference_bonus": archived_reference_bonus,
            "merged_bonus": merged_bonus,
            "official_merge_bonus": official_merge_bonus,
            "freshness_bonus": freshness_bonus,
            "active_bonus": latest_bonus,
            "smithery_score_bonus": round(smithery_score_bonus, 4),
            "smithery_use_bonus": round(smithery_use_bonus, 4),
            "smithery_verified_bonus": smithery_verified_bonus,
            "smithery_deployed_bonus": smithery_deployed_bonus,
            "pulse_source_bonus": round(pulse_source_bonus, 4),
            "pulse_stars_bonus": round(pulse_stars_bonus, 4),
            "pulse_download_bonus": round(pulse_download_bonus, 4),
            **product_breakdown,
            **breakdown,
        },
    )


def compute_pulse_ranking_bonus(candidate: RegistryCandidate, query: str) -> tuple[float, float, float]:
    if "pulse" not in candidate.source_list:
        return 0.0, 0.0, 0.0

    is_product_query = infer_product_anchor(query) is not None
    source_bonus = 0.025 if is_product_query else 0.05
    stars_bonus = 0.0
    if candidate.pulse_github_stars:
        max_bonus = 0.04 if is_product_query else 0.07
        stars_bonus = min(math.log10(candidate.pulse_github_stars + 1) / 5.0, 1.0) * max_bonus
    download_bonus = 0.0
    if candidate.pulse_package_download_count:
        max_bonus = 0.03 if is_product_query else 0.05
        download_bonus = min(math.log10(candidate.pulse_package_download_count + 1) / 6.0, 1.0) * max_bonus
    return source_bonus, stars_bonus, download_bonus


def compute_product_query_bonus(candidate: RegistryCandidate, query: str) -> tuple[float, dict[str, float | str | bool | None]]:
    anchor = infer_product_anchor(query)
    if anchor is None:
        return 0.0, {"product_anchor": None, "product_query_detected": False}

    vendor_token, reverse_domain_confidence = infer_candidate_vendor_token(candidate)
    candidate_tokens = set(
        tokenize(candidate.registry_name)
        + tokenize(candidate.title)
        + tokenize(candidate.description)
    )
    host_tokens = set(_candidate_host_tokens(candidate))
    hinted_registry_names = _product_vendor_hints().get(anchor, {})

    reverse_domain_bonus = 0.0
    vendor_namespace_bonus = 0.0
    vendor_domain_bonus = 0.0
    vendor_hint_bonus = 0.0
    aggregator_penalty = 0.0

    namespace_tokens = set(tokenize((candidate.registry_name or "").split("/", 1)[0]))
    namespace_has_anchor = vendor_token == anchor and reverse_domain_confidence >= 0.7
    host_has_anchor = anchor in host_tokens and not (host_tokens & AGGREGATOR_TOKENS)
    aggregator_wrapped = bool((namespace_tokens | host_tokens) & AGGREGATOR_TOKENS)

    if vendor_token == anchor and reverse_domain_confidence >= 0.9:
        reverse_domain_bonus = 0.12
    elif vendor_token == anchor and reverse_domain_confidence >= 0.7:
        reverse_domain_bonus = 0.08

    if namespace_has_anchor:
        vendor_namespace_bonus = 0.06
    if host_has_anchor:
        vendor_domain_bonus = 0.12
    if candidate.registry_name in hinted_registry_names:
        vendor_hint_bonus = max(min(float(hinted_registry_names[candidate.registry_name]), 0.12), 0.0)
    if aggregator_wrapped and anchor in candidate_tokens and not (namespace_has_anchor or host_has_anchor):
        aggregator_penalty = -0.08

    total = reverse_domain_bonus + vendor_namespace_bonus + vendor_domain_bonus + vendor_hint_bonus + aggregator_penalty
    return total, {
        "product_anchor": anchor,
        "product_query_detected": True,
        "product_vendor_token": vendor_token,
        "product_reverse_domain_confidence": round(reverse_domain_confidence, 4),
        "product_reverse_domain_bonus": round(reverse_domain_bonus, 4),
        "product_vendor_namespace_bonus": round(vendor_namespace_bonus, 4),
        "product_vendor_domain_bonus": round(vendor_domain_bonus, 4),
        "product_vendor_hint_bonus": round(vendor_hint_bonus, 4),
        "product_aggregator_penalty": round(aggregator_penalty, 4),
    }


def infer_product_anchor(query: str) -> str | None:
    tokens = tokenize(query)
    filtered = [token for token in tokens if token not in QUERY_STOPLIKE_TOKENS]
    if not filtered:
        return None

    counts = Counter(filtered)
    productish = [token for token in filtered if token not in GENERIC_CAPABILITY_TOKENS]
    if not productish:
        return None

    anchor = productish[0]
    unique_productish = set(productish)
    if counts[anchor] >= 2 or len(unique_productish) <= 2:
        return anchor
    return None


def infer_candidate_vendor_token(candidate: RegistryCandidate) -> tuple[str | None, float]:
    registry_name = candidate.registry_name or ""
    namespace, _, leaf = registry_name.partition("/")
    namespace_parts = [part for part in namespace.lower().split(".") if part]

    vendor_part = _last_meaningful_reverse_domain_part(namespace_parts)
    if vendor_part is not None:
        if any(part in AGGREGATOR_TOKENS for part in namespace_parts):
            confidence = 0.75
        elif namespace_parts and namespace_parts[0] in REVERSE_DOMAIN_GENERIC_PARTS:
            confidence = 0.95
        else:
            confidence = 0.75
        return vendor_part, confidence

    leaf_tokens = [token for token in tokenize(leaf) if token not in REVERSE_DOMAIN_GENERIC_PARTS and token not in AGGREGATOR_TOKENS]
    if leaf_tokens:
        return leaf_tokens[0], 0.45

    title_tokens = [token for token in tokenize(candidate.title) if token not in REVERSE_DOMAIN_GENERIC_PARTS and token not in AGGREGATOR_TOKENS]
    if title_tokens:
        return title_tokens[0], 0.3
    return None, 0.0


def _candidate_host_tokens(candidate: RegistryCandidate) -> list[str]:
    tokens: list[str] = []
    for value in (candidate.endpoint_url, candidate.homepage_url, candidate.repository_url):
        if not value:
            continue
        parsed = urlparse(value)
        host = (parsed.netloc or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if not host:
            continue
        tokens.extend(tokenize(host))
    return tokens


def _last_meaningful_reverse_domain_part(parts: list[str]) -> str | None:
    for part in reversed(parts):
        if part in REVERSE_DOMAIN_GENERIC_PARTS or part in AGGREGATOR_TOKENS:
            continue
        return part
    return None


@lru_cache(maxsize=1)
def _product_vendor_hints() -> dict[str, dict[str, float]]:
    hints_path = Path(__file__).with_name("product_vendor_hints.json")
    if not hints_path.exists():
        return {}
    payload = json.loads(hints_path.read_text(encoding="utf-8"))
    hints: dict[str, dict[str, float]] = {}
    if not isinstance(payload, dict):
        return hints
    for anchor, entries in payload.items():
        if not isinstance(entries, list):
            continue
        anchor_map: dict[str, float] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            registry_name = entry.get("registry_name")
            confidence = entry.get("reverse_domain_confidence", 0.08)
            if isinstance(registry_name, str):
                anchor_map[registry_name] = float(confidence) * 0.1
        if anchor_map:
            hints[str(anchor).lower()] = anchor_map
    return hints
