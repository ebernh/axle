from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tool_memory_mcp.db import Database
from tool_memory_mcp.official_reference import (
    normalize_reference_entry,
    parse_active_reference_entries,
    parse_archived_reference_entries,
)


ACTIVE_README = """
## Reference Servers
- **[Filesystem](src/filesystem)** - Secure file operations with configurable access controls.
- **[Time](src/time)** - Time and timezone conversion capabilities.
### Archived
- **[PostgreSQL](https://github.com/modelcontextprotocol/servers-archived/tree/main/src/postgres)** - Read-only database access with schema inspection.
## Third-Party Servers
"""

ARCHIVED_README = """
## Archived Servers
- PostgreSQL
- Slack
"""


class OfficialReferenceParsingTest(unittest.TestCase):
    def test_parse_active_reference_entries(self) -> None:
        entries = parse_active_reference_entries(ACTIVE_README)
        self.assertEqual([entry.title for entry in entries], ["Filesystem", "Time"])
        self.assertEqual(entries[0].path, "src/filesystem")
        self.assertEqual(entries[0].source_kind, "reference_active")

    def test_parse_archived_reference_entries(self) -> None:
        entries = parse_archived_reference_entries(ACTIVE_README, ARCHIVED_README)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].title, "PostgreSQL")
        self.assertEqual(entries[0].path, "src/postgres")
        self.assertEqual(entries[0].source_kind, "reference_archived")

    def test_normalize_reference_entry_builds_package_candidate(self) -> None:
        entry = parse_archived_reference_entries(ACTIVE_README, ARCHIVED_README)[0]
        candidate = normalize_reference_entry(
            entry,
            package_manifest={
                "name": "@modelcontextprotocol/server-postgres",
                "version": "1.0.0",
                "description": "Read-only database access with schema inspection.",
            },
        )
        assert candidate is not None
        self.assertEqual(candidate.registry_name, "@modelcontextprotocol/server-postgres")
        self.assertEqual(candidate.canonical_source, "reference")
        self.assertEqual(candidate.reference_source_kind, "reference_archived")
        self.assertEqual(candidate.reference_slug, "postgres")

    def test_reference_cache_can_be_reused_after_refresh_failure(self) -> None:
        entry = parse_archived_reference_entries(ACTIVE_README, ARCHIVED_README)[0]
        candidate = normalize_reference_entry(
            entry,
            package_manifest={
                "name": "@modelcontextprotocol/server-postgres",
                "version": "1.0.0",
                "description": "Read-only database access with schema inspection.",
            },
        )
        assert candidate is not None

        with tempfile.TemporaryDirectory() as tmpdir:
            db = Database(Path(tmpdir) / "refs.db")
            try:
                db.replace_official_reference_candidates(
                    source_kind="reference_archived",
                    candidates=[candidate],
                )
                cached = db.list_official_reference_candidates()
                self.assertEqual(len(cached), 1)
                self.assertEqual(cached[0].registry_name, "@modelcontextprotocol/server-postgres")
                self.assertIsNotNone(db.get_official_reference_cache_refreshed_at())
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
