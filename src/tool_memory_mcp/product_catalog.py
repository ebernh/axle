from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .models import RegistryCandidate
from .ranking import tokenize
from .registry import RegistryClient, normalize_registry_entry

AGGREGATOR_TOKENS = {
    "github",
    "gitlab",
    "smithery",
    "modelcontextprotocol",
}
GENERIC_TOKENS = {
    "ai",
    "app",
    "apps",
    "api",
    "cloud",
    "data",
    "database",
    "dev",
    "docs",
    "hq",
    "inc",
    "integration",
    "io",
    "labs",
    "platform",
    "service",
    "server",
    "systems",
    "tech",
    "tools",
    "workspace",
}


class ProductCatalogBuilder:
    def __init__(self, registry_client: RegistryClient | None = None) -> None:
        self.registry = registry_client or RegistryClient()

    def build(
        self,
        *,
        page_budget: int = 12,
        page_size: int = 100,
        min_score: float = 0.6,
    ) -> dict[str, Any]:
        cursor: str | None = None
        pages_checked = 0
        raw_candidates: list[dict[str, Any]] = []

        while pages_checked < max(page_budget, 1):
            payload = self.registry.list_servers(limit=page_size, cursor=cursor)
            pages_checked += 1
            for entry in payload.get("servers", []):
                candidate = normalize_registry_entry(entry)
                if candidate is None:
                    continue
                scored = score_product_candidate(candidate)
                if scored["product_score"] >= min_score:
                    raw_candidates.append(scored)
            cursor = (payload.get("metadata") or {}).get("nextCursor")
            if not cursor:
                break

        deduped = self._dedupe(raw_candidates)
        deduped.sort(key=lambda item: (item["product_score"], item["official_vendor_likelihood"]), reverse=True)
        return {
            "pages_checked": pages_checked,
            "candidate_count": len(deduped),
            "candidates": deduped,
        }

    def _dedupe(self, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        best_by_key: dict[str, dict[str, Any]] = {}
        for candidate in candidates:
            key = str(candidate["product_key"])
            previous = best_by_key.get(key)
            if previous is None or candidate["product_score"] > previous["product_score"]:
                best_by_key[key] = candidate
        return list(best_by_key.values())


def score_product_candidate(candidate: RegistryCandidate) -> dict[str, Any]:
    namespace, leaf = _split_registry_name(candidate.registry_name)
    host_tokens = _candidate_host_tokens(candidate)
    namespace_tokens = tokenize(namespace)
    leaf_tokens = tokenize(leaf)
    title_tokens = tokenize(candidate.title)
    description_tokens = tokenize(candidate.description)

    vendor_token = _choose_vendor_token(namespace_tokens, host_tokens, title_tokens, leaf_tokens)
    score = 0.0
    reasons: list[str] = []

    if vendor_token is not None:
        score += 0.35
        reasons.append(f"vendor_token:{vendor_token}")

    if vendor_token and vendor_token in host_tokens and vendor_token not in AGGREGATOR_TOKENS:
        score += 0.25
        reasons.append("vendor_domain_match")

    if vendor_token and vendor_token in namespace_tokens and vendor_token not in AGGREGATOR_TOKENS:
        score += 0.2
        reasons.append("vendor_namespace_match")

    if candidate.canonical_source == "registry":
        score += 0.08
        reasons.append("registry_canonical")

    if candidate.is_latest:
        score += 0.05
        reasons.append("latest")

    if (candidate.status or "").lower() == "active":
        score += 0.05
        reasons.append("active")

    if title_tokens and len(title_tokens) <= 3 and not (set(title_tokens) & GENERIC_TOKENS):
        score += 0.08
        reasons.append("concise_title")

    if namespace_tokens and namespace_tokens[0] in AGGREGATOR_TOKENS:
        score -= 0.2
        reasons.append("aggregator_namespace_penalty")

    if host_tokens and set(host_tokens) & AGGREGATOR_TOKENS:
        score -= 0.15
        reasons.append("aggregator_domain_penalty")

    if leaf_tokens and leaf_tokens[0] in {"server", "mcp"}:
        score -= 0.05
        reasons.append("generic_leaf_penalty")

    product_key = vendor_token or leaf or candidate.registry_name
    official_vendor_likelihood = bool(
        vendor_token
        and vendor_token in host_tokens
        and vendor_token in namespace_tokens
        and not (set(host_tokens) & AGGREGATOR_TOKENS)
    )

    return {
        "product_key": product_key,
        "registry_name": candidate.registry_name,
        "title": candidate.title,
        "description": candidate.description,
        "endpoint_url": candidate.endpoint_url,
        "homepage_url": candidate.homepage_url,
        "transport_type": candidate.transport_type,
        "status": candidate.status,
        "is_latest": candidate.is_latest,
        "canonical_source": candidate.canonical_source,
        "official_vendor_likelihood": official_vendor_likelihood,
        "vendor_token": vendor_token,
        "product_score": round(max(score, 0.0), 4),
        "reasons": reasons,
    }


def _split_registry_name(registry_name: str) -> tuple[str, str]:
    if "/" not in registry_name:
        return registry_name, registry_name
    namespace, leaf = registry_name.split("/", 1)
    return namespace, leaf


def _choose_vendor_token(
    namespace_tokens: list[str],
    host_tokens: list[str],
    title_tokens: list[str],
    leaf_tokens: list[str],
) -> str | None:
    candidates = [
        token
        for token in namespace_tokens + host_tokens + title_tokens + leaf_tokens
        if token not in AGGREGATOR_TOKENS and token not in GENERIC_TOKENS and len(token) >= 3
    ]
    if not candidates:
        return None
    counts = Counter(candidates)
    return counts.most_common(1)[0][0]


def _candidate_host_tokens(candidate: RegistryCandidate) -> list[str]:
    tokens: list[str] = []
    for value in (candidate.endpoint_url, candidate.homepage_url, candidate.repository_url):
        if not value:
            continue
        parsed = urlparse(value)
        host = (parsed.netloc or "").lower()
        if host.startswith("www."):
            host = host[4:]
        tokens.extend(tokenize(host))
    return tokens


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build a lightweight catalog of likely product/vendor MCPs from the official registry."
    )
    parser.add_argument("--page-budget", type=int, default=12, help="How many registry pages to scan.")
    parser.add_argument("--page-size", type=int, default=100, help="Registry page size.")
    parser.add_argument("--min-score", type=float, default=0.6, help="Minimum product-likelihood score to keep.")
    parser.add_argument("--output", help="Optional path to write the JSON report.")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    builder = ProductCatalogBuilder()
    report = builder.build(
        page_budget=max(int(args.page_budget), 1),
        page_size=max(int(args.page_size), 1),
        min_score=float(args.min_score),
    )
    serialized = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
