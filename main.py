#!/usr/bin/env python3
"""Sandbox entrypoint for predicted-forex-week-01 (Northwind FX Macro).

The graded sandbox runs this program offline (python3.13 container, cwd=/,
env_secrets=false, no network) exactly twice and requires byte-identical
/output/PREDICTED.json. All the program does is copy the bind file from the
bot mount to the output mount, byte-for-byte, and sanity-check its shape.

The live trading bot is bot/live_bot.py and runs on the entrant's machine,
never inside this sandbox.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

OUTPUT_PATH = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")) / "PREDICTED.json"
MAX_BYTES = 16384
REQUIRED_KEYS = ("handle", "order", "receipt")


def candidate_sources() -> list[Path]:
    """Where the bind file may live, in priority order.

    The sandbox mounts the repo at /bot, but local sims run from any cwd,
    so also honour MAKEFUN_BOT_DIR, the current directory, and the path
    beside this script.
    """
    names: list[Path] = []
    env_dir = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    if env_dir:
        names.append(Path(env_dir) / "PREDICTED.json")
    names.append(Path("/bot/PREDICTED.json"))
    names.append(Path.cwd() / "PREDICTED.json")
    names.append(Path(__file__).resolve().parent / "PREDICTED.json")
    return names


def load_bind() -> bytes:
    tried: list[str] = []
    for path in candidate_sources():
        tried.append(str(path))
        if not path.is_file():
            continue
        blob = path.read_bytes()
        if len(blob) > MAX_BYTES:
            raise SystemExit(f"PREDICTED.json at {path} exceeds {MAX_BYTES} bytes")
        try:
            data = json.loads(blob.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SystemExit(f"PREDICTED.json at {path} is not valid UTF-8 JSON: {exc}")
        if not isinstance(data, dict):
            raise SystemExit(f"PREDICTED.json at {path} is not a JSON object")
        missing = [k for k in REQUIRED_KEYS if k not in data]
        if missing:
            raise SystemExit(f"PREDICTED.json at {path} is missing keys: {missing}")
        receipt = data["receipt"]
        if not isinstance(receipt, dict) or not receipt.get("signature"):
            raise SystemExit(f"PREDICTED.json at {path} receipt has no signature")
        return blob
    raise SystemExit("no PREDICTED.json found; tried: " + " | ".join(tried))


def main() -> int:
    blob = load_bind()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT_PATH.with_name(".PREDICTED.json.tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, OUTPUT_PATH)
    os.chmod(OUTPUT_PATH, 0o644)
    written = OUTPUT_PATH.read_bytes()
    if written != blob:
        raise SystemExit("output copy differs from source bytes")
    handle = json.loads(written.decode("utf-8")).get("handle")
    print(f"wrote {OUTPUT_PATH} ({len(written)} bytes) handle={handle}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
