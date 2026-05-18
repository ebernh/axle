from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from typing import Any


class RuntimeManager:
    def smoke_test(self, launch_config: dict[str, Any], provided_env: dict[str, str] | None = None) -> dict[str, Any]:
        launch_mode = launch_config.get("launch_mode")
        if launch_mode == "remote_http":
            return self._smoke_test_remote_http(launch_config, provided_env or {})
        if launch_mode in {"npx_stdio", "uvx_stdio"}:
            return self._smoke_test_stdio(launch_config, provided_env or {})
        return {
            "success": False,
            "message": f"Unsupported launch mode for smoke test: {launch_mode}",
            "details": {},
        }

    def _smoke_test_remote_http(self, launch_config: dict[str, Any], provided_env: dict[str, str]) -> dict[str, Any]:
        url = launch_config.get("endpoint_url")
        if not isinstance(url, str) or not url:
            return {"success": False, "message": "Missing remote endpoint URL", "details": {}}

        header_specs = launch_config.get("headers") or []
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        missing_headers: list[str] = []
        for spec in header_specs:
            name = spec.get("name")
            if not name:
                continue
            if name in provided_env:
                headers[name] = provided_env[name]
            elif spec.get("required"):
                missing_headers.append(name)
        if missing_headers:
            return {
                "success": False,
                "message": "Missing required remote headers",
                "details": {"missing_headers": missing_headers},
            }

        try:
            initialize = self._http_json_rpc(url, headers, 1, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "tool-memory-mcp", "version": "0.1.0"}})
            self._http_json_rpc(url, headers, None, "notifications/initialized", {})
            tools_list = self._http_json_rpc(url, headers, 2, "tools/list", {})
        except RuntimeError as exc:
            return {"success": False, "message": str(exc), "details": {}}

        return {
            "success": True,
            "message": "Remote MCP responded to initialize and tools/list.",
            "details": {
                "initialize": initialize,
                "tools_list": tools_list,
            },
        }

    def _http_json_rpc(
        self,
        url: str,
        headers: dict[str, str],
        message_id: int | None,
        method: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if message_id is not None:
            payload["id"] = message_id
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, method="POST", data=body, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=20.0) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Remote MCP smoke test failed with HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Remote MCP smoke test failed: {exc.reason}") from exc

        if message_id is None:
            return {}
        parsed = json.loads(raw)
        if "error" in parsed:
            raise RuntimeError(f"Remote MCP error on {method}: {parsed['error']}")
        return parsed.get("result", {})

    def _smoke_test_stdio(self, launch_config: dict[str, Any], provided_env: dict[str, str]) -> dict[str, Any]:
        command = launch_config.get("command")
        if not isinstance(command, list) or not command:
            return {"success": False, "message": "Missing stdio command", "details": {}}

        env = os.environ.copy()
        env.update(provided_env)
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "tool-memory-mcp", "version": "0.1.0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        ]
        input_bytes = b"".join(self._frame_message(message) for message in messages)

        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = process.communicate(input=input_bytes, timeout=45.0)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
            return {
                "success": False,
                "message": "Timed out waiting for stdio MCP smoke test response.",
                "details": {"stderr": stderr.decode("utf-8", errors="replace")},
            }

        responses = self._parse_mcp_output(stdout)
        initialize = next((item for item in responses if item.get("id") == 1), None)
        tools_list = next((item for item in responses if item.get("id") == 2), None)
        if initialize is None or tools_list is None:
            return {
                "success": False,
                "message": "Did not receive initialize/tools/list responses from stdio MCP.",
                "details": {
                    "stdout": stdout.decode("utf-8", errors="replace"),
                    "stderr": stderr.decode("utf-8", errors="replace"),
                },
            }
        if "error" in initialize or "error" in tools_list:
            return {
                "success": False,
                "message": "stdio MCP returned an error during smoke test.",
                "details": {"initialize": initialize, "tools_list": tools_list},
            }
        return {
            "success": True,
            "message": "stdio MCP responded to initialize and tools/list.",
            "details": {
                "initialize": initialize.get("result", {}),
                "tools_list": tools_list.get("result", {}),
            },
        }

    def _frame_message(self, message: dict[str, Any]) -> bytes:
        payload = json.dumps(message).encode("utf-8")
        return f"Content-Length: {len(payload)}\r\n\r\n".encode("utf-8") + payload

    def _parse_mcp_output(self, data: bytes) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        remaining = data

        while remaining:
            stripped = remaining.lstrip()
            if stripped.startswith(b"Content-Length:"):
                header_end = stripped.find(b"\r\n\r\n")
                separator_len = 4
                if header_end == -1:
                    header_end = stripped.find(b"\n\n")
                    separator_len = 2
                if header_end == -1:
                    break
                header_blob = stripped[:header_end].decode("utf-8", errors="replace")
                content_length = None
                for line in header_blob.splitlines():
                    if ":" not in line:
                        continue
                    key, value = line.split(":", 1)
                    if key.strip().lower() == "content-length":
                        content_length = int(value.strip())
                        break
                if content_length is None:
                    break
                body_start = header_end + separator_len
                body_end = body_start + content_length
                body = stripped[body_start:body_end]
                try:
                    messages.append(json.loads(body.decode("utf-8")))
                except json.JSONDecodeError:
                    pass
                remaining = stripped[body_end:]
                continue

            newline = stripped.find(b"\n")
            if newline == -1:
                chunk = stripped
                remaining = b""
            else:
                chunk = stripped[:newline]
                remaining = stripped[newline + 1 :]
            try:
                messages.append(json.loads(chunk.decode("utf-8")))
            except json.JSONDecodeError:
                continue

        return messages
