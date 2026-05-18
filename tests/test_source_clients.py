from __future__ import annotations

import json
import subprocess
import unittest
import urllib.error
from unittest.mock import Mock, patch

from tool_memory_mcp.pulse import PulseClient
from tool_memory_mcp.smithery import SmitheryClient


class SourceClientFallbackTest(unittest.TestCase):
    @patch("tool_memory_mcp.http_json.subprocess.run")
    @patch("tool_memory_mcp.http_json.urllib.request.urlopen")
    def test_pulse_client_falls_back_to_curl_when_urllib_fails(
        self,
        mock_urlopen: Mock,
        mock_run: Mock,
    ) -> None:
        mock_urlopen.side_effect = urllib.error.URLError("[Errno 8] nodename nor servname provided, or not known")
        mock_run.return_value = subprocess.CompletedProcess(
            args=["curl"],
            returncode=0,
            stdout=json.dumps({"servers": [{"name": "Supabase"}]}),
            stderr="",
        )

        client = PulseClient(timeout_seconds=3)
        payload = client.list_servers(query="supabase", count_per_page=1, offset=0)

        self.assertEqual(payload["servers"][0]["name"], "Supabase")
        self.assertTrue(mock_run.called)

    @patch("tool_memory_mcp.http_json.subprocess.run")
    @patch("tool_memory_mcp.http_json.urllib.request.urlopen")
    def test_smithery_client_falls_back_to_curl_when_urllib_fails(
        self,
        mock_urlopen: Mock,
        mock_run: Mock,
    ) -> None:
        mock_urlopen.side_effect = urllib.error.URLError("[Errno 8] nodename nor servname provided, or not known")
        mock_run.return_value = subprocess.CompletedProcess(
            args=["curl"],
            returncode=0,
            stdout=json.dumps({"servers": [{"qualifiedName": "example/supabase"}]}),
            stderr="",
        )

        client = SmitheryClient(api_key="test-key", timeout_seconds=3)
        payload = client.search_servers(query="supabase", page_size=1, page=1, top_k=3)

        self.assertEqual(payload["servers"][0]["qualifiedName"], "example/supabase")
        self.assertTrue(mock_run.called)


if __name__ == "__main__":
    unittest.main()
