# Muse AI — Discord Rich Presence (macOS & Windows)

Shows what Muse is doing on your Discord profile while **Muse** is open on your **Mac** (`Muse.app`) or **Windows PC** (`Muse.Root.exe`), and clears automatically when Muse closes.

![Muse AI Rich Presence on Discord](card-hkt.png)

*(The screenshot above shows a custom Felyne avatar — by default this repo ships with the official Muse avatar, and you can tell Muse to export and switch to your own avatar below!)*

- **Strictly Muse-only:** Driven exclusively by Muse's own native run-state and logs — **never** hijacked by Claude Code, Antigravity, Codex, Xcode, VS Code, or local builds. Works even when Muse is doing phone, Google Drive, cloud, or subagent tasks that never touch your PC files.
- **Static when idle, animated when busy:** Shows a still avatar while Ready / Idle / Sleeping, and switches to looping animated GIFs whenever Muse is working, responding, making something, waiting on subagents, awaiting approval, or celebrating a finished turn.
- **Zero setup needed:** Ships with a built-in public `Muse AI` Discord RPC app ID and HTTPS-hosted official Muse avatars + corner badge (`muse-logo.png`) — no Discord Developer Portal or image uploads required.

---

## Easiest Setup: Just Tell Muse (or Your AI)

Don't want to run commands or edit files yourself? Just paste this into **Muse** (or Claude Code / Antigravity):

> **Prompt to paste into Muse:**
>
> Set up `https://github.com/kitzure/muse_discord_rpc` on this computer for me:
> 1. Clone it to `~/muse-discord-rpc`.
> 2. Run the one-command silent installer for my OS (`powershell -ExecutionPolicy Bypass -File .\install_windows.ps1` on Windows, or `chmod +x ./install_macos.sh && ./install_macos.sh` on macOS) — no Discord Developer Portal setup is needed since it ships with a built-in `Muse AI` app ID.
> 3. Verify it with `python muse_rpc.py --once` and confirm Discord connects cleanly.

---

## Use Your Own Custom Muse Avatar (Ask Muse to Export & Switch It!)

If you customized your Muse character/avatar (like the Felyne in the screenshot above) and want **your own avatar** on Discord instead of the default Muse avatar, just paste this into **Muse**:

> **Prompt to paste into Muse:**
>
> Export my custom Muse avatar animations for `muse_discord_rpc` and switch my Discord Rich Presence to use them:
> 1. Export a static still PNG (or WebP) for `idle`, plus looping animated GIFs (`GIF89a`, ~256×256, `<= 1 MB` each) for `working`, `learning`, `waiting`, `approval`, and `done`.
> 2. Upload them to a public GitHub repo (for example `<my-github>/muse-avatar-assets`) or another direct HTTPS image host — Discord only animates external `https://...gif` URLs, not uploaded Art Assets.
> 3. Update `~/.muse-rpc.json` with my persona name (`bot_name`) and the `images` URLs for each mode, keeping all personal URLs in `~/.muse-rpc.json` (outside the `muse_discord_rpc` git repo).
> 4. Restart the Muse Discord RPC background service and verify the new image URLs with `python muse_rpc.py --once`.

---

## Manual Quick Start (One Command — No Discord Portal Setup)

```bash
git clone https://github.com/kitzure/muse_discord_rpc.git ~/muse-discord-rpc
cd ~/muse-discord-rpc
```

#### Windows (Silent `pythonw.exe` — zero `cmd.exe` window)

```powershell
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
```

- Installs `pypresence` & `psutil` and starts `muse_rpc.py` silently via `pythonw.exe`.
- Uses a Scheduled Task (`MuseDiscordRPC`) when run as Administrator, or a Startup folder `.lnk` shortcut when non-admin.
- Uninstall: `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Uninstall`

#### macOS (Automatic LaunchAgent — zero plist editing)

```bash
chmod +x ./install_macos.sh
./install_macos.sh
```

- Installs `pypresence` & `psutil`, detects your `python3` path and `$HOME`, generates `~/Library/LaunchAgents/com.muse-discord-rpc.plist`, and loads it immediately.
- Uninstall: `./install_macos.sh --uninstall`

---

## Modes & Native Signals

| Native Muse `agent_activity` | RPC Mode | Default Card State | Public Avatar (`assets/avatar/activities/`) |
|---|---|---|---|
| `idle` | `idle` | `Ready` → `Idling...` (15m) → `Sleeping...` (30m) | `stills/muse-avatar-idle.png` *(static)* |
| `working` | `working` | `Since HH:MM <TZ>` (or `Working on <task>`) | `muse-avatar-working.gif` *(animated)* |
| `compacting` | `working` | `Thinking... - since HH:MM <TZ>` | `muse-avatar-working.gif` *(animated)* |
| `responding` / `composing` | `chatting` | `Responding...` | `muse-avatar-working.gif` *(animated)* |
| `making_something` | `learning` | `Making something - since HH:MM <TZ>` | `muse-avatar-making-something.gif` *(animated)* |
| `waiting_for_subagents` | `waiting` | `Waiting for subagents - since HH:MM <TZ>` | `muse-avatar-waiting-for-subagents.gif` *(animated)* |
| `needs_approval` | `approval` | `Waiting for approval - since HH:MM <TZ>` | `muse-avatar-connecting.gif` *(animated)* |
| busy → `idle` / turn finished (35s) | `done` | `Done - since HH:MM <TZ>` (`Finished!`) | `muse-avatar-milestone-level-up.gif` *(animated)* |

`auto_idle` (`Idling...` after 15 minutes without input, `Sleeping...` after 30 minutes — customizable via `idle_minutes` and `sleep_minutes` in `~/.muse-rpc.json`) applies **only** when Muse itself is `idle`, so stepping away from the keyboard never cuts off active Muse tasks or background subagents.

### How Muse-Only Detection Works

`muse_rpc.py` runs `MuseActivityTracker` built-in (polling every 5s and sending `SET_ACTIVITY` to Discord only when the payload changes, plus a 120s keepalive):

- **Windows (`Facebook.Muse` / `Muse.Root.exe`):** Reads `LocalState\run.json` (`context.agent_activity`, `voice_call`, `node_commands`) and `LocalState\logs\debug.jsonl` (`[Chat] task_status` and turn-finished events) across Main chat, side chats, phone/cloud tools, and subagents.
- **macOS (`Muse.app` / `com.meta.endo`):** Reads `com.meta.endo` live preferences (`endo_previous_run_context.agent_activity`, `voice_call`, `node_commands` via CoreFoundation / `~/Library/Preferences/com.meta.endo.plist`) plus `~/Library/Caches/com.meta.endo/HatchEmbedDurableCache/chat-main-transcript.json` (`isTextStreaming`).

---

## Configuration (`~/.muse-rpc.json`, Optional)

Works out of the box with zero config. Create `~/.muse-rpc.json` (kept outside git) only if you want to customize the title app ID, persona name, timezone, custom avatar images, or multi-machine behavior:

```json
{
  "client_id": "OPTIONAL_CUSTOM_DISCORD_APP_ID",
  "bot_name": "Muse AI",
  "timezone": "HKT",
  "chat_label": "title",
  "private_label": "Side chat",
  "show_bot_step": true,
  "idle_minutes": 15,
  "sleep_minutes": 30,
  "idle_static": true,
  "clear_when_idle": false,
  "small_image": "https://raw.githubusercontent.com/kitzure/muse_discord_rpc/main/muse-logo.png",
  "images": {
    "idle": "https://example.com/custom-idle.png",
    "working": "https://example.com/custom-working.gif",
    "chatting": "https://example.com/custom-working.gif",
    "learning": "https://example.com/custom-learning.gif",
    "waiting": "https://example.com/custom-working.gif",
    "approval": "https://example.com/custom-working.gif",
    "done": "https://example.com/custom-done.gif"
  }
}
```

- Want a custom card title instead of `Muse AI`? Create a free app at [discord.com/developers/applications](https://discord.com/developers/applications) and pass its Application ID to `install_windows.ps1 -ClientId ...`, `./install_macos.sh <ID>`, or `client_id` in `~/.muse-rpc.json`.
- Set `"clear_when_idle": true` on a secondary machine if you leave Muse open on both Mac and Windows at the same time.
- Persona name falls back automatically from `bot_name` → `~/.muse-bot-name` → Muse's native identity cache (`com.meta.endo.plist` / `avatar-manifest.json`) → Discord app name.

### Side-Chat Detection & Privacy Modes (`chat_label`)

Muse does not save side-chat transcripts to disk, so `muse_activity.py` optionally reads the active chat's title/composer label from Muse's window accessibility tree (skipping message contents entirely) and remembers it across the turn even if you minimize or close the window mid-task:

| `"chat_label"` in `~/.muse-rpc.json` | Example Side Chat (`Google Vids`) | Main Chat | Notes |
|---|---|---|---|
| `"title"` | `Working on Google Vids` / `Finished: Google Vids` | `Working with Muse AI` | Shows exact side-chat title |
| `"private"` | `Working in Side chat` / `Finished in Side chat` | `Working in Main chat` | Never logs or publishes chat titles (customize text via `"private_label"`) |
| `"off"` *(default)* | `Working with Muse AI` / `Finished!` | `Working with Muse AI` | Zero UI inspection |

Switch modes live at any time (hot-reloads within 5 seconds, no daemon restart needed):

```bash
python3 set_status.py label title                   # exact side-chat title ("Working on Google Vids")
python3 set_status.py label private                 # private generic label ("Working in Side chat")
python3 set_status.py label private "Private task"  # custom private label ("Working on Private task")
python3 set_status.py label off                     # disable chat-title labels
```

> **macOS Accessibility note for background LaunchAgents:** Windows UI Automation requires zero permissions. On macOS, a background LaunchAgent needs **System Settings → Privacy & Security → Accessibility** granted to the real Python binary in your plist (e.g. Homebrew `/opt/homebrew/bin/python3.11`, not Apple's `/usr/bin/python3` shim). Run `python3 muse_activity.py --request-accessibility` once to open the macOS prompt.

---

## Diagnostics & Manual Overrides

```bash
# Inspect detected Muse processes, native paths, and live agent_activity once
python3 muse_activity.py --once
python3 muse_rpc.py --once

# Push a specific mode to Discord for N seconds to verify GIF playback
python3 muse_rpc.py --test-mode working 15
python3 muse_rpc.py --test-mode idle 10

# Optional manual overrides
python3 set_status.py working "SoundSense Round 4"
python3 set_status.py idle                         # back to automatic detection
python3 set_activity.py "Comparing 12 listings..." 300
python3 set_activity.py clear
```

> **Discord Animated GIF Settings:** If GIFs appear frozen in Discord desktop, make sure Discord is focused and check **User Settings → Accessibility**:
> - **Enable Reduced Motion** = **OFF**
> - **Automatically play GIFs when Discord is focused** = **ON**

## Files

| File | Purpose |
|---|---|
| `muse_rpc.py` | Cross-platform Discord RPC daemon with built-in `MuseActivityTracker`, `~/.muse-rpc.json`, `--once`, and `--test-mode` |
| `muse_activity.py` | Cross-platform strictly Muse-only signal detector (`MuseActivityTracker`, `--once` CLI, optional standalone watcher) |
| `install_windows.ps1` | One-command silent Windows installer (`pythonw.exe` Scheduled Task or Startup `.lnk`) |
| `install_macos.sh` | One-command macOS installer (auto-generates & loads LaunchAgent, zero manual plist editing) |
| `set_status.py` | Atomic manual mode override (`idle`, `working`, `learning`, `chatting`, `waiting`, `approval`, `done`) |
| `set_activity.py` | Atomic temporary second-line override (`activity.json`) |
| `com.muse-discord-rpc.plist` | macOS LaunchAgent template |
| `com.muse-activity.plist` | Optional macOS LaunchAgent template for standalone `muse_activity.py` |
| `muse-logo.png`, `assets/` | Hosted official Muse corner badge, static stills, and animated activity GIFs |

## Requirements

- macOS or Windows 10/11 with Python 3.9+ (`pip install pypresence psutil`)
- Discord desktop app and Muse desktop app running on the same machine

## License

MIT — see [`LICENSE`](LICENSE).
