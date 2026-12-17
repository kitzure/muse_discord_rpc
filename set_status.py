#!/usr/bin/env python3
"""Set Muse's Discord Rich Presence status manually (cross-platform).

Usage:
  python set_status.py idle
  python set_status.py working "SoundSense Round 4"
  python set_status.py learning "Kotlin coroutines"
  python set_status.py chatting "Design review"
  python set_status.py waiting "Parallel research"
  python set_status.py approval "Deploy check"
  python set_status.py done "SoundSense Round 4"

Atomically writes ~/muse-discord-rpc/status.json, overriding automatic
Muse-only detection until cleared with `set_status.py idle` or expired.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time

STATE_DIR = pathlib.Path(
    os.environ.get("MUSE_RPC_STATE_DIR", "")
    or (pathlib.Path.home() / "muse-discord-rpc")
).expanduser()
STATUS_FILE = STATE_DIR / "status.json"
MODES = ("idle", "working", "learning", "chatting", "waiting", "approval", "done")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1].lower() not in MODES:
        print(__doc__.strip())
        print(f"\nValid modes: {', '.join(MODES)}")
        sys.exit(1)

    mode = sys.argv[1].lower()
    task = " ".join(sys.argv[2:]).strip() if len(sys.argv) > 2 else ""
    payload = {
        "mode": mode,
        "task": task,
        "source": "manual",
        "updated": int(time.time()),
    }
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_FILE.with_name(f"{STATUS_FILE.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, STATUS_FILE)
    print(f"Status set: {mode} {task!r}")


if __name__ == "__main__":
    main()
