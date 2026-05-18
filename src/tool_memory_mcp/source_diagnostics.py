from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from .pulse import PulseClient
from .smithery import SmitheryClient


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run direct diagnostics against Pulse and Smithery search APIs."
    )
    parser.add_argument(
        "--query",
        default="supabase",
        help="Query to send to both external search sources. Defaults to 'supabase'.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=10.0,
        help="Per-request timeout to use for both clients.",
    )
    return parser


def _run_probe(name: str, fn: Any) -> dict[str, Any]:
    started = time.time()
    try:
        payload = fn()
        elapsed = round(time.time() - started, 2)
        results = payload.get("servers", []) if isinstance(payload, dict) else []
        return {
            "source": name,
            "ok": True,
            "elapsed_seconds": elapsed,
            "result_count": len(results),
            "first_result": results[0] if results else None,
        }
    except Exception as exc:
        elapsed = round(time.time() - started, 2)
        return {
            "source": name,
            "ok": False,
            "elapsed_seconds": elapsed,
            "error": str(exc),
        }


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    query = args.query.strip()
    timeout = max(float(args.timeout_seconds), 1.0)

    pulse = PulseClient(timeout_seconds=timeout)
    pulse_result = _run_probe(
        "pulse",
        lambda: pulse.list_servers(query=query, count_per_page=3, offset=0),
    )

    try:
        smithery = SmitheryClient(timeout_seconds=timeout)
        smithery_result = _run_probe(
            "smithery",
            lambda: smithery.search_servers(query=query, page_size=3, page=1, top_k=10),
        )
    except Exception as exc:
        smithery_result = {
            "source": "smithery",
            "ok": False,
            "elapsed_seconds": 0.0,
            "error": str(exc),
        }

    print(
        json.dumps(
            {
                "query": query,
                "timeout_seconds": timeout,
                "results": [pulse_result, smithery_result],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
