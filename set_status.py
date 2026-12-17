#!/usr/bin/env python3
"""Set Muse's Discord Rich Presence status or side-chat label mode (cross-platform).

Usage:
  python set_status.py idle
  python set_status.py working "SoundSense Round 4"
  python set_status.py learning "Kotlin coroutines"
  python set_status.py chatting "Design review"
  python set_status.py waiting "Parallel research"
  python set_status.py approval "Deploy check"
  python set_status.py done "SoundSense Round 4"

Side-chat label privacy toggle (updates ~/.muse-rpc.json live):
  python set_status.py label title                 # e.g. "Working on Google Vids"
  python set_status.py label private               # e.g. "Working in Side chat"
  python set_status.py label private "Secret task" # e.g. "Working on Secret task"
  python set_status.py label off                   # e.g. "Working with Muse AI"
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time
from typing import Any, Dict, List, Optional

STATE_DIR = pathlib.Path(
    os.environ.get("MUSE_RPC_STATE_DIR", "")
    or (pathlib.Path.home() / "muse-discord-rpc")
).expanduser()
STATUS_FILE = STATE_DIR / "status.json"
CONFIG_FILE = pathlib.Path(
    os.environ.get("MUSE_RPC_CONFIG", "")
    or (pathlib.Path.home() / ".muse-rpc.json")
).expanduser()
MODES = ("idle", "working", "learning", "chatting", "waiting", "approval", "done")
LABEL_MODES = ("title", "private", "off")


def _atomic_write(path: pathlib.Path, data: Dict[str, Any], indent: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=indent), encoding="utf-8")
    os.replace(tmp, path)


def _set_chat_label(args: List[str]) -> None:
    if not args or args[0].lower() not in LABEL_MODES:
        print(f"Usage: python set_status.py label <{'|'.join(LABEL_MODES)}> [custom_private_label]")
        sys.exit(1)
    label_mode = args[0].lower()
    custom_private = " ".join(args[1:]).strip() if len(args) > 1 else ""
    cfg: Dict[str, Any] = {}
    if CONFIG_FILE.is_file():
        try:
            parsed = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(parsed, dict):
                cfg = parsed
        except Exception:
            cfg = {}
    cfg["chat_label"] = label_mode
    if custom_private:
        cfg["private_label"] = custom_private
    _atomic_write(CONFIG_FILE, cfg, indent=2)
    extra = f" (private_label={custom_private!r})" if custom_private else ""
    print(f"Chat label mode set: {label_mode}{extra} in {CONFIG_FILE}")


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1].lower() == "label":
        _set_chat_label(sys.argv[2:])
        return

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
    _atomic_write(STATUS_FILE, payload)
    print(f"Status set: {mode} {task!r}")


if __name__ == "__main__":
    main()
