from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import RegistryCandidate, RegistrySyncState, ToolEntry, ToolInstallRecord, TraceSummary


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS tools (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                registry_name TEXT NOT NULL UNIQUE,
                title TEXT,
                description TEXT,
                version TEXT,
                status TEXT,
                transport_type TEXT,
                endpoint_url TEXT,
                homepage_url TEXT,
                repository_url TEXT,
                repository_source TEXT,
                repository_subfolder TEXT,
                requires_auth INTEGER NOT NULL DEFAULT 0,
                auth_hint TEXT,
                tags_json TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'mcp_registry',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS usage_traces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tool_id INTEGER NOT NULL,
                task TEXT NOT NULL,
                success INTEGER NOT NULL,
                quality_score INTEGER NOT NULL,
                would_reuse INTEGER NOT NULL,
                latency_ms INTEGER,
                notes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(tool_id) REFERENCES tools(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS registry_cache (
                registry_name TEXT NOT NULL,
                version TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(registry_name, version)
            );

            CREATE TABLE IF NOT EXISTS official_reference_cache (
                cache_key TEXT PRIMARY KEY,
                source_kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                refreshed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS registry_sync_state (
                sync_key TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'never_run',
                last_started_at TEXT,
                last_completed_at TEXT,
                last_cursor TEXT,
                pages_synced INTEGER NOT NULL DEFAULT 0,
                inserted_count INTEGER NOT NULL DEFAULT 0,
                updated_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT
            );

            CREATE TABLE IF NOT EXISTS tool_installs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tool_id INTEGER,
                registry_name TEXT NOT NULL UNIQUE,
                selected_source TEXT NOT NULL,
                install_type TEXT NOT NULL,
                install_status TEXT NOT NULL,
                launch_config_json TEXT NOT NULL DEFAULT '{}',
                required_env_vars_json TEXT NOT NULL DEFAULT '[]',
                manual_steps_json TEXT NOT NULL DEFAULT '[]',
                install_notes_json TEXT NOT NULL DEFAULT '[]',
                smoke_test_status TEXT NOT NULL DEFAULT 'not_run',
                last_error TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(tool_id) REFERENCES tools(id) ON DELETE SET NULL
            );
            """
        )
        self._ensure_column("usage_traces", "failure_type", "TEXT")
        self._ensure_column("usage_traces", "failure_scope", "TEXT")
        self._ensure_column("usage_traces", "declared_auth_required", "INTEGER")
        self._ensure_column("usage_traces", "observed_auth_required", "INTEGER")
        self._ensure_column("usage_traces", "smoke_test_passed", "INTEGER")
        self._ensure_column("usage_traces", "setup_friction_score", "INTEGER")
        self._ensure_column("usage_traces", "review_context", "TEXT")
        self._ensure_column("tool_installs", "install_notes_json", "TEXT NOT NULL DEFAULT '[]'")
        self._ensure_column("tool_installs", "pending_review_status", "TEXT NOT NULL DEFAULT 'none'")
        self._ensure_column("tool_installs", "pending_review_context", "TEXT")
        self._ensure_column("tool_installs", "pending_review_trigger", "TEXT")
        self._ensure_column("tool_installs", "pending_review_priority", "TEXT")
        self._ensure_column("tool_installs", "pending_review_draft_json", "TEXT")
        self._ensure_column("tool_installs", "pending_review_updated_at", "TEXT")
        self._ensure_column("tool_installs", "last_review_context", "TEXT")
        self._ensure_column("tool_installs", "last_reviewed_at", "TEXT")
        self._ensure_column("tools", "catalog_source", "TEXT")
        self._ensure_column("tools", "catalog_status", "TEXT")
        self._ensure_column("tools", "last_registry_sync_at", "TEXT")
        self._ensure_column("tools", "last_seen_in_registry_at", "TEXT")
        self.conn.commit()

    def _ensure_column(self, table_name: str, column_name: str, definition: str) -> None:
        rows = self.conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        existing = {row["name"] for row in rows}
        if column_name in existing:
            return
        self.conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")

    def close(self) -> None:
        self.conn.close()

    def list_tools(self) -> list[ToolEntry]:
        rows = self.conn.execute(
            """
            SELECT
                id,
                registry_name,
                title,
                description,
                version,
                status,
                transport_type,
                endpoint_url,
                homepage_url,
                repository_url,
                repository_source,
                repository_subfolder,
                requires_auth,
                auth_hint,
                tags_json,
                source,
                catalog_source,
                catalog_status,
                last_registry_sync_at,
                last_seen_in_registry_at,
                created_at,
                updated_at
            FROM tools
            """
        ).fetchall()
        return [self._row_to_tool(row) for row in rows]

    def get_tool_by_id(self, tool_id: int) -> ToolEntry | None:
        row = self.conn.execute(
            """
            SELECT
                id,
                registry_name,
                title,
                description,
                version,
                status,
                transport_type,
                endpoint_url,
                homepage_url,
                repository_url,
                repository_source,
                repository_subfolder,
                requires_auth,
                auth_hint,
                tags_json,
                source,
                catalog_source,
                catalog_status,
                last_registry_sync_at,
                last_seen_in_registry_at,
                created_at,
                updated_at
            FROM tools
            WHERE id = ?
            """,
            (tool_id,),
        ).fetchone()
        return self._row_to_tool(row) if row else None

    def get_tool_by_registry_name(self, registry_name: str) -> ToolEntry | None:
        row = self.conn.execute(
            """
            SELECT
                id,
                registry_name,
                title,
                description,
                version,
                status,
                transport_type,
                endpoint_url,
                homepage_url,
                repository_url,
                repository_source,
                repository_subfolder,
                requires_auth,
                auth_hint,
                tags_json,
                source,
                catalog_source,
                catalog_status,
                last_registry_sync_at,
                last_seen_in_registry_at,
                created_at,
                updated_at
            FROM tools
            WHERE registry_name = ?
            """,
            (registry_name,),
        ).fetchone()
        return self._row_to_tool(row) if row else None

    def upsert_tool(
        self,
        candidate: RegistryCandidate,
        tags: list[str] | None = None,
        *,
        catalog_source: str | None = None,
        catalog_status: str | None = None,
        last_registry_sync_at: str | None = None,
        last_seen_in_registry_at: str | None = None,
    ) -> ToolEntry:
        tag_payload = json.dumps(tags or [], sort_keys=True)
        self.conn.execute(
            """
            INSERT INTO tools (
                registry_name,
                title,
                description,
                version,
                status,
                transport_type,
                endpoint_url,
                homepage_url,
                repository_url,
                repository_source,
                repository_subfolder,
                requires_auth,
                auth_hint,
                tags_json,
                source,
                catalog_source,
                catalog_status,
                last_registry_sync_at,
                last_seen_in_registry_at,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(registry_name) DO UPDATE SET
                title = excluded.title,
                description = excluded.description,
                version = excluded.version,
                status = excluded.status,
                transport_type = excluded.transport_type,
                endpoint_url = excluded.endpoint_url,
                homepage_url = excluded.homepage_url,
                repository_url = excluded.repository_url,
                repository_source = excluded.repository_source,
                repository_subfolder = excluded.repository_subfolder,
                requires_auth = excluded.requires_auth,
                auth_hint = excluded.auth_hint,
                tags_json = excluded.tags_json,
                catalog_source = COALESCE(excluded.catalog_source, tools.catalog_source),
                catalog_status = COALESCE(excluded.catalog_status, tools.catalog_status),
                last_registry_sync_at = COALESCE(excluded.last_registry_sync_at, tools.last_registry_sync_at),
                last_seen_in_registry_at = COALESCE(excluded.last_seen_in_registry_at, tools.last_seen_in_registry_at),
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                candidate.registry_name,
                candidate.title,
                candidate.description,
                candidate.version,
                candidate.status,
                candidate.transport_type,
                candidate.endpoint_url,
                candidate.homepage_url,
                candidate.repository_url,
                candidate.repository_source,
                candidate.repository_subfolder,
                int(candidate.requires_auth),
                candidate.auth_hint,
                tag_payload,
                candidate.discovery_source,
                catalog_source,
                catalog_status,
                last_registry_sync_at,
                last_seen_in_registry_at,
            ),
        )
        self.conn.commit()
        tool = self.get_tool_by_registry_name(candidate.registry_name)
        if tool is None:
            raise RuntimeError(f"Failed to persist tool: {candidate.registry_name}")
        return tool

    def insert_trace(
        self,
        *,
        tool_id: int,
        task: str,
        success: bool,
        quality_score: int,
        would_reuse: bool,
        latency_ms: int | None,
        notes: str | None,
        failure_type: str | None = None,
        failure_scope: str | None = None,
        declared_auth_required: bool | None = None,
        observed_auth_required: bool | None = None,
        smoke_test_passed: bool | None = None,
        setup_friction_score: int | None = None,
        review_context: str | None = None,
    ) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO usage_traces (
                tool_id,
                task,
                success,
                quality_score,
                would_reuse,
                latency_ms,
                notes,
                failure_type,
                failure_scope,
                declared_auth_required,
                observed_auth_required,
                smoke_test_passed,
                setup_friction_score,
                review_context
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tool_id,
                task,
                int(success),
                quality_score,
                int(would_reuse),
                latency_ms,
                notes,
                failure_type,
                failure_scope,
                int(declared_auth_required) if declared_auth_required is not None else None,
                int(observed_auth_required) if observed_auth_required is not None else None,
                int(smoke_test_passed) if smoke_test_passed is not None else None,
                setup_friction_score,
                review_context,
            ),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def upsert_tool_install(
        self,
        *,
        tool_id: int | None,
        registry_name: str,
        selected_source: str,
        install_type: str,
        install_status: str,
        launch_config: dict[str, Any],
        required_env_vars: list[str],
        manual_steps: list[str],
        install_notes: list[str] | None = None,
        smoke_test_status: str = "not_run",
        last_error: str | None = None,
    ) -> ToolInstallRecord:
        self.conn.execute(
            """
            INSERT INTO tool_installs (
                tool_id,
                registry_name,
                selected_source,
                install_type,
                install_status,
                launch_config_json,
                required_env_vars_json,
                manual_steps_json,
                install_notes_json,
                smoke_test_status,
                last_error,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(registry_name) DO UPDATE SET
                tool_id = excluded.tool_id,
                selected_source = excluded.selected_source,
                install_type = excluded.install_type,
                install_status = excluded.install_status,
                launch_config_json = excluded.launch_config_json,
                required_env_vars_json = excluded.required_env_vars_json,
                manual_steps_json = excluded.manual_steps_json,
                install_notes_json = excluded.install_notes_json,
                smoke_test_status = excluded.smoke_test_status,
                last_error = excluded.last_error,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                tool_id,
                registry_name,
                selected_source,
                install_type,
                install_status,
                json.dumps(launch_config, sort_keys=True),
                json.dumps(required_env_vars, sort_keys=True),
                json.dumps(manual_steps, sort_keys=True),
                json.dumps(install_notes or [], sort_keys=True),
                smoke_test_status,
                last_error,
            ),
        )
        self.conn.commit()
        install = self.get_tool_install_by_registry_name(registry_name)
        if install is None:
            raise RuntimeError(f"Failed to persist install state for {registry_name}")
        return install

    def get_tool_install(self, install_id: int) -> ToolInstallRecord | None:
        row = self.conn.execute(
            """
            SELECT
                id,
                tool_id,
                registry_name,
                selected_source,
                install_type,
                install_status,
                launch_config_json,
                required_env_vars_json,
                manual_steps_json,
                install_notes_json,
                smoke_test_status,
                last_error,
                pending_review_status,
                pending_review_context,
                pending_review_trigger,
                pending_review_priority,
                pending_review_draft_json,
                pending_review_updated_at,
                last_review_context,
                last_reviewed_at,
                created_at,
                updated_at
            FROM tool_installs
            WHERE id = ?
            """,
            (install_id,),
        ).fetchone()
        return self._row_to_install(row) if row else None

    def get_tool_install_by_registry_name(self, registry_name: str) -> ToolInstallRecord | None:
        row = self.conn.execute(
            """
            SELECT
                id,
                tool_id,
                registry_name,
                selected_source,
                install_type,
                install_status,
                launch_config_json,
                required_env_vars_json,
                manual_steps_json,
                install_notes_json,
                smoke_test_status,
                last_error,
                pending_review_status,
                pending_review_context,
                pending_review_trigger,
                pending_review_priority,
                pending_review_draft_json,
                pending_review_updated_at,
                last_review_context,
                last_reviewed_at,
                created_at,
                updated_at
            FROM tool_installs
            WHERE registry_name = ?
            """,
            (registry_name,),
        ).fetchone()
        return self._row_to_install(row) if row else None

    def update_tool_install_smoke_result(
        self,
        *,
        install_id: int,
        install_status: str,
        smoke_test_status: str,
        last_error: str | None,
    ) -> ToolInstallRecord:
        self.conn.execute(
            """
            UPDATE tool_installs
            SET install_status = ?,
                smoke_test_status = ?,
                last_error = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (install_status, smoke_test_status, last_error, install_id),
        )
        self.conn.commit()
        install = self.get_tool_install(install_id)
        if install is None:
            raise RuntimeError(f"Failed to update smoke-test status for install {install_id}")
        return install

    def update_tool_install_notes(self, *, install_id: int, install_notes: list[str]) -> ToolInstallRecord:
        self.conn.execute(
            """
            UPDATE tool_installs
            SET install_notes_json = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (json.dumps(install_notes, sort_keys=True), install_id),
        )
        self.conn.commit()
        install = self.get_tool_install(install_id)
        if install is None:
            raise RuntimeError(f"Failed to update install notes for install {install_id}")
        return install

    def update_tool_install_pending_review(
        self,
        *,
        install_id: int,
        status: str,
        context: str | None,
        trigger: str | None,
        priority: str | None,
        draft_review: dict[str, Any] | None,
    ) -> ToolInstallRecord:
        self.conn.execute(
            """
            UPDATE tool_installs
            SET pending_review_status = ?,
                pending_review_context = ?,
                pending_review_trigger = ?,
                pending_review_priority = ?,
                pending_review_draft_json = ?,
                pending_review_updated_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                status,
                context,
                trigger,
                priority,
                json.dumps(draft_review, sort_keys=True) if draft_review is not None else None,
                install_id,
            ),
        )
        self.conn.commit()
        install = self.get_tool_install(install_id)
        if install is None:
            raise RuntimeError(f"Failed to update pending review for install {install_id}")
        return install

    def mark_tool_install_review_saved(
        self,
        *,
        install_id: int,
        review_context: str | None,
    ) -> ToolInstallRecord:
        self.conn.execute(
            """
            UPDATE tool_installs
            SET pending_review_status = 'none',
                pending_review_context = NULL,
                pending_review_trigger = NULL,
                pending_review_priority = NULL,
                pending_review_draft_json = NULL,
                pending_review_updated_at = NULL,
                last_review_context = ?,
                last_reviewed_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (review_context, install_id),
        )
        self.conn.commit()
        install = self.get_tool_install(install_id)
        if install is None:
            raise RuntimeError(f"Failed to mark review saved for install {install_id}")
        return install

    def get_trace_summary(self, tool_id: int) -> TraceSummary:
        row = self.conn.execute(
            """
            SELECT
                COUNT(*) AS total_uses,
                AVG(success) AS success_rate,
                AVG(quality_score) AS average_quality,
                AVG(would_reuse) AS reuse_rate,
                AVG(latency_ms) AS average_latency_ms
            FROM usage_traces
            WHERE tool_id = ?
            """,
            (tool_id,),
        ).fetchone()
        if row is None:
            return TraceSummary()
        return TraceSummary(
            total_uses=int(row["total_uses"] or 0),
            success_rate=float(row["success_rate"] or 0.0),
            average_quality=float(row["average_quality"]) if row["average_quality"] is not None else None,
            reuse_rate=float(row["reuse_rate"] or 0.0),
            average_latency_ms=float(row["average_latency_ms"]) if row["average_latency_ms"] is not None else None,
        )

    def update_registry_sync_state(
        self,
        *,
        sync_key: str,
        status: str,
        last_started_at: str | None = None,
        last_completed_at: str | None = None,
        last_cursor: str | None = None,
        pages_synced: int | None = None,
        inserted_count: int | None = None,
        updated_count: int | None = None,
        skipped_count: int | None = None,
        last_error: str | None = None,
    ) -> RegistrySyncState:
        self.conn.execute(
            """
            INSERT INTO registry_sync_state (
                sync_key,
                status,
                last_started_at,
                last_completed_at,
                last_cursor,
                pages_synced,
                inserted_count,
                updated_count,
                skipped_count,
                last_error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sync_key) DO UPDATE SET
                status = excluded.status,
                last_started_at = COALESCE(excluded.last_started_at, registry_sync_state.last_started_at),
                last_completed_at = COALESCE(excluded.last_completed_at, registry_sync_state.last_completed_at),
                last_cursor = excluded.last_cursor,
                pages_synced = COALESCE(excluded.pages_synced, registry_sync_state.pages_synced),
                inserted_count = COALESCE(excluded.inserted_count, registry_sync_state.inserted_count),
                updated_count = COALESCE(excluded.updated_count, registry_sync_state.updated_count),
                skipped_count = COALESCE(excluded.skipped_count, registry_sync_state.skipped_count),
                last_error = excluded.last_error
            """,
            (
                sync_key,
                status,
                last_started_at,
                last_completed_at,
                last_cursor,
                pages_synced,
                inserted_count,
                updated_count,
                skipped_count,
                last_error,
            ),
        )
        self.conn.commit()
        state = self.get_registry_sync_state(sync_key)
        if state is None:
            raise RuntimeError(f"Failed to persist registry sync state: {sync_key}")
        return state

    def get_registry_sync_state(self, sync_key: str) -> RegistrySyncState | None:
        row = self.conn.execute(
            """
            SELECT
                sync_key,
                status,
                last_started_at,
                last_completed_at,
                last_cursor,
                pages_synced,
                inserted_count,
                updated_count,
                skipped_count,
                last_error
            FROM registry_sync_state
            WHERE sync_key = ?
            """,
            (sync_key,),
        ).fetchone()
        if row is None:
            return None
        return RegistrySyncState(
            sync_key=row["sync_key"],
            status=row["status"],
            last_started_at=row["last_started_at"],
            last_completed_at=row["last_completed_at"],
            last_cursor=row["last_cursor"],
            pages_synced=int(row["pages_synced"] or 0),
            inserted_count=int(row["inserted_count"] or 0),
            updated_count=int(row["updated_count"] or 0),
            skipped_count=int(row["skipped_count"] or 0),
            last_error=row["last_error"],
        )

    def mark_registry_catalog_stale(
        self,
        *,
        seen_registry_names: list[str],
        synced_at: str,
    ) -> int:
        if seen_registry_names:
            placeholders = ", ".join("?" for _ in seen_registry_names)
            cursor = self.conn.execute(
                f"""
                UPDATE tools
                SET catalog_status = 'stale',
                    last_registry_sync_at = ?
                WHERE catalog_source = 'registry'
                  AND registry_name NOT IN ({placeholders})
                """,
                (synced_at, *seen_registry_names),
            )
        else:
            cursor = self.conn.execute(
                """
                UPDATE tools
                SET catalog_status = 'stale',
                    last_registry_sync_at = ?
                WHERE catalog_source = 'registry'
                """,
                (synced_at,),
            )
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def replace_official_reference_candidates(
        self,
        *,
        source_kind: str,
        candidates: list[RegistryCandidate],
    ) -> None:
        self.conn.execute(
            """
            DELETE FROM official_reference_cache
            WHERE source_kind = ?
            """,
            (source_kind,),
        )
        for candidate in candidates:
            cache_key = f"{source_kind}:{candidate.reference_package_name or candidate.registry_name}"
            self.conn.execute(
                """
                INSERT INTO official_reference_cache (cache_key, source_kind, payload_json, refreshed_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    cache_key,
                    source_kind,
                    json.dumps(self._candidate_to_payload(candidate), sort_keys=True),
                ),
            )
        self.conn.commit()

    def list_official_reference_candidates(self) -> list[RegistryCandidate]:
        rows = self.conn.execute(
            """
            SELECT payload_json
            FROM official_reference_cache
            ORDER BY source_kind, cache_key
            """
        ).fetchall()
        return [self._payload_to_candidate(json.loads(row["payload_json"])) for row in rows]

    def get_official_reference_cache_refreshed_at(self) -> str | None:
        row = self.conn.execute(
            """
            SELECT MIN(refreshed_at) AS refreshed_at
            FROM official_reference_cache
            """
        ).fetchone()
        if row is None:
            return None
        return row["refreshed_at"]

    def cache_registry_candidate(self, candidate: RegistryCandidate) -> None:
        self.conn.execute(
            """
            INSERT INTO registry_cache (registry_name, version, payload_json, fetched_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(registry_name, version) DO UPDATE SET
                payload_json = excluded.payload_json,
                fetched_at = CURRENT_TIMESTAMP
            """,
            (
                candidate.registry_name,
                candidate.version or "",
                json.dumps(self._candidate_to_payload(candidate), sort_keys=True),
            ),
        )
        self.conn.commit()

    def get_cached_registry_candidate(
        self, registry_name: str, version: str | None = None
    ) -> RegistryCandidate | None:
        if version is None:
            row = self.conn.execute(
                """
                SELECT payload_json
                FROM registry_cache
                WHERE registry_name = ?
                ORDER BY fetched_at DESC
                LIMIT 1
                """,
                (registry_name,),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT payload_json
                FROM registry_cache
                WHERE registry_name = ? AND version = ?
                LIMIT 1
                """,
                (registry_name, version),
            ).fetchone()
        if row is None:
            return None
        return self._payload_to_candidate(json.loads(row["payload_json"]))

    def list_latest_cached_registry_candidates(
        self,
        *,
        official_only: bool = False,
        include_stale: bool = False,
    ) -> list[RegistryCandidate]:
        rows = self.conn.execute(
            """
            SELECT
                rc.registry_name,
                rc.payload_json,
                t.catalog_source,
                t.catalog_status
            FROM registry_cache rc
            JOIN (
                SELECT registry_name, MAX(fetched_at) AS max_fetched_at
                FROM registry_cache
                GROUP BY registry_name
            ) latest
              ON latest.registry_name = rc.registry_name
             AND latest.max_fetched_at = rc.fetched_at
            LEFT JOIN tools t
              ON t.registry_name = rc.registry_name
            ORDER BY rc.registry_name ASC
            """
        ).fetchall()

        candidates: list[RegistryCandidate] = []
        seen_registry_names: set[str] = set()
        for row in rows:
            registry_name = row["registry_name"]
            if registry_name in seen_registry_names:
                continue
            seen_registry_names.add(registry_name)

            if official_only and row["catalog_source"] != "registry":
                continue
            if not include_stale and row["catalog_status"] == "stale":
                continue

            candidates.append(self._payload_to_candidate(json.loads(row["payload_json"])))
        return candidates

    def count_synced_registry_tools(self, *, include_stale: bool = False) -> int:
        if include_stale:
            row = self.conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM tools
                WHERE catalog_source = 'registry'
                """
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM tools
                WHERE catalog_source = 'registry'
                  AND COALESCE(catalog_status, '') != 'stale'
                """
            ).fetchone()
        return int(row["count"] if row is not None else 0)

    def _row_to_tool(self, row: sqlite3.Row) -> ToolEntry:
        return ToolEntry(
            tool_id=int(row["id"]),
            registry_name=row["registry_name"],
            title=row["title"],
            description=row["description"],
            version=row["version"],
            status=row["status"],
            transport_type=row["transport_type"],
            endpoint_url=row["endpoint_url"],
            homepage_url=row["homepage_url"],
            repository_url=row["repository_url"],
            repository_source=row["repository_source"],
            repository_subfolder=row["repository_subfolder"],
            requires_auth=bool(row["requires_auth"]),
            auth_hint=row["auth_hint"],
            tags=json.loads(row["tags_json"] or "[]"),
            source=row["source"],
            catalog_source=row["catalog_source"],
            catalog_status=row["catalog_status"],
            last_registry_sync_at=row["last_registry_sync_at"],
            last_seen_in_registry_at=row["last_seen_in_registry_at"],
            added_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _candidate_to_payload(self, candidate: RegistryCandidate) -> dict[str, Any]:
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
            "source_list": candidate.source_list,
            "canonical_source": candidate.canonical_source,
            "canonical_registry_name": candidate.canonical_registry_name,
            "match_confidence": candidate.match_confidence,
            "reference_source_kind": candidate.reference_source_kind,
            "reference_package_name": candidate.reference_package_name,
            "reference_slug": candidate.reference_slug,
            "smithery_qualified_name": candidate.smithery_qualified_name,
            "smithery_homepage_url": candidate.smithery_homepage_url,
            "smithery_score": candidate.smithery_score,
            "smithery_use_count": candidate.smithery_use_count,
            "smithery_verified": candidate.smithery_verified,
            "smithery_is_deployed": candidate.smithery_is_deployed,
            "pulse_slug": candidate.pulse_slug,
            "pulse_url": candidate.pulse_url,
            "pulse_external_url": candidate.pulse_external_url,
            "pulse_github_stars": candidate.pulse_github_stars,
            "pulse_package_registry": candidate.pulse_package_registry,
            "pulse_package_name": candidate.pulse_package_name,
            "pulse_package_download_count": candidate.pulse_package_download_count,
            "pulse_ai_description": candidate.pulse_ai_description,
            "raw": candidate.raw,
        }

    def _payload_to_candidate(self, payload: dict[str, Any]) -> RegistryCandidate:
        return RegistryCandidate(
            registry_name=payload["registry_name"],
            title=payload.get("title"),
            description=payload.get("description"),
            version=payload.get("version"),
            status=payload.get("status"),
            is_latest=bool(payload.get("is_latest", False)),
            transport_type=payload.get("transport_type"),
            endpoint_url=payload.get("endpoint_url"),
            homepage_url=payload.get("homepage_url"),
            repository_url=payload.get("repository_url"),
            repository_source=payload.get("repository_source"),
            repository_subfolder=payload.get("repository_subfolder"),
            requires_auth=bool(payload.get("requires_auth", False)),
            auth_hint=payload.get("auth_hint"),
            published_at=payload.get("published_at"),
            updated_at=payload.get("updated_at"),
            discovery_source=payload.get("discovery_source", "registry"),
            source_list=list(payload.get("source_list") or []),
            canonical_source=payload.get("canonical_source"),
            canonical_registry_name=payload.get("canonical_registry_name"),
            match_confidence=float(payload["match_confidence"]) if payload.get("match_confidence") is not None else None,
            reference_source_kind=payload.get("reference_source_kind"),
            reference_package_name=payload.get("reference_package_name"),
            reference_slug=payload.get("reference_slug"),
            smithery_qualified_name=payload.get("smithery_qualified_name"),
            smithery_homepage_url=payload.get("smithery_homepage_url"),
            smithery_score=float(payload["smithery_score"]) if payload.get("smithery_score") is not None else None,
            smithery_use_count=int(payload["smithery_use_count"]) if payload.get("smithery_use_count") is not None else None,
            smithery_verified=bool(payload["smithery_verified"]) if payload.get("smithery_verified") is not None else None,
            smithery_is_deployed=bool(payload["smithery_is_deployed"]) if payload.get("smithery_is_deployed") is not None else None,
            pulse_slug=payload.get("pulse_slug"),
            pulse_url=payload.get("pulse_url"),
            pulse_external_url=payload.get("pulse_external_url"),
            pulse_github_stars=int(payload["pulse_github_stars"]) if payload.get("pulse_github_stars") is not None else None,
            pulse_package_registry=payload.get("pulse_package_registry"),
            pulse_package_name=payload.get("pulse_package_name"),
            pulse_package_download_count=int(payload["pulse_package_download_count"]) if payload.get("pulse_package_download_count") is not None else None,
            pulse_ai_description=payload.get("pulse_ai_description"),
            raw=payload.get("raw", {}),
        )

    def _row_to_install(self, row: sqlite3.Row) -> ToolInstallRecord:
        return ToolInstallRecord(
            install_id=int(row["id"]),
            tool_id=int(row["tool_id"]) if row["tool_id"] is not None else None,
            registry_name=row["registry_name"],
            selected_source=row["selected_source"],
            install_type=row["install_type"],
            install_status=row["install_status"],
            launch_config=json.loads(row["launch_config_json"] or "{}"),
            required_env_vars=json.loads(row["required_env_vars_json"] or "[]"),
            manual_steps=json.loads(row["manual_steps_json"] or "[]"),
            install_notes=json.loads(row["install_notes_json"] or "[]"),
            smoke_test_status=row["smoke_test_status"],
            last_error=row["last_error"],
            pending_review_status=row["pending_review_status"] or "none",
            pending_review_context=row["pending_review_context"],
            pending_review_trigger=row["pending_review_trigger"],
            pending_review_priority=row["pending_review_priority"],
            pending_review_draft=json.loads(row["pending_review_draft_json"]) if row["pending_review_draft_json"] else None,
            pending_review_updated_at=row["pending_review_updated_at"],
            last_review_context=row["last_review_context"],
            last_reviewed_at=row["last_reviewed_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
