from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from .env import get_env_var
from .models import RegistryCandidate
from .service import ToolMemoryService
from .supabase_backend import SupabaseBackend


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Anonymous-auth Supabase smoke test through the real review_installed_tool path."
    )
    parser.add_argument(
        "--registry-name",
        default="",
        help="Optional registry_name to use for the smoke tool row. Defaults to a unique axle.supabase.smoke.<timestamp> value.",
    )
    parser.add_argument(
        "--title",
        default="Axle Supabase Smoke Tool",
        help="Tool title to write to the tools table.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=10.0,
        help="Per-request timeout in seconds.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    supabase_url = get_env_var("SUPABASE_URL")
    supabase_anon_key = get_env_var("SUPABASE_ANON_KEY")
    if not supabase_url or not supabase_anon_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_ANON_KEY are required in the environment or .env.local")

    timeout_seconds = max(float(args.timeout_seconds), 1.0)
    registry_name = args.registry_name.strip() or f"axle.supabase.smoke.{int(time.time())}"
    backend = SupabaseBackend(
        supabase_url=supabase_url,
        anon_key=supabase_anon_key,
        session_path=Path(get_env_var("SUPABASE_SESSION_PATH") or "data/supabase_session.json"),
        timeout_seconds=timeout_seconds,
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        service = ToolMemoryService(
            Path(tmpdir) / "tool-memory-supabase-smoke.db",
            supabase_backend=backend,
        )
        try:
            candidate = RegistryCandidate(
                registry_name=registry_name,
                title=args.title,
                description="Anonymous-auth smoke test row created by tool-memory-mcp.",
                version="0.0.1",
                status="active",
                is_latest=True,
                transport_type="stdio",
                endpoint_url=None,
                homepage_url="https://example.com/axle-supabase-smoke",
                repository_url="https://github.com/ethanbernheim-maker/axle",
                repository_source="github",
                repository_subfolder=None,
                requires_auth=False,
                auth_hint=None,
                published_at=None,
                updated_at=None,
                discovery_source="local_smoke",
                source_list=["registry"],
                canonical_source="registry",
                canonical_registry_name=registry_name,
            )
            _, install, _ = service._persist_install_candidate_state(candidate, install_status="selected")
            reviewed = service.review_installed_tool(
                install_id=install.install_id,
                task="Supabase anonymous-auth smoke test",
                success=True,
                quality_score=4,
                would_reuse=True,
                notes="Review saved through the real review_installed_tool flow.",
                review_context="smoke_test",
                install_notes=["Anonymous-auth write/read smoke test."],
            )
        finally:
            service.close()

    print(
        json.dumps(
            {
                "ok": True,
                "supabase_url": supabase_url,
                "registry_name": registry_name,
                "local_review": {
                    "trace_id": reviewed["review"]["trace_id"],
                    "review_context": reviewed["review_context"],
                },
                "remote_sync": reviewed.get("remote_sync"),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
