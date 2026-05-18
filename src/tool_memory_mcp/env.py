from __future__ import annotations

import os
from pathlib import Path


def load_local_env() -> dict[str, str]:
    env_path = Path.cwd() / ".env.local"
    if not env_path.exists():
        return {}

    loaded: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            loaded[key] = value
    return loaded


def get_env_var(name: str) -> str | None:
    local_env = load_local_env()
    return os.environ.get(name) or local_env.get(name)
