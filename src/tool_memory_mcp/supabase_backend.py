from __future__ import annotations

import json
import math
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .env import get_env_var
from .models import ToolEntry


class SupabaseBackend:
    def __init__(
        self,
        *,
        supabase_url: str,
        anon_key: str,
        session_path: Path,
        service_role_key: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.supabase_url = supabase_url.rstrip("/")
        self.anon_key = anon_key
        self.session_path = session_path
        self.service_role_key = service_role_key
        self.timeout_seconds = max(float(timeout_seconds), 1.0)

    @classmethod
    def from_env(cls) -> "SupabaseBackend | None":
        supabase_url = get_env_var("SUPABASE_URL")
        anon_key = get_env_var("SUPABASE_ANON_KEY")
        service_role_key = get_env_var("SUPABASE_SERVICE_ROLE_KEY")
        if not supabase_url or not anon_key:
            return None
        session_path = Path(get_env_var("SUPABASE_SESSION_PATH") or "data/supabase_session.json")
        timeout_seconds = float(get_env_var("SUPABASE_TIMEOUT_SECONDS") or "10.0")
        return cls(
            supabase_url=supabase_url,
            anon_key=anon_key,
            session_path=session_path,
            service_role_key=service_role_key,
            timeout_seconds=timeout_seconds,
        )

    def has_admin_access(self) -> bool:
        return bool(self.service_role_key)

    def sync_review(
        self,
        *,
        tool: ToolEntry,
        review_context: str,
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
    ) -> dict[str, Any]:
        session = self.ensure_anonymous_session()
        access_token = str(session["access_token"])
        user = dict(session["user"])
        user_id = str(user["id"])

        remote_tool = self.upsert_tool(tool=tool, access_token=access_token)
        remote_review = self.insert_review(
            tool_id=int(remote_tool["id"]),
            user_id=user_id,
            access_token=access_token,
            review_context=review_context,
            task=task,
            success=success,
            quality_score=quality_score,
            would_reuse=would_reuse,
            latency_ms=latency_ms,
            notes=notes,
            failure_type=failure_type,
            failure_scope=failure_scope,
            declared_auth_required=declared_auth_required,
            observed_auth_required=observed_auth_required,
            smoke_test_passed=smoke_test_passed,
            setup_friction_score=setup_friction_score,
            install_notes=install_notes,
        )
        return {
            "ok": True,
            "anonymous_user": {
                "id": user_id,
                "is_anonymous": user.get("is_anonymous"),
            },
            "tool": remote_tool,
            "review": remote_review,
        }

    def ensure_anonymous_session(self) -> dict[str, Any]:
        session = self._load_session()
        if session and self._session_is_usable(session):
            return session
        if session and session.get("refresh_token"):
            try:
                refreshed = self._refresh_session(str(session["refresh_token"]))
                self._save_session(refreshed)
                return refreshed
            except RuntimeError:
                pass
        signed_in = self._sign_in_anonymously()
        self._save_session(signed_in)
        return signed_in

    def upsert_tool(self, *, tool: ToolEntry, access_token: str) -> dict[str, Any]:
        payload = [
            {
                "registry_name": tool.registry_name,
                "title": tool.title,
                "description": tool.description,
                "homepage_url": tool.homepage_url,
                "repository_url": tool.repository_url,
                "installability": self._infer_installability(tool),
                "updated_at": self._now_iso(),
            }
        ]
        response = self._request_json(
            method="POST",
            path="rest/v1/tools",
            params={"on_conflict": "registry_name", "select": "id,registry_name,title"},
            access_token=access_token,
            prefer="resolution=merge-duplicates,return=representation",
            json_body=payload,
            error_label="Supabase tool upsert",
        )
        if not isinstance(response, list) or not response:
            raise RuntimeError("Supabase tool upsert did not return a row.")
        return dict(response[0])

    def insert_review(
        self,
        *,
        tool_id: int,
        user_id: str,
        access_token: str,
        review_context: str,
        task: str,
        success: bool,
        quality_score: int,
        would_reuse: bool,
        latency_ms: int | None,
        notes: str | None,
        failure_type: str | None,
        failure_scope: str | None,
        declared_auth_required: bool | None,
        observed_auth_required: bool | None,
        smoke_test_passed: bool | None,
        setup_friction_score: int | None,
        install_notes: list[str] | None,
    ) -> dict[str, Any]:
        payload = [
            {
                "tool_id": tool_id,
                "user_id": user_id,
                "review_context": review_context,
                "success": success,
                "quality_score": quality_score,
                "would_reuse": would_reuse,
                "setup_friction_score": setup_friction_score,
                "smoke_test_passed": smoke_test_passed,
                "observed_auth_required": observed_auth_required,
                "observed_auth_mismatch": self._compute_auth_mismatch(
                    declared_auth_required=declared_auth_required,
                    observed_auth_required=observed_auth_required,
                ),
                "notes": self._combine_notes(
                    task=task,
                    notes=notes,
                    latency_ms=latency_ms,
                    failure_type=failure_type,
                    failure_scope=failure_scope,
                ),
                "install_notes": self._serialize_install_notes(install_notes),
            }
        ]
        response = self._request_json(
            method="POST",
            path="rest/v1/reviews",
            params={"select": "id,tool_id,user_id,review_context,success,created_at"},
            access_token=access_token,
            prefer="return=representation",
            json_body=payload,
            error_label="Supabase review insert",
        )
        if not isinstance(response, list) or not response:
            raise RuntimeError("Supabase review insert did not return a row.")
        return dict(response[0])

    def _load_session(self) -> dict[str, Any] | None:
        if not self.session_path.exists():
            return None
        return json.loads(self.session_path.read_text(encoding="utf-8"))

    def _save_session(self, session: dict[str, Any]) -> None:
        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        self.session_path.write_text(json.dumps(session, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def _session_is_usable(self, session: dict[str, Any]) -> bool:
        access_token = session.get("access_token")
        user = session.get("user") or {}
        user_id = user.get("id")
        expires_at = session.get("expires_at")
        if not access_token or not user_id:
            return False
        if expires_at is None:
            return True
        try:
            return float(expires_at) > (time.time() + 60)
        except (TypeError, ValueError):
            return False

    def _sign_in_anonymously(self) -> dict[str, Any]:
        response = self._request_json(
            method="POST",
            path="auth/v1/signup",
            json_body={"data": {"source": "tool-memory-mcp"}},
            error_label="Supabase anonymous sign-in",
        )
        return self._normalize_session_payload(response)

    def _refresh_session(self, refresh_token: str) -> dict[str, Any]:
        response = self._request_json(
            method="POST",
            path="auth/v1/token",
            params={"grant_type": "refresh_token"},
            json_body={"refresh_token": refresh_token},
            error_label="Supabase session refresh",
        )
        return self._normalize_session_payload(response)

    def _normalize_session_payload(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise RuntimeError("Supabase auth did not return a JSON object.")
        access_token = payload.get("access_token")
        refresh_token = payload.get("refresh_token")
        user = payload.get("user")
        if not access_token or not refresh_token or not isinstance(user, dict) or not user.get("id"):
            raise RuntimeError(f"Supabase auth returned an incomplete session payload: {json.dumps(payload)}")
        normalized = dict(payload)
        if normalized.get("expires_at") is None and normalized.get("expires_in") is not None:
            normalized["expires_at"] = int(time.time()) + int(normalized["expires_in"])
        return normalized

    def _request_json(
        self,
        *,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        access_token: str | None = None,
        prefer: str | None = None,
        json_body: dict[str, Any] | list[dict[str, Any]] | None = None,
        error_label: str,
    ) -> Any:
        url = f"{self.supabase_url.rstrip('/')}/{path.lstrip('/')}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data: bytes | None = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        headers = {
            "apikey": self.anon_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {access_token or self.anon_key}",
        }
        if prefer:
            headers["Prefer"] = prefer
        request = urllib.request.Request(url, method=method.upper(), headers=headers, data=data)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"{error_label} failed with HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            try:
                return self._request_json_via_curl(
                    method=method,
                    url=url,
                    headers=headers,
                    json_body=json_body,
                    error_label=error_label,
                )
            except RuntimeError as curl_exc:
                raise RuntimeError(f"{error_label} failed: {exc.reason}") from curl_exc

    def _request_json_via_curl(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str],
        json_body: dict[str, Any] | list[dict[str, Any]] | None,
        error_label: str,
    ) -> Any:
        command = [
            "curl",
            "-sS",
            "--max-time",
            str(max(int(math.ceil(self.timeout_seconds)), 1)),
            "-X",
            method.upper(),
        ]
        for name, value in headers.items():
            command.extend(["-H", f"{name}: {value}"])
        if json_body is not None:
            command.extend(["--data", json.dumps(json_body)])
        command.append(url)
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            stderr = (completed.stderr or "").strip()
            raise RuntimeError(
                f"{error_label} failed via curl (exit {completed.returncode}): {stderr or 'unknown error'}"
            )
        raw = completed.stdout.strip()
        return json.loads(raw) if raw else None

    def _admin_request_json(
        self,
        *,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        prefer: str | None = None,
        json_body: dict[str, Any] | list[dict[str, Any]] | None = None,
        error_label: str,
    ) -> Any:
        if not self.service_role_key:
            raise RuntimeError("SUPABASE_SERVICE_ROLE_KEY is required for catalog sync.")
        url = f"{self.supabase_url.rstrip('/')}/{path.lstrip('/')}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data: bytes | None = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        headers = {
            "apikey": self.service_role_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.service_role_key}",
        }
        if prefer:
            headers["Prefer"] = prefer
        request = urllib.request.Request(url, method=method.upper(), headers=headers, data=data)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"{error_label} failed with HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            try:
                return self._request_json_via_curl(
                    method=method,
                    url=url,
                    headers=headers,
                    json_body=json_body,
                    error_label=error_label,
                )
            except RuntimeError as curl_exc:
                raise RuntimeError(f"{error_label} failed: {exc.reason}") from curl_exc

    def upsert_catalog_candidate(self, candidate, *, synced_at: str) -> dict[str, Any]:
        rows = self.upsert_catalog_candidates([candidate], synced_at=synced_at)
        if not rows:
            raise RuntimeError("Supabase catalog tool upsert did not return a row.")
        return rows[0]

    def upsert_catalog_candidates(self, candidates: list[Any], *, synced_at: str) -> list[dict[str, Any]]:
        payload = [self._catalog_tool_payload(candidate, synced_at=synced_at) for candidate in candidates]
        try:
            response = self._admin_request_json(
                method="POST",
                path="rest/v1/tools",
                params={"on_conflict": "registry_name", "select": "id,registry_name,title,catalog_source,catalog_status,last_registry_sync_at"},
                prefer="resolution=merge-duplicates,return=representation",
                json_body=payload,
                error_label="Supabase catalog tool upsert",
            )
        except RuntimeError as exc:
            message = str(exc)
            if "schema cache" not in message.lower() and "Could not find" not in message:
                raise
            narrowed_payload = [
                self._catalog_tool_payload(candidate, synced_at=synced_at, include_extended_columns=False)
                for candidate in candidates
            ]
            response = self._admin_request_json(
                method="POST",
                path="rest/v1/tools",
                params={"on_conflict": "registry_name", "select": "id,registry_name,title,catalog_source,catalog_status,last_registry_sync_at"},
                prefer="resolution=merge-duplicates,return=representation",
                json_body=narrowed_payload,
                error_label="Supabase catalog tool upsert",
            )
        if not isinstance(response, list):
            raise RuntimeError("Supabase catalog tool upsert did not return rows.")
        return [dict(item) for item in response]

    def sync_official_catalog(
        self,
        *,
        registry_client,
        page_size: int = 100,
        page_budget: int | None = None,
    ) -> dict[str, Any]:
        if not self.service_role_key:
            raise RuntimeError("SUPABASE_SERVICE_ROLE_KEY is required for catalog sync.")
        synced_at = self._now_iso()
        cursor: str | None = None
        pages_synced = 0
        synced_tool_count = 0
        skipped_count = 0
        while True:
            if page_budget is not None and pages_synced >= max(int(page_budget), 0):
                break
            payload = registry_client.list_servers(limit=page_size, cursor=cursor)
            pages_synced += 1
            page_candidates_by_name: dict[str, Any] = {}
            for entry in payload.get("servers", []):
                from .registry import normalize_registry_entry

                candidate = normalize_registry_entry(entry)
                if candidate is None:
                    skipped_count += 1
                    continue
                page_candidates_by_name[candidate.registry_name] = candidate
            page_candidates = list(page_candidates_by_name.values())
            if page_candidates:
                self.upsert_catalog_candidates(page_candidates, synced_at=synced_at)
                synced_tool_count += len(page_candidates)
            cursor = (payload.get("metadata") or {}).get("nextCursor")
            if not cursor:
                break
        return {
            "status": "completed" if cursor is None else "partial",
            "synced_at": synced_at,
            "pages_synced": pages_synced,
            "synced_tool_count": synced_tool_count,
            "skipped_count": skipped_count,
        }

    def _catalog_tool_payload(self, candidate, *, synced_at: str, include_extended_columns: bool = True) -> dict[str, Any]:
        payload = {
            "registry_name": candidate.registry_name,
            "title": candidate.title,
            "description": candidate.description,
            "homepage_url": candidate.homepage_url,
            "repository_url": candidate.repository_url,
            "installability": self._installability_from_candidate(candidate),
            "catalog_source": "registry",
            "catalog_status": "active",
            "last_registry_sync_at": synced_at,
            "last_seen_in_registry_at": synced_at,
            "updated_at": synced_at,
            "metadata": {
                "canonical_source": candidate.canonical_source,
                "canonical_registry_name": candidate.canonical_registry_name,
                "is_latest": candidate.is_latest,
                "published_at": candidate.published_at,
                "updated_at": candidate.updated_at,
                "source_list": candidate.source_list,
                "raw": candidate.raw,
            },
        }
        if include_extended_columns:
            payload.update(
                {
                    "version": candidate.version,
                    "status": candidate.status,
                    "transport_type": candidate.transport_type,
                    "endpoint_url": candidate.endpoint_url,
                    "repository_source": candidate.repository_source,
                    "repository_subfolder": candidate.repository_subfolder,
                    "requires_auth": candidate.requires_auth,
                    "auth_hint": candidate.auth_hint,
                    "source": candidate.discovery_source,
                }
            )
        return payload

    def _infer_installability(self, tool: ToolEntry) -> str:
        if tool.transport_type in {"streamable-http", "http", "sse"}:
            return "remote_ready"
        return "manual_assist"

    def _installability_from_candidate(self, candidate) -> str:
        if candidate.transport_type in {"streamable-http", "http", "sse"}:
            return "remote_ready"
        return "manual_assist"

    def _compute_auth_mismatch(
        self,
        *,
        declared_auth_required: bool | None,
        observed_auth_required: bool | None,
    ) -> bool | None:
        if declared_auth_required is None or observed_auth_required is None:
            return None
        return declared_auth_required != observed_auth_required

    def _serialize_install_notes(self, install_notes: list[str] | None) -> str | None:
        cleaned = [note.strip() for note in (install_notes or []) if note and note.strip()]
        if not cleaned:
            return None
        return "\n".join(cleaned)

    def _combine_notes(
        self,
        *,
        task: str,
        notes: str | None,
        latency_ms: int | None,
        failure_type: str | None,
        failure_scope: str | None,
    ) -> str:
        parts = [f"task: {task.strip()}"]
        if notes and notes.strip():
            parts.append(notes.strip())
        if latency_ms is not None:
            parts.append(f"latency_ms: {latency_ms}")
        if failure_type:
            parts.append(f"failure_type: {failure_type}")
        if failure_scope:
            parts.append(f"failure_scope: {failure_scope}")
        return "\n".join(parts)

    def _now_iso(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
