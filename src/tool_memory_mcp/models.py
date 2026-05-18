from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolEntry:
    tool_id: int
    registry_name: str
    title: str | None
    description: str | None
    version: str | None
    status: str | None
    transport_type: str | None
    endpoint_url: str | None
    homepage_url: str | None
    repository_url: str | None
    repository_source: str | None
    repository_subfolder: str | None
    requires_auth: bool
    auth_hint: str | None
    tags: list[str] = field(default_factory=list)
    source: str = "mcp_registry"
    catalog_source: str | None = None
    catalog_status: str | None = None
    last_registry_sync_at: str | None = None
    last_seen_in_registry_at: str | None = None
    added_at: str | None = None
    updated_at: str | None = None


@dataclass
class TraceSummary:
    total_uses: int = 0
    success_rate: float = 0.0
    average_quality: float | None = None
    reuse_rate: float = 0.0
    average_latency_ms: float | None = None


@dataclass
class RankedTool:
    tool: ToolEntry
    text_score: float
    performance_score: float
    final_score: float
    trace_summary: TraceSummary
    score_breakdown: dict[str, float]


@dataclass
class RegistryCandidate:
    registry_name: str
    title: str | None
    description: str | None
    version: str | None
    status: str | None
    is_latest: bool
    transport_type: str | None
    endpoint_url: str | None
    homepage_url: str | None
    repository_url: str | None
    repository_source: str | None
    repository_subfolder: str | None
    requires_auth: bool
    auth_hint: str | None
    published_at: str | None
    updated_at: str | None
    discovery_source: str = "registry"
    source_list: list[str] = field(default_factory=list)
    canonical_source: str | None = None
    canonical_registry_name: str | None = None
    match_confidence: float | None = None
    reference_source_kind: str | None = None
    reference_package_name: str | None = None
    reference_slug: str | None = None
    smithery_qualified_name: str | None = None
    smithery_homepage_url: str | None = None
    smithery_score: float | None = None
    smithery_use_count: int | None = None
    smithery_verified: bool | None = None
    smithery_is_deployed: bool | None = None
    pulse_slug: str | None = None
    pulse_url: str | None = None
    pulse_external_url: str | None = None
    pulse_github_stars: int | None = None
    pulse_package_registry: str | None = None
    pulse_package_name: str | None = None
    pulse_package_download_count: int | None = None
    pulse_ai_description: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class RankedCandidate:
    candidate: RegistryCandidate
    discovery_score: float
    score_breakdown: dict[str, float]


@dataclass
class ToolInstallRecord:
    install_id: int
    tool_id: int | None
    registry_name: str
    selected_source: str
    install_type: str
    install_status: str
    launch_config: dict[str, Any]
    required_env_vars: list[str]
    manual_steps: list[str]
    install_notes: list[str]
    smoke_test_status: str
    last_error: str | None
    pending_review_status: str = "none"
    pending_review_context: str | None = None
    pending_review_trigger: str | None = None
    pending_review_priority: str | None = None
    pending_review_draft: dict[str, Any] | None = None
    pending_review_updated_at: str | None = None
    last_review_context: str | None = None
    last_reviewed_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class RegistrySyncState:
    sync_key: str
    status: str
    last_started_at: str | None = None
    last_completed_at: str | None = None
    last_cursor: str | None = None
    pages_synced: int = 0
    inserted_count: int = 0
    updated_count: int = 0
    skipped_count: int = 0
    last_error: str | None = None
