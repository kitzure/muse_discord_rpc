#!/usr/bin/env python3
"""Cross-platform Muse-only activity tracker for macOS and Windows.

Drives Discord Rich Presence exclusively from Muse's own native state, logs,
and optional window accessibility metadata (never from global file scans or
unrelated terminal/editor processes, so Claude Code, Antigravity, Codex, Xcode,
and VS Code never trigger false positives).

Native signals inspected:
  * Windows: LocalState\\run.json (context.agent_activity, voice_call, node_commands)
             LocalState\\logs\\debug.jsonl ([Chat] task_status & turn-finished events)
             Optional WebView2 UI Automation for active side-chat title / thread kind
  * macOS:   com.meta.endo NSUserDefaults / ~/Library/Preferences/com.meta.endo.plist
             (endo_previous_run_context.agent_activity, voice_call, node_commands, windows)
             Optional WKWebView AXUIElement read for active side-chat title / thread kind
             plus run.json / DebugLogs/*.jsonl when present
  * Both:    HatchEmbedDurableCache/chat-main-transcript.json (isTextStreaming)
             Manual overrides via set_status.py (status.json) & set_activity.py (activity.json)
"""
from __future__ import annotations

import ctypes
import ctypes.util
from datetime import datetime
import json
import os
import pathlib
import plistlib
import re
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

STATE_DIR = pathlib.Path(
    os.environ.get("MUSE_RPC_STATE_DIR", "")
    or (pathlib.Path.home() / "muse-discord-rpc")
).expanduser()
STATUS_FILE = STATE_DIR / "status.json"
ACTIVITY_FILE = STATE_DIR / "activity.json"
REMOTE_FILE = STATE_DIR / "remote.json"

POLL = 3
MANUAL_TTL = 1800
MANUAL_DONE_TTL = 60
DONE_WINDOW = 35
REPLY_FRESH = 10
PENDING_WINDOW_WITH_RUN = 15
PENDING_WINDOW_FALLBACK = 120
DEBUG_BUSY_FRESH = 90
CHAT_UI_CACHE_SECONDS = 4.0
WIN_CHAT_UI_CACHE_SECONDS = 8.0

VALID_MODES = ("idle", "working", "learning", "chatting", "waiting", "approval", "done")
BUSY_MODES = ("working", "learning", "chatting", "waiting", "approval")
IDLE_TOKENS = {"", "idle", "none", "null", "offline", "ready", "online"}
INACTIVE_TOKENS = {"", "none", "null", "false", "0", "[]", "{}", "idle", "ended", "disconnected"}
NAV_IGNORE_TITLES = {"side chats", "channels", "new side chat", "search", "side chat options"}
NON_CHAT_URL_PARTS = ("/feed", "/ideas", "/goals", "/library", "/settings")
GENERIC_BOT_STEPS = {
    "",
    "working",
    "is working",
    "thinking",
    "thinking...",
    "is thinking",
    "responding",
    "responding...",
    "is responding",
    "waiting for subagents",
    "is waiting for subagents",
    "waiting for approval",
    "needs approval",
    "making something",
    "is making something",
    "idle",
    "ready",
    "online",
    "connecting",
    "connected",
}

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _run_cmd(cmd: List[str], timeout: float = 5.0) -> str:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return res.stdout.strip()
    except Exception:
        return ""


def get_muse_pids() -> List[int]:
    """Return PIDs of running Muse main application processes."""
    pids: List[int] = []
    try:
        import psutil  # type: ignore

        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                pid = int(proc.info.get("pid") or 0)
                name = (proc.info.get("name") or "").strip()
                exe = (proc.info.get("exe") or "").strip()
            except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, TypeError):
                continue
            if not pid:
                continue
            low_name = name.lower()
            low_exe = exe.lower()
            if "crashpad" in low_name or "crashpad" in low_exe or "updater" in low_name:
                continue
            if sys.platform == "darwin":
                if name == "Muse" or "muse.app/contents/macos/muse" in low_exe:
                    pids.append(pid)
            elif sys.platform == "win32":
                if low_name in ("muse.root.exe", "muse.exe"):
                    pids.append(pid)
            else:
                if low_name in ("muse", "muse.root.exe", "muse.exe"):
                    pids.append(pid)
        return sorted(set(pids))
    except ImportError:
        pass

    if sys.platform == "darwin":
        out = _run_cmd(["ps", "-Ao", "pid=,comm="])
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            pid_s, comm = parts
            low = comm.lower()
            if "crashpad" in low or "updater" in low:
                continue
            if comm == "Muse" or low.endswith("/muse.app/contents/macos/muse"):
                try:
                    pids.append(int(pid_s))
                except ValueError:
                    continue
    elif sys.platform == "win32":
        for img in ("Muse.Root.exe", "Muse.exe"):
            out = _run_cmd(["tasklist", "/FI", f"IMAGENAME eq {img}", "/FO", "CSV", "/NH"])
            for line in out.splitlines():
                if img.lower() not in line.lower():
                    continue
                cols = [c.strip('"') for c in line.split('","')]
                if len(cols) >= 2:
                    try:
                        pids.append(int(cols[1]))
                    except ValueError:
                        continue
    return sorted(set(pids))


def is_muse_running() -> bool:
    """True when the Muse desktop app is currently running."""
    return bool(get_muse_pids())


def get_idle_seconds() -> Optional[float]:
    """Seconds since last keyboard/mouse input on macOS or Windows."""
    if sys.platform == "win32":
        try:
            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

            lii = LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                tick = ctypes.windll.kernel32.GetTickCount64() & 0xFFFFFFFF
                elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
                return max(0.0, elapsed_ms / 1000.0)
        except Exception:
            return None
        return None

    if sys.platform == "darwin":
        out = _run_cmd(["ioreg", "-c", "IOHIDSystem", "-d", "4"])
        match = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
        if match:
            return int(match.group(1)) / 1_000_000_000.0
    return None


idle_seconds = get_idle_seconds


def _first_existing(candidates: List[pathlib.Path]) -> Optional[pathlib.Path]:
    existing = [p for p in candidates if p.is_file()]
    if not existing:
        return None
    existing.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return existing[0]


def find_muse_paths() -> Dict[str, Optional[pathlib.Path]]:
    """Locate Muse's native run-state, debug log, and transcript files."""
    home = pathlib.Path.home()
    run_candidates: List[pathlib.Path] = []
    debug_candidates: List[pathlib.Path] = []
    transcript_candidates: List[pathlib.Path] = []
    avatar_manifest_candidates: List[pathlib.Path] = []
    run_prefs: Optional[pathlib.Path] = None

    if sys.platform == "win32":
        local_app = pathlib.Path(os.environ.get("LOCALAPPDATA", "") or (home / "AppData" / "Local"))
        roaming_app = pathlib.Path(os.environ.get("APPDATA", "") or (home / "AppData" / "Roaming"))
        roots: List[pathlib.Path] = []
        pkg_dir = local_app / "Packages"
        if pkg_dir.is_dir():
            for pkg in sorted(pkg_dir.glob("Facebook.Muse_*"), key=lambda p: p.stat().st_mtime, reverse=True):
                ls = pkg / "LocalState"
                if ls.is_dir():
                    roots.append(ls)
        for extra in (
            local_app / "Muse",
            local_app / "com.meta.endo",
            local_app / "Hatch",
            roaming_app / "Muse",
            roaming_app / "com.meta.endo",
        ):
            if extra.is_dir():
                roots.append(extra)
        for root in roots:
            run_candidates.append(root / "run.json")
            debug_candidates.extend([root / "logs" / "debug.jsonl", root / "debug.jsonl"])
            transcript_candidates.extend([
                root / "HatchEmbedDurableCache" / "chat-main-transcript.json",
                root / "Caches" / "HatchEmbedDurableCache" / "chat-main-transcript.json",
                root / "chat-main-transcript.json",
            ])
            avatar_manifest_candidates.extend([
                root / "HatchEmbedDurableCache" / "avatar-manifest.json",
                root / "avatar-manifest.json",
            ])
    else:
        lib = home / "Library"
        prefs = lib / "Preferences" / "com.meta.endo.plist"
        if prefs.is_file():
            run_prefs = prefs
        roots = [
            lib / "Application Support" / "com.meta.endo",
            lib / "Caches" / "com.meta.endo",
            lib / "Application Support" / "Muse",
            lib / "Caches" / "Muse",
            lib / "Application Support" / "Hatch",
            lib / "Caches" / "Hatch",
            lib / "Containers" / "com.meta.endo" / "Data" / "Library" / "Application Support" / "com.meta.endo",
            lib / "Containers" / "com.meta.endo" / "Data" / "Library" / "Caches" / "com.meta.endo",
        ]
        for root in roots:
            run_candidates.append(root / "run.json")
            debug_candidates.extend([root / "logs" / "debug.jsonl", root / "debug.jsonl"])
        for dbg_dir in (
            lib / "Caches" / "com.meta.endo" / "DebugLogs",
            lib / "Logs" / "com.meta.endo",
            lib / "Logs" / "Muse",
        ):
            if dbg_dir.is_dir():
                debug_candidates.append(dbg_dir / "debug.jsonl")
                debug_candidates.extend(sorted(dbg_dir.glob("*.jsonl")))
        transcript_candidates.extend([
            lib / "Caches" / "com.meta.endo" / "HatchEmbedDurableCache" / "chat-main-transcript.json",
            lib / "Containers" / "com.meta.endo" / "Data" / "Library" / "Caches" / "com.meta.endo" / "HatchEmbedDurableCache" / "chat-main-transcript.json",
        ])
        avatar_manifest_candidates.extend([
            lib / "Caches" / "com.meta.endo" / "HatchEmbedDurableCache" / "avatar-manifest.json",
            lib / "Containers" / "com.meta.endo" / "Data" / "Library" / "Caches" / "com.meta.endo" / "HatchEmbedDurableCache" / "avatar-manifest.json",
        ])

    return {
        "run_json": _first_existing(run_candidates),
        "run_prefs": run_prefs,
        "debug_log": _first_existing(debug_candidates),
        "transcript": _first_existing(transcript_candidates),
        "avatar_manifest": _first_existing(avatar_manifest_candidates),
    }


class _MacCFPrefsReader:
    """Zero-subprocess reader for com.meta.endo live NSUserDefaults via CoreFoundation."""

    K_UTF8 = 0x08000100

    def __init__(self) -> None:
        self._cf: Any = None
        self._app_id: Any = None
        self._failed = False

    def _ensure(self) -> bool:
        if self._cf is not None:
            return True
        if self._failed or sys.platform != "darwin":
            return False
        try:
            lib_path = ctypes.util.find_library("CoreFoundation")
            if not lib_path:
                self._failed = True
                return False
            cf = ctypes.cdll.LoadLibrary(lib_path)
            cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
            cf.CFStringCreateWithCString.restype = ctypes.c_void_p
            cf.CFPreferencesAppSynchronize.argtypes = [ctypes.c_void_p]
            cf.CFPreferencesAppSynchronize.restype = ctypes.c_bool
            cf.CFPreferencesCopyAppValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            cf.CFPreferencesCopyAppValue.restype = ctypes.c_void_p
            cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
            cf.CFStringGetCString.restype = ctypes.c_bool
            cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
            cf.CFGetTypeID.restype = ctypes.c_ulong
            cf.CFStringGetTypeID.argtypes = []
            cf.CFStringGetTypeID.restype = ctypes.c_ulong
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            self._app_id = cf.CFStringCreateWithCString(None, b"com.meta.endo", self.K_UTF8)
            self._cf = cf
            return True
        except Exception:
            self._failed = True
            return False

    def sync(self) -> None:
        if self._ensure():
            try:
                self._cf.CFPreferencesAppSynchronize(self._app_id)
            except Exception:
                pass

    def get_str(self, key: str) -> Optional[str]:
        if not self._ensure():
            return None
        cf = self._cf
        cf_key = cf.CFStringCreateWithCString(None, key.encode("utf-8"), self.K_UTF8)
        if not cf_key:
            return None
        val = None
        try:
            val = cf.CFPreferencesCopyAppValue(cf_key, self._app_id)
            if not val:
                return None
            if cf.CFGetTypeID(val) != cf.CFStringGetTypeID():
                return None
            buf = ctypes.create_string_buffer(512)
            if cf.CFStringGetCString(val, buf, 512, self.K_UTF8):
                return buf.value.decode("utf-8", "replace")
            return None
        except Exception:
            return None
        finally:
            if val:
                cf.CFRelease(val)
            cf.CFRelease(cf_key)


_MAC_PREFS = _MacCFPrefsReader()


def _clean_single_line(text: Optional[str]) -> str:
    if not text:
        return ""
    first = text.splitlines()[0]
    return " ".join(first.split())


def _clean_browser_banner_step(raw: Optional[str]) -> str:
    if not raw:
        return ""
    s = " ".join(raw.replace("\ufffc", " ").split()).strip()
    for prefix in ("Open browser task from banner:", "Stop task:"):
        if s.lower().startswith(prefix.lower()):
            s = s[len(prefix):].strip()
    if "·" in s:
        s = s.split("·", 1)[1].strip()
    elif s.lower().startswith("browser."):
        s = s[len("browser."):].strip()
    elif s.lower().startswith("browser:"):
        s = s[len("browser:"):].strip()
    s = s.rstrip(".").strip()
    if s.lower() in GENERIC_BOT_STEPS or s.lower() == "browser":
        return ""
    return s[:96]


def clean_bot_step(
    pill_raw: Optional[str],
    banner_raw: Optional[str] = None,
    ignore_name: Optional[str] = None,
) -> str:
    """Extract a concrete live bot action (e.g. 'Checking updated script') from UI text."""
    ignore_set = {"muse", "muse ai"}
    if ignore_name:
        ignore_set.add(ignore_name.strip().lower())

    if pill_raw:
        for raw_line in pill_raw.replace("\ufffc", "\n").splitlines():
            line = " ".join(raw_line.split()).strip()
            line = line.lstrip("\u2318\u2022\u00b7-*— ").strip()
            if not line:
                continue
            low = line.lower().rstrip(".")
            if low in ignore_set or low in GENERIC_BOT_STEPS:
                continue
            if low.startswith("browser.") or "working ·" in low:
                b_step = _clean_browser_banner_step(line)
                if b_step:
                    return b_step
                continue
            return line[:96]

    return _clean_browser_banner_step(banner_raw)


def parse_chat_signals(
    url: Optional[str],
    aria_current: Optional[str],
    composer: Optional[str],
) -> Tuple[str, str]:
    """Normalize raw UI accessibility signals into (chat_kind, chat_title).

    chat_kind is one of: 'side', 'main', 'channel', or ''.
    """
    clean_url = (url or "").strip()
    clean_aria = _clean_single_line(aria_current)
    clean_comp = _clean_single_line(composer)

    if clean_comp.startswith("Message in "):
        title = _clean_single_line(clean_comp[len("Message in "):])
        if title:
            if title.lower() == "main chat":
                return ("main", "Main chat")
            if "channel conversation" in title.lower():
                ch = _clean_single_line(title.split(" Channel conversation")[0]) or "Channel"
                return ("channel", ch)
            return ("side", title)

    if clean_aria and clean_aria.lower() not in NAV_IGNORE_TITLES:
        if clean_aria.lower() == "main chat":
            return ("main", "Main chat")
        if "channel conversation" in clean_aria.lower():
            ch = _clean_single_line(clean_aria.split(" Channel conversation")[0]) or "Channel"
            return ("channel", ch)
        return ("side", clean_aria)

    low_url = clean_url.lower()
    if "/thread/" in low_url:
        return ("side", "")
    if low_url and any(part in low_url for part in NON_CHAT_URL_PARTS):
        return ("", "")
    if clean_comp and ("message" in clean_comp.lower() or "ask" in clean_comp.lower()):
        return ("main", "Main chat")
    return ("", "")


class _MacAXChatReader:
    """Fast macOS Accessibility reader for Muse.app's active chat thread/title.

    Skips 'Chat messages' DOM subtrees so message bodies are never read and scans
    complete in ~15-40 ms. Degrades gracefully when Accessibility isn't granted.
    """

    K_UTF8 = 0x08000100

    def __init__(self) -> None:
        self._ax: Any = None
        self._cf: Any = None
        self._failed = False

    def _ensure(self) -> bool:
        if self._ax is not None and self._cf is not None:
            return True
        if self._failed or sys.platform != "darwin":
            return False
        try:
            ax_path = ctypes.util.find_library("ApplicationServices")
            cf_path = ctypes.util.find_library("CoreFoundation")
            if not ax_path or not cf_path:
                self._failed = True
                return False
            ax = ctypes.cdll.LoadLibrary(ax_path)
            cf = ctypes.cdll.LoadLibrary(cf_path)

            ax.AXIsProcessTrusted.argtypes = []
            ax.AXIsProcessTrusted.restype = ctypes.c_bool
            ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
            ax.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
            ax.AXUIElementCreateApplication.argtypes = [ctypes.c_int32]
            ax.AXUIElementCreateApplication.restype = ctypes.c_void_p
            ax.AXUIElementCopyAttributeValue.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            ax.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
            ax.AXUIElementCopyParameterizedAttributeValue.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            ax.AXUIElementCopyParameterizedAttributeValue.restype = ctypes.c_int32

            cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
            cf.CFStringCreateWithCString.restype = ctypes.c_void_p
            cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
            cf.CFStringGetCString.restype = ctypes.c_bool
            cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
            cf.CFArrayGetCount.restype = ctypes.c_long
            cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
            cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
            cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
            cf.CFGetTypeID.restype = ctypes.c_ulong
            cf.CFStringGetTypeID.argtypes = []
            cf.CFStringGetTypeID.restype = ctypes.c_ulong
            cf.CFURLGetTypeID.argtypes = []
            cf.CFURLGetTypeID.restype = ctypes.c_ulong
            cf.CFURLGetString.argtypes = [ctypes.c_void_p]
            cf.CFURLGetString.restype = ctypes.c_void_p
            cf.CFDictionaryCreate.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            cf.CFDictionaryCreate.restype = ctypes.c_void_p
            cf.CFRelease.argtypes = [ctypes.c_void_p]

            self._ax = ax
            self._cf = cf
            return True
        except Exception:
            self._failed = True
            return False

    def is_trusted(self, prompt: bool = False) -> bool:
        if not self._ensure():
            return False
        if not prompt:
            return bool(self._ax.AXIsProcessTrusted())
        opts = None
        try:
            cf = self._cf
            k_prompt = ctypes.c_void_p.in_dll(self._ax, "kAXTrustedCheckOptionPrompt")
            k_true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
            key_cb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
            val_cb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
            keys = (ctypes.c_void_p * 1)(k_prompt.value)
            vals = (ctypes.c_void_p * 1)(k_true.value)
            opts = cf.CFDictionaryCreate(None, keys, vals, 1, key_cb, val_cb)
            return bool(self._ax.AXIsProcessTrustedWithOptions(opts))
        except Exception:
            return bool(self._ax.AXIsProcessTrusted())
        finally:
            if opts:
                self._cf.CFRelease(opts)

    def _copy_attr(self, elem: int, attr: str) -> Optional[int]:
        cf = self._cf
        out = ctypes.c_void_p()
        key = cf.CFStringCreateWithCString(None, attr.encode("utf-8"), self.K_UTF8)
        if not key:
            return None
        try:
            rc = self._ax.AXUIElementCopyAttributeValue(elem, key, ctypes.byref(out))
            return out.value if rc == 0 and out.value else None
        finally:
            cf.CFRelease(key)

    def _to_str(self, val: Optional[int]) -> Optional[str]:
        if not val:
            return None
        cf = self._cf
        tid = cf.CFGetTypeID(val)
        if tid == cf.CFStringGetTypeID():
            buf = ctypes.create_string_buffer(1024)
            if cf.CFStringGetCString(val, buf, 1024, self.K_UTF8):
                return buf.value.decode("utf-8", "ignore")
            return None
        if tid == cf.CFURLGetTypeID():
            s_ref = cf.CFURLGetString(val)
            if s_ref:
                buf = ctypes.create_string_buffer(1024)
                if cf.CFStringGetCString(s_ref, buf, 1024, self.K_UTF8):
                    return buf.value.decode("utf-8", "ignore")
        return None

    def _str_attr(self, elem: int, attr: str) -> Optional[str]:
        raw = self._copy_attr(elem, attr)
        if not raw:
            return None
        try:
            return self._to_str(raw)
        finally:
            self._cf.CFRelease(raw)

    def _copy_param_attr(self, elem: int, attr: str, param: int) -> Optional[int]:
        cf = self._cf
        out = ctypes.c_void_p()
        key = cf.CFStringCreateWithCString(None, attr.encode("utf-8"), self.K_UTF8)
        if not key:
            return None
        try:
            rc = self._ax.AXUIElementCopyParameterizedAttributeValue(elem, key, param, ctypes.byref(out))
            return out.value if rc == 0 and out.value else None
        finally:
            cf.CFRelease(key)

    def _text_via_markers(self, web_area: Optional[int], elem: int) -> Optional[str]:
        if not web_area:
            return None
        rng = self._copy_param_attr(web_area, "AXTextMarkerRangeForUIElement", elem)
        if not rng:
            return None
        try:
            s_ref = self._copy_param_attr(web_area, "AXStringForTextMarkerRange", rng)
            if not s_ref:
                return None
            try:
                return self._to_str(s_ref)
            finally:
                self._cf.CFRelease(s_ref)
        finally:
            self._cf.CFRelease(rng)

    def _has_dom_class(self, elem: int, target_cls: str) -> bool:
        arr = self._copy_attr(elem, "AXDOMClassList")
        if not arr:
            return False
        cf = self._cf
        try:
            count = cf.CFArrayGetCount(arr)
            for idx in range(min(count, 32)):
                item = cf.CFArrayGetValueAtIndex(arr, idx)
                if item and self._to_str(item) == target_cls:
                    return True
            return False
        finally:
            cf.CFRelease(arr)

    def read_active_chat(self, pid: int) -> Dict[str, Any]:
        if not self.is_trusted(prompt=False):
            return {"trusted": False, "chat_kind": "", "chat_title": "", "composer_busy": False, "bot_step": ""}
        cf = self._cf
        app = self._ax.AXUIElementCreateApplication(int(pid))
        if not app:
            return {"trusted": True, "chat_kind": "", "chat_title": "", "composer_busy": False, "bot_step": ""}
        found: Dict[str, Any] = {
            "url": None,
            "aria_current": None,
            "composer": None,
            "composer_busy": False,
            "pill_text": None,
            "pill_name": None,
            "banner_text": None,
        }
        visited = [0]

        def walk(el: int, web_area: Optional[int], in_side_nav: bool, depth: int) -> None:
            if depth > 18 or visited[0] > 900:
                return
            visited[0] += 1
            role = self._str_attr(el, "AXRole") or ""
            if role == "AXGroup":
                label = self._str_attr(el, "AXDescription") or self._str_attr(el, "AXTitle") or ""
                if label == "Chat messages":
                    return
                if label == "Side chats":
                    in_side_nav = True
                elif not found["banner_text"]:
                    sub = self._str_attr(el, "AXSubrole") or ""
                    if sub == "AXApplicationStatus" and web_area:
                        status_txt = self._text_via_markers(web_area, el)
                        if status_txt and status_txt.strip():
                            found["banner_text"] = status_txt
            elif role == "AXWebArea":
                if web_area is None:
                    web_area = el
                if not found["url"]:
                    found["url"] = self._str_attr(el, "AXURL")
            elif role == "AXButton":
                b_title = self._str_attr(el, "AXTitle") or self._str_attr(el, "AXDescription") or ""
                low_b = b_title.strip().lower()
                if low_b in ("stop", "stop generating", "stop response"):
                    found["composer_busy"] = True
                elif low_b.startswith("open browser task from banner:") and not found["banner_text"]:
                    found["banner_text"] = b_title
                elif in_side_nav and not found["aria_current"]:
                    if self._str_attr(el, "AXARIACurrent") == "page":
                        found["aria_current"] = b_title
                elif not in_side_nav and not found["pill_text"] and web_area and self._has_dom_class(el, "rounded-18"):
                    found["pill_name"] = b_title
                    found["pill_text"] = self._text_via_markers(web_area, el)
            elif role == "AXTextArea" and not found["composer"]:
                comp = (
                    self._str_attr(el, "AXTitle")
                    or self._str_attr(el, "AXPlaceholderValue")
                    or self._str_attr(el, "AXDescription")
                )
                if comp:
                    found["composer"] = comp
                val = self._str_attr(el, "AXValue") or ""
                if val.strip() and val.strip() != (comp or "").strip():
                    found["composer_busy"] = True

            arr = self._copy_attr(el, "AXChildren")
            if not arr:
                return
            try:
                count = cf.CFArrayGetCount(arr)
                for idx in range(min(count, 40)):
                    child = cf.CFArrayGetValueAtIndex(arr, idx)
                    if child:
                        walk(child, web_area, in_side_nav, depth + 1)
            finally:
                cf.CFRelease(arr)

        wins = self._copy_attr(app, "AXWindows")
        try:
            if wins:
                w_count = cf.CFArrayGetCount(wins)
                for idx in range(min(w_count, 4)):
                    win = cf.CFArrayGetValueAtIndex(wins, idx)
                    if win:
                        walk(win, None, False, 0)
        finally:
            if wins:
                cf.CFRelease(wins)
            cf.CFRelease(app)

        kind, title = parse_chat_signals(found["url"], found["aria_current"], found["composer"])
        step = clean_bot_step(found["pill_text"], found["banner_text"], found["pill_name"])
        return {
            "trusted": True,
            "chat_kind": kind,
            "chat_title": title,
            "composer_busy": bool(found["composer_busy"]),
            "bot_step": step,
        }


_MAC_AX = _MacAXChatReader()


def _read_windows_active_chat(pids: List[int]) -> Dict[str, Any]:
    """Query Muse.Root.exe's WebView2 UI Automation tree via ControlViewWalker (skipping message history)."""
    if sys.platform != "win32" or not pids:
        return {"trusted": True, "chat_kind": "", "chat_title": "", "composer_busy": False, "bot_step": ""}
    ps_script = (
        "Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes; "
        f"$pids=@({','.join(str(p) for p in pids)}); "
        "$walker=[System.Windows.Automation.TreeWalker]::ControlViewWalker; "
        "$ariaProp=[System.Windows.Automation.AutomationElementIdentifiers]::AriaPropertiesProperty; "
        "$clsProp=[System.Windows.Automation.AutomationElementIdentifiers]::ClassNameProperty; "
        "$script:comp=''; $script:aria=''; $script:busy=$false; $script:pill=''; $script:pillName=''; $script:banner=''; $script:vis=0; "
        "function Walk($el,[bool]$inNav,[int]$d){ "
        "  if(-not $el -or $d -gt 18 -or $script:vis -gt 900){ return } "
        "  $script:vis++; "
        "  $ct=$el.Current.ControlType; $nm=[string]$el.Current.Name; "
        "  if($ct -eq [System.Windows.Automation.ControlType]::Group -or $ct -eq [System.Windows.Automation.ControlType]::Pane -or $ct -eq [System.Windows.Automation.ControlType]::Custom){ "
        "    if($nm -eq 'Chat messages'){ return } "
        "    if($nm -eq 'Side chats'){ $inNav=$true } "
        "  } elseif($ct -eq [System.Windows.Automation.ControlType]::Edit){ "
        "    if(-not $script:comp -and $nm){ "
        "      $script:comp=$nm; "
        "      try { $vp=$el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern); if($vp -and $vp.Current.Value -and $vp.Current.Value.Trim() -ne $nm.Trim()){ $script:busy=$true } } catch {} "
        "    } "
        "  } elseif($ct -eq [System.Windows.Automation.ControlType]::Button){ "
        "    if($nm -in @('Stop','Stop generating','Stop response')){ $script:busy=$true } "
        "    elseif($nm -like 'Open browser task from banner:*' -and -not $script:banner){ $script:banner=$nm } "
        "    elseif($inNav -and -not $script:aria -and $nm){ "
        "      $ap=[string]$el.GetCurrentPropertyValue($ariaProp); "
        "      if($ap -match 'current=page'){ $script:aria=$nm } "
        "    } elseif(-not $inNav -and -not $script:pill -and $nm){ "
        "      $cls=[string]$el.GetCurrentPropertyValue($clsProp); "
        "      $c=$walker.GetFirstChild($el); $lines=@(); "
        "      while($c -and $lines.Count -lt 6){ if($c.Current.Name){ $lines+=[string]$c.Current.Name }; $c=$walker.GetNextSibling($c) }; "
        "      if(($cls -match 'rounded-18' -and $lines.Count -ge 1) -or ($lines.Count -ge 2 -and $lines[0] -eq $nm)){ "
        "        $script:pillName=$nm; $script:pill=($lines -join \"`n\") "
        "      } "
        "    } "
        "  } elseif($ct -eq [System.Windows.Automation.ControlType]::StatusBar -and -not $script:banner -and $nm){ "
        "    $script:banner=$nm "
        "  } "
        "  $ch=$walker.GetFirstChild($el); $i=0; "
        "  while($ch -and $i -lt 45){ Walk $ch $inNav ($d+1); $ch=$walker.GetNextSibling($ch); $i++ } "
        "} "
        "$targets=@(); "
        "foreach($p in (Get-Process -Id $pids -ErrorAction SilentlyContinue)){ "
        "  if($p.MainWindowHandle -ne 0){ "
        "    $ae=[System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle); "
        "    if($ae){ $targets+=$ae } "
        "  } "
        "} "
        "if($targets.Count -eq 0){ "
        "  $c=$walker.GetFirstChild([System.Windows.Automation.AutomationElement]::RootElement); "
        "  while($c){ if($pids -contains $c.Current.ProcessId -or $c.Current.Name -eq 'Muse'){ $targets+=$c }; $c=$walker.GetNextSibling($c) } "
        "} "
        "foreach($t in $targets){ Walk $t $false 0; if($script:comp -or $script:aria){ break } } "
        "@{composer=$script:comp;aria_current=$script:aria;composer_busy=$script:busy;pill=$script:pill;pill_name=$script:pillName;banner=$script:banner} | ConvertTo-Json -Compress"
    )
    out = _run_cmd(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        timeout=2.5,
    )
    if not out:
        return {"trusted": True, "chat_kind": "", "chat_title": "", "composer_busy": False, "bot_step": ""}
    try:
        parsed = json.loads(out)
        if isinstance(parsed, dict):
            kind, title = parse_chat_signals(None, parsed.get("aria_current"), parsed.get("composer"))
            step = clean_bot_step(parsed.get("pill"), parsed.get("banner"), parsed.get("pill_name"))
            return {
                "trusted": True,
                "chat_kind": kind,
                "chat_title": title,
                "composer_busy": bool(parsed.get("composer_busy", False)),
                "bot_step": step,
            }
    except Exception:
        pass
    return {"trusted": True, "chat_kind": "", "chat_title": "", "composer_busy": False, "bot_step": ""}


def is_accessibility_trusted(prompt: bool = False) -> bool:
    if sys.platform == "darwin":
        return _MAC_AX.is_trusted(prompt=prompt)
    return True


def _read_run_json(path: Optional[pathlib.Path]) -> Optional[Dict[str, Any]]:
    if not path or not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            return None
        ctx = raw.get("context") if isinstance(raw.get("context"), dict) else {}
        alive_at = raw.get("alive_at")
        try:
            alive_ts = float(alive_at) if alive_at is not None else path.stat().st_mtime
        except (TypeError, ValueError):
            alive_ts = path.stat().st_mtime
        return {
            "source": str(path),
            "phase": str(raw.get("phase") or ""),
            "alive_at": alive_ts,
            "agent_activity": str(ctx.get("agent_activity") or raw.get("agent_activity") or "").strip().lower(),
            "voice_call": ctx.get("voice_call"),
            "node_commands": ctx.get("node_commands"),
            "windows": str(ctx.get("windows") or ""),
        }
    except Exception:
        return None


def _read_macos_run_prefs(prefs_path: Optional[pathlib.Path]) -> Optional[Dict[str, Any]]:
    """Read Muse.app's live run context from com.meta.endo preferences on macOS."""
    if sys.platform != "darwin":
        return None
    _MAC_PREFS.sync()
    activity = _MAC_PREFS.get_str("endo_previous_run_context.agent_activity")
    phase = _MAC_PREFS.get_str("endo_previous_run_phase")
    voice_call = _MAC_PREFS.get_str("endo_previous_run_context.voice_call")
    node_cmds = _MAC_PREFS.get_str("endo_previous_run_context.node_commands")
    windows = _MAC_PREFS.get_str("endo_previous_run_context.windows")
    alive_ts = 0.0

    if prefs_path and prefs_path.is_file():
        try:
            with open(prefs_path, "rb") as handle:
                plist_data = plistlib.load(handle)
            if activity is None:
                val = plist_data.get("endo_previous_run_context.agent_activity")
                activity = str(val) if val is not None else ""
            if phase is None:
                val = plist_data.get("endo_previous_run_phase")
                phase = str(val) if val is not None else ""
            if voice_call is None and "endo_previous_run_context.voice_call" in plist_data:
                voice_call = str(plist_data.get("endo_previous_run_context.voice_call") or "")
            if node_cmds is None and "endo_previous_run_context.node_commands" in plist_data:
                node_cmds = str(plist_data.get("endo_previous_run_context.node_commands") or "")
            if windows is None and "endo_previous_run_context.windows" in plist_data:
                windows = str(plist_data.get("endo_previous_run_context.windows") or "")
            raw_alive = plist_data.get("endo_previous_run_alive_at") or plist_data.get("endo_previous_run_main_alive_at")
            if raw_alive is not None:
                alive_ts = float(raw_alive)
        except Exception:
            pass

    if activity is None and phase is None and not (prefs_path and prefs_path.is_file()):
        return None

    return {
        "source": str(prefs_path) if prefs_path else "com.meta.endo",
        "phase": (phase or "").strip().lower(),
        "alive_at": alive_ts,
        "agent_activity": (activity or "idle").strip().lower(),
        "voice_call": voice_call,
        "node_commands": node_cmds,
        "windows": (windows or "").strip(),
    }


def _is_active_context_value(val: Any) -> bool:
    if val is None or val is False:
        return False
    if isinstance(val, (list, dict, tuple, set)):
        return len(val) > 0
    s = str(val).strip().lower()
    return s not in INACTIVE_TOKENS


def map_agent_activity(
    agent_activity: str,
    voice_call: Any = None,
    node_commands: Any = None,
) -> Tuple[str, str]:
    """Map native Muse context.agent_activity (including ';'-joined multi-chat states) to (mode, state)."""
    raw = (agent_activity or "").strip().lower()
    tokens = [t.strip() for t in raw.replace(",", ";").split(";") if t.strip()]
    if not tokens:
        tokens = ["idle"]

    token_set = set(tokens)
    if token_set & {"responding", "composing", "streaming"}:
        return ("chatting", "")
    if "making_something" in token_set:
        return ("learning", "Making something")
    if "working" in token_set:
        return ("working", "")
    if "compacting" in token_set:
        return ("working", "Thinking...")
    if token_set & {"needs_approval", "pending_user_confirmation", "background_pending_user_confirmation"}:
        return ("approval", "Waiting for approval")
    if "waiting_for_subagents" in token_set:
        return ("waiting", "Waiting for subagents")
    if all(tok in IDLE_TOKENS for tok in token_set):
        if _is_active_context_value(voice_call):
            return ("chatting", "In voice call")
        if _is_active_context_value(node_commands):
            return ("working", "")
        return ("idle", "")
    return ("working", "")


def _parse_iso_ts(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val / 1000.0 if val > 1e12 else val
    s = str(raw).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _read_debug_tail(path: Optional[pathlib.Path], max_bytes: int = 65536) -> Optional[Tuple[str, str, float]]:
    """Inspect tail of debug.jsonl for the latest [Chat] / turn-finished event."""
    if not path or not path.is_file():
        return None
    try:
        st = path.stat()
        with open(path, "rb") as handle:
            if st.st_size > max_bytes:
                handle.seek(st.st_size - max_bytes)
                chunk = handle.read().splitlines()[1:]
            else:
                chunk = handle.read().splitlines()
    except Exception:
        return None

    latest: Optional[Tuple[str, str, float]] = None
    for raw_line in chunk:
        line = raw_line.decode("utf-8", "ignore").strip()
        if not line:
            continue
        ts: Optional[float] = None
        msg = line
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    msg = " ".join(
                        str(obj.get(k) or "")
                        for k in ("message", "msg", "event", "text", "body")
                        if obj.get(k)
                    ) or line
                    for tk in ("timestamp", "ts", "time", "createdAt", "at"):
                        if tk in obj:
                            ts = _parse_iso_ts(obj[tk])
                            if ts is not None:
                                break
            except Exception:
                pass
        event_ts = ts if ts is not None else st.st_mtime
        if "task_status" in msg:
            if "pending_user_confirmation" in msg:
                latest = ("approval", "Waiting for approval", event_ts)
            elif "status=running" in msg:
                latest = ("working", "", event_ts)
            elif any(tok in msg for tok in ("status=completed", "status=interrupted", "status=other")):
                latest = ("finished", "", event_ts)
        elif "The reply's first text came" in msg:
            latest = ("chatting", "", event_ts)
        elif "A turn finished" in msg or "Suppressed a finished turn" in msg or "finished turn" in msg.lower():
            latest = ("finished", "", event_ts)
    return latest


def remote_activity(now: Optional[float] = None) -> Dict[str, Any]:
    """Read optional remote.json while stripping untrusted free-form state/details."""
    now_ts = now if now is not None else time.time()
    try:
        data = json.loads(REMOTE_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    try:
        ttl = float(data.get("ttl", 90))
        written = float(data.get("updated", 0))
    except (TypeError, ValueError):
        return {}
    mode = str(data.get("mode", "working")).lower()
    if mode == "chatting":
        ttl = min(ttl, 300.0)
    if now_ts - written > ttl:
        return {}
    if mode not in VALID_MODES:
        mode = "working"
    return {
        "mode": mode,
        "task": str(data.get("task", "") or ""),
        "state": "",
        "remote": True,
    }


def live_activity(now: Optional[float] = None) -> Dict[str, str]:
    """Short-lived line set locally via set_activity.py (activity.json)."""
    now_ts = now if now is not None else time.time()
    try:
        data = json.loads(ACTIVITY_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    try:
        ttl = float(data.get("ttl", 120))
        written = float(data.get("updated", 0))
    except (TypeError, ValueError):
        return {}
    if now_ts - written > ttl:
        return {}
    return {key: str(data[key]) for key in ("state", "details") if data.get(key)}


def manual_override(data: Any, now: Optional[float] = None, **_kwargs: Any) -> bool:
    """True when status.json holds an active manual claim set by set_status.py."""
    if not isinstance(data, dict):
        return False
    if data.get("source") == "auto":
        return False
    mode = str(data.get("mode", "")).lower()
    if mode not in VALID_MODES or mode == "idle":
        return False
    now_ts = now if now is not None else time.time()
    try:
        age = now_ts - float(data.get("updated", 0))
    except (TypeError, ValueError):
        return False
    if age < -5:
        return False
    ttl = MANUAL_DONE_TTL if mode == "done" else MANUAL_TTL
    if mode == "chatting":
        ttl = min(ttl, 300)
    return age < ttl


def atomic_write_json(path: pathlib.Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


class MuseActivityTracker:
    """Stateful Muse-only activity detector with 35-second 'done' hold & side-chat awareness."""

    def __init__(self) -> None:
        self._was_busy = False
        self._last_task = ""
        self._last_chat_kind = ""
        self._last_chat_title = ""
        self._done_until = 0.0
        self._transcript_cache_sig: Optional[Tuple[int, int]] = None
        self._transcript_cache_val: Tuple[bool, str, Optional[float]] = (False, "", None)
        self._chat_ui_at = 0.0
        self._chat_ui_cached: Dict[str, Any] = {
            "trusted": True,
            "chat_kind": "",
            "chat_title": "",
            "composer_busy": False,
            "bot_step": "",
        }
        self._seed_from_status_file()

    def reset(self) -> None:
        """Clear transient busy/done state when Muse closes."""
        self._was_busy = False
        self._last_task = ""
        self._last_chat_kind = ""
        self._last_chat_title = ""
        self._done_until = 0.0
        self._chat_ui_at = 0.0
        self._chat_ui_cached = {
            "trusted": True,
            "chat_kind": "",
            "chat_title": "",
            "composer_busy": False,
            "bot_step": "",
        }

    def _seed_from_status_file(self) -> None:
        try:
            data = json.loads(STATUS_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and data.get("source") == "auto":
                updated = float(data.get("updated", 0))
                age = time.time() - updated
                if data.get("mode") == "done" and 0 <= age < DONE_WINDOW:
                    self._done_until = updated + DONE_WINDOW
                    self._last_task = str(data.get("task", "") or "")
        except Exception:
            pass

    def _inspect_transcript(
        self,
        path: Optional[pathlib.Path],
        now: float,
        has_run_signal: bool,
    ) -> Tuple[bool, bool]:
        """Return (streaming_or_active, pending_thinking) from chat-main-transcript.json."""
        if not path or not path.is_file():
            return (False, False)
        try:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
            if sig != self._transcript_cache_sig:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                messages = raw.get("messagesById") or {}
                order = raw.get("messageIds") or []
                streaming = any(
                    bool(m.get("isTextStreaming"))
                    for m in messages.values()
                    if isinstance(m, dict)
                )
                last_msg = messages.get(order[-1]) if order else None
                last_role = str((last_msg or {}).get("role") or "")
                last_ts = _parse_iso_ts((last_msg or {}).get("createdAt"))
                self._transcript_cache_sig = sig
                self._transcript_cache_val = (streaming, last_role, last_ts)
        except Exception:
            return (False, False)

        streaming, last_role, last_ts = self._transcript_cache_val
        file_age = max(0.0, now - (self._transcript_cache_sig[0] / 1e9)) if self._transcript_cache_sig else 9999.0
        if streaming and file_age <= 600:
            return (True, False)
        if last_ts is None:
            return (False, False)
        age = now - last_ts
        pending_win = PENDING_WINDOW_WITH_RUN if has_run_signal else PENDING_WINDOW_FALLBACK
        if last_role == "user" and 0 <= age <= pending_win:
            return (True, True)
        if not has_run_signal and last_role == "assistant" and 0 <= age <= REPLY_FRESH:
            return (True, False)
        return (False, False)

    def _inspect_chat_ui(
        self,
        pids: List[int],
        windows_hint: str,
        now: float,
        force: bool = False,
    ) -> Dict[str, Any]:
        if sys.platform == "darwin" and windows_hint.lower() == "none":
            return {"trusted": _MAC_AX.is_trusted(False), "chat_kind": "", "chat_title": ""}
        ttl = WIN_CHAT_UI_CACHE_SECONDS if sys.platform == "win32" else CHAT_UI_CACHE_SECONDS
        if not force and (now - self._chat_ui_at) < ttl:
            return self._chat_ui_cached
        if sys.platform == "darwin":
            info = _MAC_AX.read_active_chat(pids[0]) if pids else {"trusted": False, "chat_kind": "", "chat_title": ""}
        elif sys.platform == "win32":
            info = _read_windows_active_chat(pids)
        else:
            info = {"trusted": True, "chat_kind": "", "chat_title": ""}
        self._chat_ui_cached = info
        self._chat_ui_at = now
        return info

    def poll(
        self,
        now: Optional[float] = None,
        include_chat_ui: bool = True,
    ) -> Dict[str, Any]:
        """Inspect Muse's native state once and return a complete diagnostic snapshot."""
        now_ts = now if now is not None else time.time()
        pids = get_muse_pids()
        running = bool(pids)
        idle_s = get_idle_seconds()
        paths = find_muse_paths()

        run_json_state = _read_run_json(paths["run_json"])
        run_prefs_state = _read_macos_run_prefs(paths["run_prefs"])
        run_state: Optional[Dict[str, Any]] = None
        if run_json_state and run_prefs_state:
            run_state = (
                run_json_state
                if run_json_state.get("alive_at", 0) >= run_prefs_state.get("alive_at", 0)
                else run_prefs_state
            )
        else:
            run_state = run_json_state or run_prefs_state

        has_run_signal = run_state is not None
        run_activity = (run_state or {}).get("agent_activity", "") if running else ""
        run_phase = (run_state or {}).get("phase", "") if running else ""
        windows_hint = str((run_state or {}).get("windows") or "") if running else ""

        transcript_busy, transcript_pending = (
            self._inspect_transcript(paths["transcript"], now_ts, has_run_signal)
            if running
            else (False, False)
        )
        debug_evt = _read_debug_tail(paths["debug_log"]) if running else None

        if not running:
            self.reset()
            return {
                "running": False,
                "pids": [],
                "idle_seconds": round(idle_s, 1) if idle_s is not None else None,
                "run_json": str(paths["run_json"]) if paths["run_json"] else None,
                "run_prefs": str(paths["run_prefs"]) if paths["run_prefs"] else None,
                "debug_log": str(paths["debug_log"]) if paths["debug_log"] else None,
                "transcript": str(paths["transcript"]) if paths["transcript"] else None,
                "run_activity": "",
                "run_phase": "",
                "transcript_streaming": False,
                "accessibility_trusted": is_accessibility_trusted(False),
                "chat_kind": "",
                "chat_title": "",
                "bot_step": "",
                "mode": "idle",
                "task": "",
                "state": "",
            }

        mode = "idle"
        task = ""
        state_label = ""

        if run_state:
            mode, state_label = map_agent_activity(
                run_activity,
                voice_call=run_state.get("voice_call"),
                node_commands=run_state.get("node_commands"),
            )

        if debug_evt is not None:
            dbg_kind, dbg_state, dbg_ts = debug_evt
            dbg_age = now_ts - dbg_ts
            if dbg_kind == "finished":
                if mode == "idle" and 0 <= dbg_age <= DONE_WINDOW:
                    self._done_until = max(self._done_until, dbg_ts + DONE_WINDOW)
            elif mode == "idle" and 0 <= dbg_age <= DEBUG_BUSY_FRESH:
                mode = dbg_kind
                if dbg_state:
                    state_label = dbg_state

        if mode == "idle" and transcript_busy:
            mode = "chatting"
            if transcript_pending:
                state_label = "Thinking..."

        remote = remote_activity(now_ts)
        remote_flag = False
        if remote and remote["mode"] != "idle":
            mode = remote["mode"]
            task = remote["task"]
            state_label = ""
            remote_flag = True

        ax_trusted = is_accessibility_trusted(False)
        chat_kind = ""
        chat_title = ""
        composer_busy = False
        bot_step = ""
        if include_chat_ui and not remote_flag and (mode in BUSY_MODES or self._was_busy):
            ui_info = self._inspect_chat_ui(pids, windows_hint, now_ts)
            ax_trusted = bool(ui_info.get("trusted", ax_trusted))
            chat_kind = str(ui_info.get("chat_kind") or "")
            chat_title = str(ui_info.get("chat_title") or "")
            composer_busy = bool(ui_info.get("composer_busy", False))
            bot_step = str(ui_info.get("bot_step") or "")
        elif transcript_busy and not chat_kind:
            chat_kind = "main"
            chat_title = "Main chat"

        if mode in BUSY_MODES:
            just_started_busy = not self._was_busy
            self._was_busy = True
            self._last_task = task
            # Keep the active side-chat title steady if user clicks over to read
            # an idle Main chat or another idle side chat mid-run without typing/running there.
            if (
                chat_kind == "main"
                and not transcript_busy
                and self._last_chat_kind == "side"
            ):
                chat_kind = self._last_chat_kind
                chat_title = self._last_chat_title
                bot_step = ""
            elif (
                not just_started_busy
                and self._last_chat_kind == "side"
                and self._last_chat_title
                and chat_kind == "side"
                and chat_title
                and chat_title != self._last_chat_title
                and not composer_busy
            ):
                chat_kind = self._last_chat_kind
                chat_title = self._last_chat_title
                bot_step = ""
            elif (
                chat_kind == "side"
                and not chat_title
                and self._last_chat_kind == "side"
                and self._last_chat_title
            ):
                # Keep known side-chat title if a transient DOM re-render only exposed /thread/ URL
                chat_title = self._last_chat_title
            elif chat_kind:
                self._last_chat_kind = chat_kind
                self._last_chat_title = chat_title
            elif self._last_chat_kind:
                chat_kind = self._last_chat_kind
                chat_title = self._last_chat_title
            self._done_until = 0.0
        else:
            bot_step = ""
            if self._was_busy:
                self._done_until = now_ts + DONE_WINDOW
                self._was_busy = False
            if now_ts < self._done_until:
                mode = "done"
                task = self._last_task
                chat_kind = self._last_chat_kind
                chat_title = self._last_chat_title
                state_label = ""
            else:
                self._last_chat_kind = ""
                self._last_chat_title = ""

        explicit = live_activity(now_ts)
        details_label = ""
        if explicit and not remote_flag:
            if explicit.get("state"):
                state_label = explicit["state"]
            if explicit.get("details"):
                details_label = explicit["details"]

        result: Dict[str, Any] = {
            "running": True,
            "pids": pids,
            "idle_seconds": round(idle_s, 1) if idle_s is not None else None,
            "run_json": str(paths["run_json"]) if paths["run_json"] else None,
            "run_prefs": str(paths["run_prefs"]) if paths["run_prefs"] else None,
            "debug_log": str(paths["debug_log"]) if paths["debug_log"] else None,
            "transcript": str(paths["transcript"]) if paths["transcript"] else None,
            "run_activity": run_activity or "idle",
            "run_phase": run_phase,
            "transcript_streaming": transcript_busy,
            "accessibility_trusted": ax_trusted,
            "chat_kind": chat_kind,
            "chat_title": chat_title,
            "bot_step": bot_step,
            "mode": mode,
            "task": task,
            "state": state_label,
        }
        if details_label:
            result["details"] = details_label
        if remote_flag:
            result["remote"] = True
        return result


def _request_accessibility_via_launchd() -> Dict[str, Any]:
    """Trigger the macOS Accessibility prompt from launchd so Python.app (not Terminal) is registered."""
    if sys.platform != "darwin":
        return {"executable": sys.executable, "accessibility_trusted": True, "hint": "Not required on this OS."}
    import tempfile

    tmp_dir = pathlib.Path(tempfile.gettempdir())
    plist_path = tmp_dir / f"com.muse.rpc.axprompt.{os.getpid()}.plist"
    out_path = tmp_dir / f"com.muse.rpc.axprompt.{os.getpid()}.json"
    label = f"com.muse.rpc.axprompt.{os.getpid()}"
    plist_obj = {
        "Label": label,
        "ProgramArguments": [
            sys.executable,
            str(pathlib.Path(__file__).resolve()),
            "--request-accessibility-direct",
            str(out_path),
        ],
        "RunAtLoad": True,
    }
    try:
        with open(plist_path, "wb") as handle:
            plistlib.dump(plist_obj, handle)
        subprocess.run(["launchctl", "load", str(plist_path)], capture_output=True, timeout=5)
        deadline = time.time() + 4.0
        while time.time() < deadline and not out_path.is_file():
            time.sleep(0.1)
        if out_path.is_file():
            return json.loads(out_path.read_text(encoding="utf-8-sig"))
    except Exception:
        pass
    finally:
        subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True, timeout=5)
        for p in (plist_path, out_path):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
    trusted = is_accessibility_trusted(prompt=True)
    return {
        "executable": sys.executable,
        "accessibility_trusted": trusted,
        "hint": (
            "Accessibility is enabled."
            if trusted
            else "Toggle Python ON in System Settings -> Privacy & Security -> Accessibility."
        ),
    }


def main() -> None:
    args = sys.argv[1:]
    if "--request-accessibility-direct" in args:
        trusted = is_accessibility_trusted(prompt=True)
        payload = {
            "executable": sys.executable,
            "real_executable": os.path.realpath(sys.executable),
            "accessibility_trusted": trusted,
            "hint": (
                "Accessibility is enabled for background LaunchAgent."
                if trusted
                else "Toggle 'Python' ON in System Settings -> Privacy & Security -> Accessibility (no restart needed)."
            ),
        }
        idx = args.index("--request-accessibility-direct")
        if idx + 1 < len(args):
            atomic_write_json(pathlib.Path(args[idx + 1]), payload)
        else:
            print(json.dumps(payload, indent=2), flush=True)
        return

    if "--request-accessibility" in args:
        payload = _request_accessibility_via_launchd()
        if not payload.get("accessibility_trusted") and sys.platform == "darwin":
            subprocess.run(
                ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"],
                capture_output=True,
                timeout=5,
            )
        print(json.dumps(payload, indent=2), flush=True)
        return

    tracker = MuseActivityTracker()
    if "--once" in args:
        snap = tracker.poll(include_chat_ui=True)
        if not snap["chat_kind"] and snap["running"]:
            ui = tracker._inspect_chat_ui(snap["pids"], "", time.time(), force=True)
            snap["accessibility_trusted"] = bool(ui.get("trusted", snap["accessibility_trusted"]))
            snap["chat_kind"] = str(ui.get("chat_kind") or "")
            snap["chat_title"] = str(ui.get("chat_title") or "")
            snap["bot_step"] = str(ui.get("bot_step") or "")
        print(json.dumps(snap, indent=2), flush=True)
        return

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    last_key: Optional[Tuple[str, str, str, str]] = None

    while True:
        try:
            now = time.time()
            current: Dict[str, Any] = {}
            if STATUS_FILE.is_file():
                try:
                    current = json.loads(STATUS_FILE.read_text(encoding="utf-8-sig"))
                except Exception:
                    current = {}

            snap = tracker.poll(now, include_chat_ui=False)
            state: Dict[str, Any] = {
                "mode": snap["mode"],
                "task": snap["task"],
            }
            if snap.get("state"):
                state["state"] = snap["state"]
            if snap.get("details"):
                state["details"] = snap["details"]
            if snap.get("remote"):
                state["remote"] = True

            key = (
                state["mode"],
                state["task"],
                state.get("state", ""),
                state.get("details", ""),
            )
            if not manual_override(current, now=now) and key != last_key:
                print(
                    time.strftime("%H:%M:%S"),
                    f"running={snap['running']} run_activity={snap['run_activity']!r} "
                    f"transcript={snap['transcript_streaming']} -> {state}",
                    flush=True,
                )
                state["source"] = "auto"
                state["updated"] = int(now)
                atomic_write_json(STATUS_FILE, state)
                last_key = key
        except Exception as exc:
            print("error:", exc, file=sys.stderr, flush=True)
        time.sleep(POLL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
