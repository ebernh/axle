from __future__ import annotations

import json
import math
import subprocess
import urllib.error
import urllib.request
from typing import Any


def get_json_with_curl_fallback(
    *,
    url: str,
    headers: dict[str, str],
    timeout_seconds: float,
    error_label: str,
) -> dict[str, Any]:
    request = urllib.request.Request(url, method="GET", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{error_label} request failed with HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        try:
            return _get_json_via_curl(
                url=url,
                headers=headers,
                timeout_seconds=timeout_seconds,
                error_label=error_label,
            )
        except RuntimeError as curl_exc:
            raise RuntimeError(f"{error_label} request failed: {exc.reason}") from curl_exc


def _get_json_via_curl(
    *,
    url: str,
    headers: dict[str, str],
    timeout_seconds: float,
    error_label: str,
) -> dict[str, Any]:
    command = [
        "curl",
        "-sS",
        "--max-time",
        str(max(int(math.ceil(timeout_seconds)), 1)),
    ]
    for name, value in headers.items():
        command.extend(["-H", f"{name}: {value}"])
    command.append(url)
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        stderr = (completed.stderr or "").strip()
        raise RuntimeError(
            f"{error_label} request failed via curl (exit {completed.returncode}): {stderr or 'unknown error'}"
        )
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{error_label} request returned non-JSON output via curl."
        ) from exc
