from __future__ import annotations

from pathlib import Path
import unittest

from tool_memory_mcp.supabase_backend import SupabaseBackend


class SupabaseSmokeHelpersTest(unittest.TestCase):
    def test_combine_notes_includes_task_and_optional_fields(self) -> None:
        backend = SupabaseBackend(
            supabase_url="https://example.supabase.co",
            anon_key="anon-key",
            session_path=Path("/tmp/test-supabase-session.json"),
        )
        notes = backend._combine_notes(
            task="Smoke test task",
            notes="Everything worked.",
            latency_ms=420,
            failure_type=None,
            failure_scope=None,
        )
        self.assertIn("task: Smoke test task", notes)
        self.assertIn("Everything worked.", notes)
        self.assertIn("latency_ms: 420", notes)

    def test_session_is_usable_requires_valid_token_user_and_future_expiry(self) -> None:
        backend = SupabaseBackend(
            supabase_url="https://example.supabase.co",
            anon_key="anon-key",
            session_path=Path("/tmp/test-supabase-session.json"),
        )
        self.assertTrue(
            backend._session_is_usable(
                {
                    "access_token": "token",
                    "refresh_token": "refresh",
                    "expires_at": 9999999999,
                    "user": {"id": "user-123"},
                }
            )
        )
        self.assertFalse(
            backend._session_is_usable(
                {
                    "access_token": "token",
                    "refresh_token": "refresh",
                    "expires_at": 1,
                    "user": {"id": "user-123"},
                }
            )
        )


if __name__ == "__main__":
    unittest.main()
