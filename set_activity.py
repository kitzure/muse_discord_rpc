#!/usr/bin/env python3
"""Show a temporary live activity line on the Discord card (cross-platform).

Usage:
  python set_activity.py "Checking 42 listings..."        # 120s default
  python set_activity.py "Fixing the parser" 300          # 5 minutes
  python set_activity.py clear

Atomically writes ~/muse-discord-rpc/activity.json, replacing the card's
second line until it expires or is cleared, while keeping the mode automatic.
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
ACTIVITY_FILE = STATE_DIR / "activity.json"


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__.strip())
        sys.exit(1)

    if sys.argv[1].lower() == "clear":
        try:
            ACTIVITY_FILE.unlink()
        except FileNotFoundError:
            pass
        print("activity cleared")
        return

    text = sys.argv[1]
    ttl = int(sys.argv[2]) if len(sys.argv) > 2 else 120
    payload = {
        "state": text,
        "ttl": ttl,
        "updated": int(time.time()),
    }
    ACTIVITY_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACTIVITY_FILE.with_name(f"{ACTIVITY_FILE.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, ACTIVITY_FILE)
    print(f"activity: {text} for {ttl} s")


if __name__ == "__main__":
    main()
