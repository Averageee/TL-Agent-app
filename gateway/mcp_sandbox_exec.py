"""Minimal executor used inside a transient command-MCP sandbox."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys


def main() -> int:
    try:
        separator = sys.argv.index("--")
    except ValueError:
        print("sandbox executor: missing -- separator", file=sys.stderr)
        return 2
    argv = sys.argv[separator + 1 :]
    if not argv:
        print("sandbox executor: missing command", file=sys.stderr)
        return 2

    env = {
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PATH": os.environ.get(
            "PATH",
            "/opt/hermes-node/bin:/opt/mcp-runtime/node_modules/.bin:/usr/local/bin:/usr/bin:/bin",
        ),
    }
    credentials_dir = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/run/credentials"))
    credential_path = credentials_dir / "mcp-env"
    if credential_path.is_file():
        try:
            loaded = json.loads(credential_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"sandbox executor: invalid environment credential: {exc}", file=sys.stderr)
            return 2
        if not isinstance(loaded, dict):
            print("sandbox executor: environment credential must be an object", file=sys.stderr)
            return 2
        for key, value in loaded.items():
            if isinstance(key, str) and isinstance(value, str):
                env[key] = value

    try:
        os.execvpe(argv[0], argv, env)
    except OSError as exc:
        print(f"sandbox executor: cannot start command: {exc}", file=sys.stderr)
        return 126


if __name__ == "__main__":
    raise SystemExit(main())
