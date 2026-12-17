#!/usr/bin/env python3
"""Muse AI - Cross-Platform Discord Rich Presence (macOS & Windows).

Publishes Muse's live activity to Discord while Muse is open on your Mac or
Windows PC, using strictly Muse-only detection (no false positives from Claude
Code, Antigravity, Codex, or other editors) and clearing presence as soon as
Muse closes.

Modes (static avatar when idle, animated GIFs when busy):
  idle     - stills/muse-avatar-idle.png               - Ready / Idle / Sleeping...
  working  - muse-avatar-working.gif                   - Working / Thinking...
  chatting - muse-avatar-working.gif                   - Responding...
  learning - muse-avatar-making-something.gif          - Making something / Learning
  waiting  - muse-avatar-waiting-for-subagents.gif     - Waiting for subagents
  approval - muse-avatar-connecting.gif                - Waiting for approval
  done     - muse-avatar-milestone-level-up.gif        - Finished! (35s hold)

Personal customization lives outside git in ~/.muse-rpc.json (client_id,
bot_name, timezone, chat_label, private_label, idle_static, small_image,
images, clear_when_idle).
"""
from __future__ import annotations

from datetime import datetime
import json
import os
import pathlib
import plistlib
import sys
import time
import urllib.request
from typing import Any, Dict, Optional, Tuple

from muse_activity import (
    MuseActivityTracker,
    STATE_DIR,
    STATUS_FILE,
    find_muse_paths,
    get_idle_seconds,
    is_muse_running,
    live_activity,
    manual_override,
)

CONFIG_FILE = pathlib.Path(
    os.environ.get("MUSE_RPC_CONFIG", "")
    or (pathlib.Path.home() / ".muse-rpc.json")
).expanduser()
BOT_NAME_FILE = pathlib.Path.home() / ".muse-bot-name"
APP_NAME_FILE = pathlib.Path.home() / ".muse-app-name"
TIMEZONE_FILE = pathlib.Path.home() / ".muse-timezone"
LOG_FILE = pathlib.Path(
    os.environ.get("MUSE_RPC_LOG", "")
    or (STATE_DIR / "rpc.log")
).expanduser()

CHECK_INTERVAL = 5          # seconds between checks
KEEPALIVE_SECONDS = 120     # re-verify Discord IPC connection every 2 minutes
DEFAULT_IDLE_MINUTES = 15   # 15 min AFK while Muse is idle -> "Idling..."
DEFAULT_SLEEP_MINUTES = 30  # 30 min AFK while Muse is idle -> "Sleeping..."

DEFAULT_CLIENT_ID = "1575569727256793160"  # Shared public "Muse AI" Discord RPC app
REPO_RAW_BASE = "https://raw.githubusercontent.com/kitzure/muse_discord_rpc/main"
ASSET_BASE = f"{REPO_RAW_BASE}/assets/avatar/activities"
DEFAULT_SMALL_IMAGE = f"{REPO_RAW_BASE}/muse-logo.png"

IANA_TZ_SHORT = {
    "Asia/Hong_Kong": "HKT",
    "Asia/Tokyo": "JST",
    "Asia/Seoul": "KST",
    "Asia/Singapore": "SGT",
    "Asia/Shanghai": "CST",
    "Asia/Taipei": "CST",
    "Europe/London": "GMT",
    "UTC": "UTC",
}

WINDOWS_TZ_SHORT = {
    "China Standard Time": "CST",
    "Taipei Standard Time": "CST",
    "Hong Kong Standard Time": "HKT",
    "Singapore Standard Time": "SGT",
    "Tokyo Standard Time": "JST",
    "Korea Standard Time": "KST",
    "Pacific Standard Time": "PST",
    "Pacific Daylight Time": "PDT",
    "Eastern Standard Time": "EST",
    "Eastern Daylight Time": "EDT",
    "Central Standard Time": "CST",
    "Central Daylight Time": "CDT",
    "Mountain Standard Time": "MST",
    "Mountain Daylight Time": "MDT",
    "GMT Standard Time": "GMT",
    "Greenwich Standard Time": "GMT",
}


def log(msg: str) -> None:
    """pythonw.exe-safe logger: writes to stdout when valid, else to rpc.log."""
    stream = getattr(sys, "stdout", None)
    wrote_stdout = False
    if stream is not None:
        try:
            stream.write(msg + "\n")
            stream.flush()
            wrote_stdout = True
        except Exception:
            wrote_stdout = False
    if not wrote_stdout or sys.executable.lower().endswith("pythonw.exe"):
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(LOG_FILE, "a", encoding="utf-8") as handle:
                handle.write(f"[{ts}] {msg}\n")
        except Exception:
            pass


def load_user_config() -> Dict[str, Any]:
    """Load optional ~/.muse-rpc.json configuration."""
    try:
        if CONFIG_FILE.is_file():
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                return raw
    except Exception as exc:
        log(f"Warning: could not parse {CONFIG_FILE}: {exc}")
    return {}


def _cached_text(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except Exception:
        return ""


def resolve_afk_thresholds(config: Dict[str, Any]) -> Tuple[float, float]:
    """Return (idle_after_seconds, sleep_after_seconds) from config or 15m/30m defaults."""
    try:
        idle_m = float(config.get("idle_minutes", DEFAULT_IDLE_MINUTES))
    except (TypeError, ValueError):
        idle_m = float(DEFAULT_IDLE_MINUTES)
    try:
        sleep_m = float(config.get("sleep_minutes", DEFAULT_SLEEP_MINUTES))
    except (TypeError, ValueError):
        sleep_m = float(DEFAULT_SLEEP_MINUTES)
    idle_s = max(60.0, idle_m * 60.0)
    sleep_s = max(idle_s + 60.0, sleep_m * 60.0)
    return (idle_s, sleep_s)


def resolve_show_bot_step(config: Dict[str, Any], chat_label_mode: str) -> bool:
    """Whether to display live bot tool/action steps (e.g. 'Checking updated script').

    Defaults to True when chat_label is 'title', and False in 'private' or 'off'
    modes so private work never leaks step details unless explicitly enabled.
    """
    if "show_bot_step" in config:
        return bool(config.get("show_bot_step"))
    return chat_label_mode == "title"


def resolve_chat_label_mode(config: Dict[str, Any]) -> str:
    """Resolve side-chat display policy: 'title', 'private', or 'off'."""
    raw: Any = os.environ.get("MUSE_RPC_CHAT_LABEL", "").strip()
    if not raw:
        raw = config.get("chat_label", config.get("side_chat_mode", "off"))
    if raw is True:
        return "title"
    if raw is False or raw is None:
        return "off"
    val = str(raw).strip().lower()
    if val in ("title", "exact", "name", "on", "true"):
        return "title"
    if val in ("private", "generic", "redacted", "hidden"):
        return "private"
    return "off"


def apply_chat_label_policy(
    mode: str,
    task: str,
    details_override: str,
    state_override: str,
    chat_kind: str,
    chat_title: str,
    chat_label_mode: str,
    config: Dict[str, Any],
) -> Tuple[str, str, str]:
    """Derive (task, details_override, state_override) according to chat_label policy.

    Manual tasks and explicit details_override always win untouched.
    """
    if task or details_override or mode == "idle" or chat_label_mode == "off" or not chat_kind:
        return (task, details_override, state_override)

    if chat_label_mode == "title":
        if chat_kind == "side":
            if chat_title:
                return (chat_title, details_override, state_override)
            return apply_chat_label_policy(
                mode, task, details_override, state_override, "side", "", "private", config
            )
        if chat_kind == "channel":
            label = chat_title or "Channel"
            if mode in ("working", "waiting", "approval") or (
                mode == "learning" and state_override == "Making something"
            ):
                return ("", f"Working in {label}", state_override)
            if mode == "chatting":
                return ("", f"Chatting in {label}", state_override)
            if mode == "done":
                return ("", f"Finished in {label}", state_override)
        return (task, details_override, state_override)

    # chat_label_mode == "private": never expose chat_title
    custom_side = str(config.get("private_label") or "").strip()
    private_labels = config.get("private_labels") if isinstance(config.get("private_labels"), dict) else {}
    default_map = {
        "side": custom_side or "Side chat",
        "main": "Main chat",
        "channel": "Channel",
    }
    label = str(private_labels.get(chat_kind) or default_map.get(chat_kind, "Side chat")).strip()
    prep = "on" if (chat_kind == "side" and custom_side and custom_side.lower() != "side chat") else "in"

    if mode in ("working", "waiting", "approval") or (
        mode == "learning" and state_override == "Making something"
    ):
        return ("", f"Working {prep} {label}", state_override)
    if mode == "chatting":
        return ("", f"Chatting in {label}", state_override)
    if mode == "done":
        done_prefix = "Finished:" if prep == "on" else "Finished in"
        return ("", f"{done_prefix} {label}", state_override)
    return (task, details_override, state_override)


def build_modes(config: Dict[str, Any]) -> Tuple[Dict[str, Dict[str, str]], str]:
    """Construct mode definitions and small badge URL with ~/.muse-rpc.json overrides."""
    idle_static = bool(config.get("idle_static", True))
    default_idle_img = (
        f"{ASSET_BASE}/stills/muse-avatar-idle.png"
        if idle_static
        else f"{ASSET_BASE}/muse-avatar-idle.gif"
    )
    modes: Dict[str, Dict[str, str]] = {
        "idle": {
            "image": default_idle_img,
            "details": "Chatting with Muse AI",
            "state": "Ready",
            "large_text": "Muse - Ready",
        },
        "working": {
            "image": f"{ASSET_BASE}/muse-avatar-working.gif",
            "details": "Working with Muse AI",
            "state": "Working",
            "large_text": "Muse - Working",
        },
        "learning": {
            "image": f"{ASSET_BASE}/muse-avatar-making-something.gif",
            "details": "Learning new skills",
            "state": "Getting new skills",
            "large_text": "Muse - Learning",
        },
        "chatting": {
            "image": f"{ASSET_BASE}/muse-avatar-working.gif",
            "details": "Chatting with Muse AI",
            "state": "Responding...",
            "large_text": "Muse - Chatting",
        },
        "waiting": {
            "image": f"{ASSET_BASE}/muse-avatar-waiting-for-subagents.gif",
            "details": "Working with Muse AI",
            "state": "Waiting for subagents",
            "large_text": "Muse - Waiting for subagents",
        },
        "approval": {
            "image": f"{ASSET_BASE}/muse-avatar-connecting.gif",
            "details": "Chatting with Muse AI",
            "state": "Waiting for approval",
            "large_text": "Muse - Waiting for approval",
        },
        "done": {
            "image": f"{ASSET_BASE}/muse-avatar-milestone-level-up.gif",
            "details": "Finished!",
            "state": "Done",
            "large_text": "Muse - Done!",
        },
    }
    images_cfg = config.get("images")
    if isinstance(images_cfg, dict):
        for m_name, url in images_cfg.items():
            if m_name in modes and isinstance(url, str) and url.strip():
                modes[m_name]["image"] = url.strip()
    small_img = str(config.get("small_image") or "").strip() or DEFAULT_SMALL_IMAGE
    return modes, small_img


def resolve_client_id(config: Dict[str, Any]) -> str:
    env_id = os.environ.get("DISCORD_MUSE_CLIENT_ID", "").strip()
    if env_id and env_id != "YOUR_APPLICATION_ID_HERE":
        return env_id
    cfg_id = str(config.get("client_id") or "").strip()
    if cfg_id and cfg_id != "YOUR_APPLICATION_ID_HERE":
        return cfg_id
    return DEFAULT_CLIENT_ID


def resolve_timezone(config: Dict[str, Any]) -> str:
    """Return a clean timezone label (e.g. HKT), never raw numeric UTC+0800."""
    for candidate in (
        os.environ.get("MUSE_RPC_TIMEZONE", "").strip(),
        str(config.get("timezone") or "").strip(),
        _cached_text(TIMEZONE_FILE),
    ):
        if candidate:
            return candidate

    try:
        if os.path.islink("/etc/localtime"):
            target = os.readlink("/etc/localtime")
            if "zoneinfo/" in target:
                iana = target.split("zoneinfo/", 1)[1]
                if iana in IANA_TZ_SHORT:
                    return IANA_TZ_SHORT[iana]
    except Exception:
        pass

    tz = (datetime.now().astimezone().tzname() or time.strftime("%Z") or "").strip()
    if tz in WINDOWS_TZ_SHORT:
        return WINDOWS_TZ_SHORT[tz]
    if tz and not any(tz.startswith(p) for p in ("+", "-", "UTC+", "UTC-", "GMT+", "GMT-")):
        if len(tz) > 6 and " " in tz:
            initials = "".join(w[0] for w in tz.split() if w and w[0].isalpha()).upper()
            if 2 <= len(initials) <= 5:
                return initials
        return tz

    try:
        if os.path.islink("/etc/localtime"):
            target = os.readlink("/etc/localtime")
            if "zoneinfo/" in target:
                city = target.split("/")[-1].replace("_", " ")
                if city:
                    return city
    except Exception:
        pass
    return "Local"


def fetch_app_name(client_id: str) -> str:
    """Fetch and cache the Discord application name."""
    cached = _cached_text(APP_NAME_FILE)
    if cached:
        return cached
    if not client_id or client_id == "YOUR_APPLICATION_ID_HERE":
        return "Muse AI"
    try:
        url = f"https://discord.com/api/v10/applications/{client_id}/rpc"
        with urllib.request.urlopen(url, timeout=6) as response:
            data = json.loads(response.read())
        name = (data.get("name") or "").strip()
        if name:
            try:
                APP_NAME_FILE.write_text(name, encoding="utf-8")
            except Exception:
                pass
            return name
    except Exception:
        pass
    return "Muse AI"


def fetch_persona_name() -> str:
    """Read user's configured Muse persona name from macOS plist or avatar-manifest.json."""
    paths = find_muse_paths()
    prefs = paths.get("run_prefs")
    if prefs and prefs.is_file():
        try:
            with open(prefs, "rb") as handle:
                cache = plistlib.load(handle).get("hatch_identity_cache")
            if isinstance(cache, bytes):
                cache = cache.decode("utf-8", "ignore")
            if isinstance(cache, str) and cache.strip():
                for entry in json.loads(cache).values():
                    name = ((entry or {}).get("name") or "").strip()
                    if name:
                        return name
        except Exception:
            pass

    manifest = paths.get("avatar_manifest")
    if manifest and manifest.is_file():
        try:
            raw = json.loads(manifest.read_text(encoding="utf-8-sig"))
            payload = raw.get("payload") if isinstance(raw, dict) else None
            if isinstance(payload, dict):
                name = str(payload.get("name") or "").strip()
                if name:
                    return name
        except Exception:
            pass
    return ""


def fetch_bot_name(client_id: str, config: Dict[str, Any]) -> str:
    """Resolve card persona name: config -> ~/.muse-bot-name -> Muse persona -> Discord app."""
    cfg_name = str(config.get("bot_name") or "").strip()
    if cfg_name:
        return cfg_name
    override = _cached_text(BOT_NAME_FILE)
    if override:
        return override
    persona = fetch_persona_name()
    if persona:
        return persona
    if client_id and client_id != "YOUR_APPLICATION_ID_HERE":
        try:
            url = f"https://discord.com/api/v10/applications/{client_id}/rpc"
            with urllib.request.urlopen(url, timeout=6) as response:
                data = json.loads(response.read())
            bot = data.get("bot") or {}
            name = (
                bot.get("global_name")
                or bot.get("username")
                or data.get("name")
                or ""
            ).strip()
            if name:
                return name
        except Exception:
            pass
    return fetch_app_name(client_id)


def read_status(
    modes: Dict[str, Dict[str, str]],
    tracker: Optional[MuseActivityTracker] = None,
    now: Optional[float] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str, str, str, Optional[Dict[str, Any]]]:
    """Return (mode, task, details_override, state_override, tracker_snapshot).

    Preserves safe local state from Muse-only detection and set_activity.py
    while stripping untrusted free-form text from remote.json, and applies
    chat_label policy ('title', 'private', 'off') when no manual task is set.
    """
    now_ts = now if now is not None else time.time()
    cfg = config or {}
    chat_label_mode = resolve_chat_label_mode(cfg)
    show_step = resolve_show_bot_step(cfg, chat_label_mode)
    include_ui = (chat_label_mode != "off") or show_step

    status_data: Optional[Dict[str, Any]] = None
    if STATUS_FILE.is_file():
        try:
            parsed = json.loads(STATUS_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(parsed, dict):
                status_data = parsed
        except Exception:
            status_data = None

    snap = tracker.poll(now_ts, include_chat_ui=include_ui) if tracker is not None else None

    if status_data and manual_override(status_data, now=now_ts):
        mode = str(status_data.get("mode", "idle")).lower()
        if mode not in modes:
            mode = "idle"
        task = str(status_data.get("task", "") or "")
        is_remote = bool(status_data.get("remote"))
        details_o = "" if is_remote else str(status_data.get("details", "") or "")
        state_o = "" if is_remote else str(status_data.get("state", "") or "")
        explicit = live_activity(now_ts)
        if explicit and not is_remote:
            state_o = explicit.get("state", state_o)
            details_o = explicit.get("details", details_o)
        return (mode, task, details_o, state_o, snap)

    if status_data and status_data.get("source") == "auto":
        try:
            age = now_ts - float(status_data.get("updated", 0))
        except (TypeError, ValueError):
            age = 9999.0
        auto_mode = str(status_data.get("mode", "idle")).lower()
        fresh_limit = 35.0 if auto_mode == "done" else 8.0
        if 0 <= age <= fresh_limit and auto_mode in modes:
            if snap is None or (snap["mode"] == "idle" and auto_mode == "done"):
                is_remote = bool(status_data.get("remote"))
                return (
                    auto_mode,
                    str(status_data.get("task", "") or ""),
                    "" if is_remote else str(status_data.get("details", "") or ""),
                    "" if is_remote else str(status_data.get("state", "") or ""),
                    snap,
                )

    if snap is not None:
        mode = str(snap.get("mode", "idle")).lower()
        if mode not in modes:
            mode = "idle"
        is_remote = bool(snap.get("remote"))
        task = str(snap.get("task", "") or "")
        details_o = "" if is_remote else str(snap.get("details", "") or "")
        state_o = "" if is_remote else str(snap.get("state", "") or "")
        if not is_remote:
            has_explicit_activity = bool(live_activity(now_ts).get("state"))
            bot_step = str(snap.get("bot_step") or "").strip()
            if (
                show_step
                and bot_step
                and not has_explicit_activity
                and mode in ("working", "waiting", "learning", "chatting")
            ):
                state_o = bot_step
            task, details_o, state_o = apply_chat_label_policy(
                mode,
                task,
                details_o,
                state_o,
                str(snap.get("chat_kind") or ""),
                str(snap.get("chat_title") or ""),
                chat_label_mode,
                cfg,
            )
        return (mode, task, details_o, state_o, snap)

    if status_data:
        mode = str(status_data.get("mode", "idle")).lower()
        if mode not in modes:
            mode = "idle"
        is_remote = bool(status_data.get("remote"))
        return (
            mode,
            str(status_data.get("task", "") or ""),
            "" if is_remote else str(status_data.get("details", "") or ""),
            "" if is_remote else str(status_data.get("state", "") or ""),
            snap,
        )
    return ("idle", "", "", "", snap)


def build_presence(
    mode: str,
    task: str,
    details_override: str,
    state_override: str,
    modes: Dict[str, Dict[str, str]],
    small_image: str,
    bot_name: str,
    auto_idle: Optional[str] = None,
) -> Tuple[str, str, str, str, str]:
    """Build (details, state, large_image, large_text, small_image) for a mode."""
    cfg = dict(modes[mode])
    if mode == "idle":
        if auto_idle == "sleeping":
            cfg["state"] = "Sleeping..."
            cfg["large_text"] = "Muse - Sleeping"
        elif auto_idle == "idle":
            cfg["state"] = "Idling..."
            cfg["large_text"] = "Muse - Idling"
        else:
            cfg["state"] = "Ready"
            cfg["large_text"] = "Muse - Ready"

    if details_override:
        details = details_override
    elif task and mode in ("working", "waiting", "approval"):
        details = f"Working on {task}"
    elif task and mode == "chatting":
        details = f"Chatting in {task}"
    elif task and mode == "learning" and state_override == "Making something":
        details = f"Working on {task}"
    elif task and mode == "learning":
        details = f"Learning: {task}"
    elif mode == "learning" and state_override == "Making something":
        details = f"Working with {bot_name}"
    elif task and mode == "done":
        details = f"Finished: {task}"
    else:
        details = cfg["details"].replace("Muse AI", bot_name)

    state = state_override or cfg["state"]
    if task and mode == "working" and not state_override:
        state = "Working"

    large_text = (cfg.get("large_text") or "").replace("Muse", bot_name)
    return (details[:128], state[:128], cfg["image"], large_text[:128], small_image)


def format_display_state(
    mode: str,
    state: str,
    state_override: str,
    start_time: Optional[int],
    tz_label: str,
) -> str:
    if mode in ("idle", "chatting") or not start_time:
        return state[:128]
    since_hm = time.strftime("%H:%M", time.localtime(start_time))
    if mode == "working":
        if state_override:
            return f"{state_override} - since {since_hm} {tz_label}"[:128]
        return f"Since {since_hm} {tz_label}"[:128]
    return f"{state} - since {since_hm} {tz_label}"[:128]


def should_reset_timer(
    prev_phase: Optional[str],
    prev_label: str,
    prev_idle_tier: Optional[str],
    new_phase: str,
    new_label: str,
    new_idle_tier: Optional[str],
) -> bool:
    """Keep elapsed start_time steady across busy sub-states on the same task/chat."""
    if prev_phase is None or new_phase != prev_phase:
        return True
    if new_phase == "idle":
        return new_idle_tier != prev_idle_tier
    if new_phase == "busy":
        # Switching from one named task/chat to a different named task/chat resets timer;
        # discovering the chat name mid-run ("" -> "Google Vids") preserves start_time.
        if prev_label and new_label and prev_label != new_label:
            return True
    return False


def connect_rpc(Presence: Any, client_id: str) -> Any:
    """Connect to Discord desktop IPC, trying pipes 0-9 explicitly."""
    last_err: Optional[Exception] = None
    for pipe in range(10):
        rpc = None
        try:
            rpc = Presence(client_id, pipe=pipe)
            rpc.connect()
            log(f"Connected to Discord on pipe {pipe}.")
            return rpc
        except Exception as exc:
            last_err = exc
            if rpc is not None:
                try:
                    rpc.close()
                except Exception:
                    pass
            continue
    raise last_err if last_err else RuntimeError("Discord not found")


def run_once_diagnostics() -> int:
    config = load_user_config()
    modes, small_image = build_modes(config)
    client_id = resolve_client_id(config)
    tz_label = resolve_timezone(config)
    chat_label_mode = resolve_chat_label_mode(config)
    bot_name = fetch_bot_name(client_id, config)
    tracker = MuseActivityTracker()
    now = time.time()
    mode, task, details_o, state_o, snap = read_status(
        modes, tracker=tracker, now=now, config=config
    )
    assert snap is not None
    if chat_label_mode == "private":
        snap = dict(snap)
        if snap.get("chat_title"):
            snap["chat_title"] = "<redacted:private>"
        if not resolve_show_bot_step(config, chat_label_mode) and snap.get("bot_step"):
            snap["bot_step"] = "<redacted:private>"
    idle_s = snap.get("idle_seconds")
    idle_after_s, sleep_after_s = resolve_afk_thresholds(config)
    auto_idle = None
    if mode == "idle" and idle_s is not None:
        if idle_s >= sleep_after_s:
            auto_idle = "sleeping"
        elif idle_s >= idle_after_s:
            auto_idle = "idle"
    details, state, image, large_text, small_img = build_presence(
        mode, task, details_o, state_o, modes, small_image, bot_name, auto_idle=auto_idle
    )
    display_state = format_display_state(mode, state, state_o, int(now), tz_label)
    out = {
        "running": snap["running"],
        "pids": snap["pids"],
        "client_id_configured": bool(client_id and client_id != "YOUR_APPLICATION_ID_HERE"),
        "using_default_client_id": client_id == DEFAULT_CLIENT_ID,
        "config_file": str(CONFIG_FILE) if CONFIG_FILE.is_file() else None,
        "bot_name": bot_name,
        "timezone": tz_label,
        "chat_label": chat_label_mode,
        "mode": mode,
        "task": task,
        "auto_idle": auto_idle,
        "details": details,
        "state": display_state,
        "large_image": image,
        "large_text": large_text,
        "small_image": small_img,
        "tracker": snap,
    }
    log(json.dumps(out, indent=2))
    return 0


def run_test_mode(test_mode: str, duration_sec: int, test_task: str = "") -> int:
    config = load_user_config()
    modes, small_image = build_modes(config)
    if test_mode not in modes:
        log(f"ERROR: Unknown mode {test_mode!r}. Valid modes: {', '.join(modes)}")
        return 1
    client_id = resolve_client_id(config)
    if not client_id or client_id == "YOUR_APPLICATION_ID_HERE":
        log("ERROR: Configure client_id in ~/.muse-rpc.json or DISCORD_MUSE_CLIENT_ID.")
        return 1
    try:
        from pypresence import Presence  # type: ignore
    except ImportError:
        log("ERROR: pypresence not installed. Run: pip3 install pypresence psutil")
        return 1

    bot_name = fetch_bot_name(client_id, config)
    tz_label = resolve_timezone(config)
    start_ts = int(time.time())
    details, state, image, large_text, small_img = build_presence(
        test_mode, test_task, "", "", modes, small_image, bot_name, auto_idle=None
    )
    display_state = format_display_state(test_mode, state, "", start_ts, tz_label)
    rpc = connect_rpc(Presence, client_id)
    try:
        resp = rpc.update(
            details=details,
            state=display_state,
            start=start_ts,
            large_image=image,
            large_text=large_text,
            small_image=small_img,
            small_text="Muse",
        )
        log(f"Test Status ({duration_sec}s): {test_mode} | {details} | {display_state} | {image}")
        log(f"Discord IPC response: {resp!r}")
        time.sleep(max(1, duration_sec))
    finally:
        try:
            rpc.clear()
            rpc.close()
            log("Test finished - presence cleared.")
        except Exception:
            pass
    return 0


def main() -> None:
    args = sys.argv[1:]
    if "--once" in args:
        sys.exit(run_once_diagnostics())
    if "--test-mode" in args:
        idx = args.index("--test-mode")
        if idx + 1 >= len(args):
            log("Usage: python3 muse_rpc.py --test-mode <mode> [seconds] [task]")
            sys.exit(1)
        t_mode = args[idx + 1].strip().lower()
        t_sec = int(args[idx + 2]) if idx + 2 < len(args) else 15
        t_task = " ".join(args[idx + 3:]).strip() if idx + 3 < len(args) else ""
        sys.exit(run_test_mode(t_mode, t_sec, t_task))

    config = load_user_config()
    client_id = resolve_client_id(config)
    if not client_id or client_id == "YOUR_APPLICATION_ID_HERE":
        log("ERROR: Set client_id in ~/.muse-rpc.json or DISCORD_MUSE_CLIENT_ID env var.")
        sys.exit(1)

    try:
        from pypresence import DiscordNotFound, Presence  # type: ignore
    except ImportError:
        log("ERROR: pypresence not installed. Run: pip3 install pypresence psutil")
        sys.exit(1)

    tracker = MuseActivityTracker()
    rpc: Any = None
    connected = False
    cleared = False
    warned_ax = False
    start_time: Optional[int] = None
    last_timer_phase: Optional[str] = None
    last_timer_label = ""
    last_timer_idle: Optional[str] = None
    last_payload_key: Optional[Tuple[str, str, Optional[int], str, str, str]] = None
    last_update_at = 0.0
    bot_name_cached = fetch_bot_name(client_id, config)
    bot_name_at = time.time()

    chat_label_init = resolve_chat_label_mode(config)
    log(
        f"Muse Discord RPC v5 watching... (Muse-only, chat_label={chat_label_init}, "
        f"checks every {CHECK_INTERVAL}s)"
    )
    log("Modes: idle / working / chatting / learning / waiting / approval / done")

    while True:
        now = time.time()
        try:
            cfg_mtime = CONFIG_FILE.stat().st_mtime if CONFIG_FILE.is_file() else 0.0
        except Exception:
            cfg_mtime = 0.0
        if now - bot_name_at >= 60 or cfg_mtime != getattr(main, "_cfg_mtime", -1.0):
            main._cfg_mtime = cfg_mtime  # type: ignore[attr-defined]
            config = load_user_config()
            bot_name_cached = fetch_bot_name(client_id, config)
            bot_name_at = now

        modes, small_image = build_modes(config)
        tz_label = resolve_timezone(config)
        chat_label_mode = resolve_chat_label_mode(config)
        clear_when_idle = bool(config.get("clear_when_idle", False))

        running = is_muse_running()

        if running and not connected:
            try:
                rpc = connect_rpc(Presence, client_id)
                connected = True
                last_payload_key = None
                log("Muse detected - connected to Discord.")
            except DiscordNotFound:
                log("Discord desktop app not found - retrying...")
                rpc = None
                connected = False
            except Exception as exc:
                log(f"Could not connect to Discord: {exc}. Retrying...")
                rpc = None
                connected = False

        if running and connected:
            mode, task, details_o, state_o, snap = read_status(
                modes, tracker=tracker, now=now, config=config
            )
            if (
                sys.platform == "darwin"
                and chat_label_mode != "off"
                and snap is not None
                and not snap.get("accessibility_trusted", True)
                and not warned_ax
            ):
                log(
                    "Note: Grant Accessibility to Python in System Settings -> Privacy & Security "
                    "-> Accessibility (or run: python3 muse_activity.py --request-accessibility) "
                    "so background side-chat detection can read Muse's active chat."
                )
                warned_ax = True

            idle_s = get_idle_seconds()
            idle_after_s, sleep_after_s = resolve_afk_thresholds(config)
            auto_idle: Optional[str] = None
            if mode == "idle" and idle_s is not None:
                if idle_s >= sleep_after_s:
                    auto_idle = "sleeping"
                elif idle_s >= idle_after_s:
                    auto_idle = "idle"

            if clear_when_idle and mode == "idle":
                if last_payload_key is not None:
                    try:
                        rpc.clear()
                        log("Muse idle (clear_when_idle=true) - presence cleared.")
                    except Exception as exc:
                        log(f"Clear failed: {exc}")
                        connected = False
                    last_payload_key = None
                    last_timer_phase = None
                    last_timer_label = ""
                    last_timer_idle = None
                    start_time = None
            else:
                timer_phase = "idle" if mode == "idle" else ("done" if mode == "done" else "busy")
                timer_label = (
                    str((snap or {}).get("chat_kind") or "")
                    if (not task and chat_label_mode == "private")
                    else task
                )
                idle_tier = auto_idle if mode == "idle" else None
                if start_time is None or should_reset_timer(
                    last_timer_phase,
                    last_timer_label,
                    last_timer_idle,
                    timer_phase,
                    timer_label,
                    idle_tier,
                ):
                    start_time = int(now)
                last_timer_phase = timer_phase
                if timer_label or timer_phase != "busy":
                    last_timer_label = timer_label
                last_timer_idle = idle_tier

                details, state, image, large_text, small_img = build_presence(
                    mode,
                    task,
                    details_o,
                    state_o,
                    modes,
                    small_image,
                    bot_name_cached,
                    auto_idle=auto_idle,
                )
                display_state = format_display_state(mode, state, state_o, start_time, tz_label)
                payload_key = (details, display_state, start_time, image, large_text, small_img)
                changed = payload_key != last_payload_key
                keepalive_due = (now - last_update_at) >= KEEPALIVE_SECONDS

                if changed or keepalive_due:
                    if changed:
                        log(f"Status: {mode} | {details} | {display_state} | {image}")
                    try:
                        rpc.update(
                            details=details,
                            state=display_state,
                            start=start_time,
                            large_image=image,
                            large_text=large_text,
                            small_image=small_img,
                            small_text="Muse",
                        )
                        last_payload_key = payload_key
                        last_update_at = now
                    except Exception as exc:
                        log(f"Update failed: {exc} - will reconnect next check.")
                        connected = False
                        last_payload_key = None
                        try:
                            rpc.close()
                        except Exception:
                            pass

        if not running:
            tracker.reset()
        if not running and (connected or not cleared):
            try:
                if not connected or rpc is None:
                    rpc = connect_rpc(Presence, client_id)
                try:
                    rpc.clear()
                except Exception:
                    # Stale IPC socket: reconnect once so Discord definitely clears the card
                    try:
                        rpc.close()
                    except Exception:
                        pass
                    rpc = connect_rpc(Presence, client_id)
                    rpc.clear()
                rpc.close()
                log("Muse closed - presence cleared.")
            except Exception as exc:
                log(f"Clear failed: {exc}")
            rpc = None
            connected = False
            start_time = None
            last_timer_phase = None
            last_timer_label = ""
            last_timer_idle = None
            last_payload_key = None
            cleared = True
        elif running:
            cleared = False

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("\nStopped.")
