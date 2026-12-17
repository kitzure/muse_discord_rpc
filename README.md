# Muse AI — Discord Rich Presence (macOS & Windows)

Shows what Muse is doing on your Discord profile while **Muse** is open on your **Mac** (`Muse.app`) or **Windows PC** (`Muse.Root.exe`), and clears automatically when Muse closes.

```text
Playing Muse AI
Working with Muse AI
Waiting for subagents - since 10:17 HKT
```

![Muse AI Rich Presence on Discord](card-hkt.png)

- **Strictly Muse-only:** Driven exclusively by Muse's own native run-state and transcript files — **never** hijacked by Claude Code, Antigravity, Codex, Xcode, VS Code, or local terminal builds.
- **Static when idle, animated when busy:** Shows a still avatar while Ready / Idle / Sleeping, and switches to looping animated GIFs whenever Muse is working, responding, making something, waiting on subagents, awaiting approval, or celebrating a finished turn.
- **Zero asset uploads needed:** Both the large activity avatars and the blue Muse corner badge (`muse-logo.png`) are served directly over HTTPS from this repository.

## Modes & Native Signals

| Native Muse `agent_activity` | RPC Mode | Default Card State | Public Avatar (`assets/avatar/activities/`) |
|---|---|---|---|
| `idle` | `idle` | `Ready` → `Idle` (5m) → `Sleeping...` (10m) | `stills/muse-avatar-idle.png` *(static)* |
| `working` | `working` | `Since HH:MM <TZ>` (or `Working on <task>`) | `muse-avatar-working.gif` *(animated)* |
| `compacting` | `working` | `Thinking... - since HH:MM <TZ>` | `muse-avatar-working.gif` *(animated)* |
| `responding` / `composing` | `chatting` | `Responding...` | `muse-avatar-working.gif` *(animated)* |
| `making_something` | `learning` | `Making something - since HH:MM <TZ>` | `muse-avatar-making-something.gif` *(animated)* |
| `waiting_for_subagents` | `waiting` | `Waiting for subagents - since HH:MM <TZ>` | `muse-avatar-waiting-for-subagents.gif` *(animated)* |
| `needs_approval` | `approval` | `Waiting for approval - since HH:MM <TZ>` | `muse-avatar-connecting.gif` *(animated)* |
| busy → `idle` / turn finished (35s) | `done` | `Done - since HH:MM <TZ>` (`Finished!`) | `muse-avatar-milestone-level-up.gif` *(animated)* |

`auto_idle` (`Idle` after 5 minutes without keyboard/mouse input, `Sleeping...` after 10 minutes) applies **only** when Muse itself is `idle`, so stepping away from the keyboard never cuts off active Muse tasks or background subagents.

### How Muse-Only Detection Works

`muse_rpc.py` runs `MuseActivityTracker` built-in (polling every 5s and sending `SET_ACTIVITY` to Discord only when the payload changes, plus a 120s keepalive):

- **Windows (`Facebook.Muse` / `Muse.Root.exe`):** Reads `LocalState\run.json` (`context.agent_activity`, `voice_call`, `node_commands`) and `LocalState\logs\debug.jsonl` (`[Chat] task_status` and turn-finished events) across Main chat, side chats, cloud tools, and subagents.
- **macOS (`Muse.app` / `com.meta.endo`):** Reads `com.meta.endo` live preferences (`endo_previous_run_context.agent_activity`, `voice_call`, `node_commands` via CoreFoundation / `~/Library/Preferences/com.meta.endo.plist`) plus `~/Library/Caches/com.meta.endo/HatchEmbedDurableCache/chat-main-transcript.json` (`isTextStreaming`).

## Quick Start

### 1. Create a Discord Application (2 minutes, once)

1. Open [discord.com/developers/applications](https://discord.com/developers/applications) → **New Application**.
2. Name it `Muse AI` (Discord displays the application name as the Rich Presence title).
3. Copy the **Application ID** from **General Information**. No bot token and no Art Asset uploads are required.

### 2. Install & Configure (`~/.muse-rpc.json`)

Clone the repo and install dependencies:

```bash
git clone https://github.com/kitzure/muse_discord_rpc.git ~/muse-discord-rpc
cd ~/muse-discord-rpc
pip3 install pypresence psutil
```

Create `~/.muse-rpc.json` (kept outside git so personal settings work identically on macOS and Windows):

```json
{
  "client_id": "YOUR_APPLICATION_ID_HERE"
}
```

Optional fields in `~/.muse-rpc.json`:

```json
{
  "client_id": "YOUR_APPLICATION_ID_HERE",
  "bot_name": "Muse AI",
  "timezone": "HKT",
  "idle_static": true,
  "clear_when_idle": false,
  "small_image": "https://raw.githubusercontent.com/kitzure/muse_discord_rpc/main/muse-logo.png",
  "images": {
    "idle": "https://example.com/custom-idle.png",
    "working": "https://example.com/custom-working.gif"
  }
}
```

*(You can also pass `DISCORD_MUSE_CLIENT_ID` via environment variable instead of `client_id`.)*

### 3. Auto-Start on Login

#### Windows (Silent `pythonw.exe` background service)

Run in PowerShell from the cloned folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
```

- When elevated (Administrator), registers the `MuseDiscordRPC` logon Scheduled Task.
- When non-admin, creates a Startup folder `.lnk` launching `pythonw.exe muse_rpc.py` directly (zero `cmd.exe` window flash).
- To uninstall: `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Uninstall`

#### macOS (LaunchAgent)

Because `muse_rpc.py` includes `MuseActivityTracker` built-in, only a single LaunchAgent (`com.muse-discord-rpc.plist`) is needed:

```bash
cp com.muse-discord-rpc.plist ~/Library/LaunchAgents/
# Edit ~/Library/LaunchAgents/com.muse-discord-rpc.plist to set YOURNAME (and optional DISCORD_MUSE_CLIENT_ID)
launchctl load ~/Library/LaunchAgents/com.muse-discord-rpc.plist
```

## Diagnostics & Live Testing

```bash
# Inspect detected Muse processes, native paths, and live agent_activity once
python3 muse_activity.py --once
python3 muse_rpc.py --once

# Push a specific mode to Discord for N seconds to verify GIF playback
python3 muse_rpc.py --test-mode working 15
python3 muse_rpc.py --test-mode idle 10
```

> **Discord Animated GIF Settings:** If GIFs appear frozen in Discord desktop, make sure Discord is focused and check **User Settings → Accessibility**:
> - **Enable Reduced Motion** = **OFF**
> - **Automatically play GIFs when Discord is focused** = **ON**

## Manual Overrides (Optional)

Override automatic detection temporarily from the CLI or an assistant task:

```bash
python3 set_status.py working "SoundSense Round 4"
python3 set_status.py learning "Kotlin coroutines"
python3 set_status.py waiting "Parallel research"
python3 set_status.py approval "Deploy confirmation"
python3 set_status.py done "SoundSense Round 4"
python3 set_status.py idle                         # return to automatic detection

# Set only the second card line for N seconds (default 120s)
python3 set_activity.py "Comparing 12 listings..." 300
python3 set_activity.py clear
```

## Persona Name & Timezone Detection

- **Persona name:** Resolved in order from `bot_name` in `~/.muse-rpc.json` → `~/.muse-bot-name` → Muse's native identity cache (`com.meta.endo.plist` `hatch_identity_cache` / `avatar-manifest.json`) → Discord application name.
- **Timezone label:** Resolved from `timezone` in `~/.muse-rpc.json` → `~/.muse-timezone` → system timezone short label (e.g. `HKT`, `PST`, never raw numeric `UTC+0800`).

## Files

| File | Purpose |
|---|---|
| `muse_rpc.py` | Cross-platform Discord RPC daemon with built-in `MuseActivityTracker`, `~/.muse-rpc.json`, `--once`, and `--test-mode` |
| `muse_activity.py` | Cross-platform strictly Muse-only signal detector (`MuseActivityTracker`, `--once` CLI, optional standalone watcher) |
| `set_status.py` | Atomic manual mode override (`idle`, `working`, `learning`, `chatting`, `waiting`, `approval`, `done`) |
| `set_activity.py` | Atomic temporary second-line override (`activity.json`) |
| `install_windows.ps1` | Silent Windows installer (`pythonw.exe` Scheduled Task or Startup `.lnk`) |
| `com.muse-discord-rpc.plist` | macOS LaunchAgent template for `muse_rpc.py` |
| `com.muse-activity.plist` | Optional macOS LaunchAgent template for standalone `muse_activity.py` |
| `muse-logo.png`, `assets/` | Hosted official Muse corner badge, static stills, and animated activity GIFs |

## Requirements

- macOS or Windows 10/11 with Python 3.9+ (`pip install pypresence psutil`)
- Discord desktop app running on the same machine
- A free Discord Application ID

## License

MIT — see [`LICENSE`](LICENSE).
