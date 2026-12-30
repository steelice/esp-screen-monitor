# Spec: Work Monitor

A desk display for Claude Code status and pull requests, on an ESP32 with a 3.2" screen.

| | |
|---|---|
| Version | 0.1, draft |
| Date | 2026-11-18 |
| Predecessor | `claude-esp32bar`, an earlier unpublished project (TTGO T-Display + Home Assistant) |
| Related documents | [ARCHITECTURE](ARCHITECTURE.md) · [PROTOCOL](PROTOCOL.md) · [UI](UI.md) · [HARDWARE](HARDWARE.md) · [TRANSPORTS](TRANSPORTS.md) |

---

## 1. Why

The goal is a portable version of `claude-esp32bar` to take on trips. Home
Assistant is not reachable there, and the Wi-Fi keeps changing: hotels, offices,
guest networks with a captive portal and client isolation. So the device
**depends on neither HA nor Wi-Fi**. The laptop prepares the data and sends it
over the USB cable that also powers the board.

The travel version came first; a "home" version with Wi-Fi and possibly HA
follows. The architecture allows for that: the transport is replaceable and the
protocol is the same (see [ARCHITECTURE §7](ARCHITECTURE.md#7-towards-the-home-version)).

What is new compared to the predecessor:

| | claude-esp32bar | work-monitor |
|---|---|---|
| Screen | 1.14", 240×135, landscape | 3.2", 240×320, **portrait**, touch |
| Data source | HA (buffer) + direct `POST /event` | **agent on the laptop**, no HA |
| Transport | Wi-Fi | **USB serial**; radio builds add Wi-Fi (TCP) and/or Bluetooth LE ([TRANSPORTS](TRANSPORTS.md)) |
| Time | NTP | **from the laptop**, in every snapshot |
| Claude sessions | one per source | **several in parallel** |
| "What it is doing" | status only | status + **the tool and its argument** |
| PRs | none | **my open ones + waiting for my review** |
| Traffic light | external SK6812 | **on screen** + the on-board RGB LED |

## 2. Terms

- **Device.** The LCDwiki E32R32P board (ESP32-32E, ST7789 240×320, XPT2046 touch).
- **Agent** (`wm-agent`). A background process on the laptop. Collects the data,
  builds the snapshot and sends it to the device.
- **Hook** (`wm_hook.py`). A script Claude Code runs on its events. Writes the
  session state to a file and exits right away.
- **Statusline wrapper** (`wm_statusline.py`). The Claude Code status line
  script. Limits, model, context and cost come from it.
- **Session.** One running Claude Code process, identified by `session_id`.
- **Snapshot.** The complete state for the screen, one JSON object. The agent
  always sends the whole snapshot, never deltas.
- **Traffic light.** The aggregated status indicator: 🔴 waiting for you · 🟡 working ·
  🟢 idle · ⚫ no data.

## 3. Scope

**In the MVP:**
- upper part of the screen: the Claude block (traffic light, current action, sessions, 5 h and 7 d limits);
- lower part of the screen: the PR block ("mine" and "to review" counters, top 3 to review);
- the USB serial link, the agent under launchd, hooks and the statusline wrapper;
- a clear indication of a lost link;
- one physical button (BOOT): hold for deep sleep, press to wake up.

**Not in the MVP** (see [§8](#8-backlog-after-the-mvp)): touch UI, sound,
Wi-Fi, BLE, HA, battery, OTA, opening a PR by tapping it.

## 4. User stories

- **US-1. A glance at the desk.** Within a second I see whether Claude is
  working, whether it is waiting for me and how much of the limits is left,
  without switching windows and without `/usage`.
- **US-2. Several sessions.** Two or three Claude Code instances run in
  different projects. The light is red if **at least one** is waiting for an
  answer, and I can see which one.
- **US-3. What it is doing now.** I see the project and the action, for example
  `Bash: pio run -e e32r32p` or `Edit ui.cpp`, and how long the current status
  has lasted.
- **US-4. Reviews.** I see how many of my PRs are open, how many PRs wait for my
  review, and the titles of the nearest ones.
- **US-5. Honesty.** The laptop is closed, the cable is unplugged or the agent
  has crashed. The screen clearly says there is no link and doesn't pass old
  data off as fresh.
- **US-6. A new hotel.** Nothing to set up: plug the cable in and it works.

## 5. Functional requirements

### 5.1. Claude block (FR-C)

| ID | Requirement |
|----|-----------|
| FR-C1 | **Traffic light.** The color is the aggregated status of all live sessions with the priority `waiting` > `working` > `idle`. No live sessions: all lamps are off (`off`). Otherwise exactly one lamp is lit. |
| FR-C2 | **Focus session.** The big block shows the session with the highest status priority; on a tie, the most recently updated one. It shows the status in large type, the project (`basename(cwd)`), the action detail (FR-C3) and the time in the current status. |
| FR-C3 | **Action detail.** Taken from the latest hook: `PreToolUse` → `<tool>: <argument>` (for Bash the `description` field if present, otherwise the start of `command`; for Edit/Write/Read the file name; for Grep/Glob the pattern; for Task/Agent the `description`; for MCP `server/tool`). `PermissionRequest` → `approve: <tool>`. `Notification` → the notification text. `UserPromptSubmit` → `thinking…`. `Stop` → `done`. |
| FR-C4 | **5 h and 7 d limits.** Each window shows a fill bar, a percentage, a color by threshold (<50 green, ≥50 yellow, ≥80 orange, ≥95 red), a marker for the elapsed share of the window (as in claude-esp32bar) and a countdown to the reset. |
| FR-C5 | **Reset window.** If `now ≥ resets_at`, the window has already reset but there has been no new API response yet. Show 0 % in gray with the caption `reset` rather than the stale percentage. |
| FR-C6 | **Model, context, cost** of the focus session in one small line. Below it, a context fill bar as wide as the text; the color goes smoothly from green through yellow (50 %) and orange (75 %) to red (≥ 90 %, auto-compaction is near). If the context is unknown, there is no bar. |
| FR-C7 | **Other sessions.** A row of "● project" chips in the status color, up to 3, then `+N`. With a single session the row is empty. |
| FR-C8 | **The Notification "nudge".** The "Claude is waiting for your input" notification after 60 s of inactivity is `idle`, not `waiting` (logic carried over from claude-esp32bar). Only real requests for attention are red: `PermissionRequest` and other `Notification` events. |
| FR-C9 | **Stale sessions.** `SessionEnd` removes the session. A session with no events for more than 30 min in `working`/`waiting`, or for more than 2 h in `idle`, no longer counts as live. The agent deletes files older than 24 h. |
| FR-C10 | **No Pro/Max, or no API response yet.** The bars show `--`, everything else works. |
| FR-C11 | **Several accounts** (say, one Pro and one Max subscription). Limits are stored per account. The account is determined by `CLAUDE_CONFIG_DIR` (`default` without it). The screen shows the limits of the focus session's account; with more than one account, an account label is shown on the right of the session row (`max` / `pro`, set in the config). |

### 5.2. PR block (FR-P)

| ID | Requirement |
|----|-----------|
| FR-P1 | The **"mine"** counter: open PRs I authored. Drafts count; this is configurable. |
| FR-P2 | The **"to review"** counter: open PRs where my review is requested. "Only me personally" or "me and my teams" is configurable. |
| FR-P3 | A **list** of up to 3 PRs waiting for my review, freshest first: `repo#number`, the title (cut to the width) and the age (`5h`, `2d`). If there is nothing to review, my own PRs are shown. |
| FR-P4 | **Freshness.** The block header shows the age of the data. On a polling error the last data stays on screen with an error mark (`auth`, `net`, `rate`). Data older than 15 min is dimmed. |
| FR-P5 | Polling interval 120 s (configurable); on errors, exponential backoff up to 10 min. |
| FR-P6 | **Replaceable provider.** The `github` provider (default) works through the `gh` CLI (Q1). `stub` is obviously fake data (`stub#1 …`) for a demo without GitHub. `none` hides the block. |
| FR-P7 | Scope filter: which organizations and repositories count. It keeps personal PRs from mixing with work ones. Set with GitHub search qualifiers in the query strings (`org:…`, `repo:…`). |
| FR-P8 | **Ready to merge.** Next to the "mine" counter, after a slash and in green, the number of my PRs that can be merged: `6/1`; with 0 it is just `6`. Ready = not a draft, approved (`reviewDecision = APPROVED`; where reviews are not required, the latest reviews contain an approval and no "changes requested") and GitHub allows the merge (`mergeStateStatus` CLEAN or HAS_HOOKS: no conflict, the branch is not behind, checks are green). |

### 5.3. The screen as a whole (FR-U)

| ID | Requirement |
|----|-----------|
| FR-U1 | Portrait 240×320. A 180° rotation is set by a build flag (`DISPLAY_ROTATION`). |
| FR-U2 | **Header:** the Slack alert (FR-D2) and the meeting (FR-D1). No clock (the laptop has one). On the left, a minimal link glyph (Wi-Fi bars or a USB plug) and the battery: a filled "can" and a percentage; on the cable, a green can with a bolt. On a link problem, a red `NO LINK` replaces the link glyph (FR-U3), and `NO HOST` before the first snapshot; the battery stays. |
| FR-U3 | **Lost link.** After 30 s without snapshots the header shows `NO LINK`, the data is dimmed (gray) and the traffic light goes out. After 10 min without a link the backlight drops to 10 %. When the link is back, everything recovers by itself. |
| FR-U4 | **Waiting screen.** Until the first snapshot after boot, the screen shows the name, the firmware version and "waiting for host…". |
| FR-U5 | **BOOT button** (IO0): **sleep while being carried.** Hold for ≥ 1 s: the screen goes dark at once (you can let go), Wi-Fi turns off, and after the release the board enters ESP32 deep sleep. Pressing BOOT (or RESET) wakes it: the board boots from scratch (`rst: deepsleep` in `hello`), and the agent reconnects and sends a snapshot by itself. The press that woke the board doesn't put it back to sleep. The button doesn't change the brightness, and there is no info screen: everything it showed is in `hello` (UI.md §6). |
| FR-U6 | The **on-board RGB LED** mirrors the traffic light dimly. Can be turned off by a flag. The LED is on the back of the board, so it works as a halo. |
| FR-U7 | Only changed zones are redrawn, without flicker and without clearing the whole screen on each update. |
| FR-U8 | Countdowns, "time in status" and data ages advance on the device by themselves (every second or minute), without new snapshots. |
| FR-U9 | **Brightness on battery.** Without the cable the backlight is at 40 % and stays there (no timed dimming). With the cable plugged in it is 100 % (UI.md §6). |

### 5.4. Link (FR-L)

| ID | Requirement |
|----|-----------|
| FR-L1 | USB serial, 115200 8N1, UTF-8, one JSON line per message. The format is described in [PROTOCOL](PROTOCOL.md). |
| FR-L2 | The agent sends a snapshot on every change (150 ms debounce) and a keepalive every 10 s even if nothing changed. |
| FR-L3 | The device sends `hello` at boot and in response to `ping`, and `ack` for every snapshot. |
| FR-L4 | **Self-healing.** After the cable is reconnected, the agent restarts, the device resets or the laptop wakes from sleep, the link recovers in ≤ 5 s with no user action. |
| FR-L5 | The device ignores lines that don't parse as JSON, as well as unknown fields and types. It writes its own debug log to the same port as lines that don't start with `{`. |
| FR-L6 | The transport is abstracted: the same JSON lines go over USB, over TCP on Wi-Fi and over Bluetooth LE ([TRANSPORTS](TRANSPORTS.md)). |
| FR-L7 | **Wi-Fi** (the `e32r32p-wifi` build). Paired once over USB (`scripts/wifi.sh add <network>`): up to 4 networks and the key in the board's NVS, the address and the key in `~/.config/work-monitor/device.json`. The board announces `work-monitor-XXXX.local` (mDNS) and accepts one TCP client on :7777; snapshots are accepted only after an HMAC answer to its `nonce`. If the board is paired, the agent tries Wi-Fi first, then USB; unplugging the cable while Wi-Fi is up changes nothing. When snapshots arrive over Wi-Fi, the header shows a signal glyph. In a new place, use `scripts/wifi.sh here`: it takes the network the Mac is on now (if macOS hides the name, you pick it from the known networks; the password comes from the Keychain, an open network needs none) and checks that the Mac can see the board. |
| FR-L8 | **Bluetooth LE** (the `e32r32p-ble` and `e32r32p-wifi-ble` builds). The board is a GATT peripheral `work-monitor-XXXX` with one central; lines are split into MTU-sized chunks. On the Mac there is a Swift bridge (`host/ble`, with its own LaunchAgent and Bluetooth permission) that gives the agent a Unix socket. The pairing key and HMAC are the same as for Wi-Fi (`scripts/ble.sh pair` for a build without Wi-Fi). Order of links in the agent: Wi-Fi → BLE → USB; a failed BLE attempt doesn't keep USB from connecting. The header shows the Bluetooth rune. |
| FR-L9 | **One radio per boot** (the `e32r32p-wifi-ble` build, the default). The board has both Wi-Fi and BLE but turns on one of them, so the other takes no memory. One command over USB switches them without reflashing: `scripts/radio.sh wifi\|ble` (the board restarts, ~6 s; when switching to BLE the pairing key is set automatically if missing). On a board in BLE mode, `wifi.sh here` switches it to Wi-Fi itself; if the Mac can't see the board over Wi-Fi (client isolation), it suggests `radio.sh ble`. The agent first tries the radio the board reported in its last `hello`. |

### 5.5. Agent (FR-A)

| ID | Requirement |
|----|-----------|
| FR-A1 | Runs as a LaunchAgent: starts at login, is restarted after a crash. |
| FR-A2 | Runs as a single instance (lock file). |
| FR-A3 | Finds the port automatically by the CH340 USB VID:PID (`1A86:7523`). A path can be set in the config. The port is opened without toggling DTR/RTS. |
| FR-A4 | Reads the hook and statusline state files every 250 ms and builds the Claude block. |
| FR-A5 | Polls the PR provider in a separate thread, so slow network requests don't hold up the Claude block. |
| FR-A6 | CLI: `wm-agent run` (daemon), `wm-agent snapshot` (prints the current JSON, no device needed), `wm-agent ports` (list ports), `wm-agent send <file.json>` (send a fixture). |
| FR-A7 | The port is released before flashing: `scripts/flash.sh` stops the agent, flashes the board and starts the agent again. |
| FR-A8 | The log goes to `~/Library/Logs/work-monitor/agent.log` with rotation (1 MB × 3). |

### 5.6. Claude Code integration (FR-H)

| ID | Requirement |
|----|-----------|
| FR-H1 | The hook is attached to `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Notification`, `Stop`, `StopFailure`, `SessionEnd`. The event-to-status mapping is in [ARCHITECTURE §3.1](ARCHITECTURE.md#31-the-wm_hookpy-hook). |
| FR-H2 | The hook **never** gets in Claude Code's way: it always exits with code 0, takes < 50 ms, doesn't touch the network and only writes a file. |
| FR-H3 | The statusline wrapper **doesn't take over** an existing status line. It saves the metrics, passes the same stdin to the original command and prints that command's output. |
| FR-H4 | The installer adds hooks to `~/.claude/settings.json` without overwriting existing ones, and can remove exactly its own entries. |

### 5.7. Work context in the header (FR-D)

| ID | Requirement |
|----|-----------|
| FR-D1 | **Next meeting.** From the macOS system calendar (Google Workspace can be synced into it). A meeting is a timed event (not all-day) that I haven't declined, that isn't "free", that has at least one participant besides me, and that is not from a subscribed calendar (holidays) or birthdays. Before it starts: a countdown to the nearest one starting within 12 h. While it is on, there is no title (you know which one it is): a large progress bar across the free width of the header and the time left until the end (for the first 5 min the bar is red: time to join). Once it ends, the next one appears at once. Overlaps (rare): an accepted meeting beats a tentative one, then the one that started later wins, so a meeting inside a long block (an offsite) covers the block and then gives way to it again. The list of calendars, the minimum number of participants and the horizon are configurable. Calendar access is granted once in a macOS system dialog. |
| FR-D2 | **Slack alert.** If the Slack Dock icon shows a number (direct messages and mentions), the header shows an orange `S6`. A "•" dot (only unread channels) is not a reason to alert. No tokens and no Slack app approval. "DMs only" or "VIP only" can't be told apart, see Q11. |

## 6. Non-functional requirements

| ID | Requirement |
|----|-----------|
| NFR-1 | Latency from a Claude Code event to the screen ≤ 1 s, target ~0.3 s. |
| NFR-2 | The Claude block works without internet and without Wi-Fi. The PR block needs internet only on the laptop. |
| NFR-3 | No GitHub or Claude credentials on the device. Only `gh` on the laptop holds the GitHub token, and the agent doesn't read it. (Radio builds do keep the Wi-Fi passwords and the pairing key in NVS, [TRANSPORTS §4](TRANSPORTS.md#4-security).) |
| NFR-4 | No data leaves the laptop except to the display itself and in the PR provider API requests the user makes anyway. |
| NFR-5 | The agent uses < 1 % CPU on average and < 50 MB RAM. **Measured 2026-11-18:** board connected, active work in Claude Code: 0.35 % CPU; board disconnected: 0.006 %; memory ~25 MB. |
| NFR-6 | Works on a corporate laptop: no root, kexts or third-party drivers (macOS has a built-in CH340 driver). Needs Python ≥ 3.11; the only dependency is `pyserial`. |
| NFR-7 | The firmware is built with PlatformIO (pioarduino, arduino-esp32 3.x). Builds = transports: `e32r32p` (USB only, radio off), `e32r32p-wifi` (USB + Wi-Fi), `e32r32p-ble` (USB + BLE), `e32r32p-wifi-ble` (default: Wi-Fi or BLE, one per boot, FR-L9); `scripts/flash.sh usb\|wifi\|ble\|all`. Partition table: `min_spiffs.csv`. |
| NFR-8 | Documentation, code and code comments are in English. |

## 7. Phases and acceptance criteria

### Phase 0. Bring-up
- [ ] The skeleton firmware builds and uploads over USB-C, and the port is detected on the laptop (`wm-agent ports`).
- [ ] Color test (`DISPLAY_TEST=1`): the colors are right, the inversion is set correctly, the orientation is portrait.
- [ ] The layout (the zones from [UI](UI.md)) looks well proportioned with fixtures on the real screen.
- [ ] The PWM backlight, the RGB LED (R/G/B) and the BOOT button work.
- [ ] It is known whether the board resets when the port is opened with `dtr=rts=False` on macOS. The result is recorded in [HARDWARE](HARDWARE.md).
- [ ] A 4 KB line reaches the device intact (`python -m wm_agent send --big`).

### Phase 1. Protocol and screen with fixtures
- [ ] The device parses a snapshot per [PROTOCOL](PROTOCOL.md) and answers with an `ack` carrying the render time.
- [ ] All [UI](UI.md) zones render from `host/fixtures/*.json`: waiting, working, idle, no data, PR error, long strings, Cyrillic in a PR title.
- [ ] Countdowns and "time in status" tick without new snapshots.
- [ ] A lost link (FR-U3) is handled both when the cable is unplugged and when the sender stops.
- [ ] Rendering an unchanged snapshot doesn't redraw the screen; there is no flicker.

### Phase 2. Live Claude data
- [x] The hook and the statusline wrapper are installed (2026-11-18, on two Macs); existing hooks and status lines keep working as before.
- [x] The agent runs under launchd; `wm-agent snapshot` reflects real sessions.
- [ ] Two parallel sessions: the traffic light and the focus follow FR-C1 and FR-C2. A permission request turns the light red in ≤ 1 s.
- [ ] The limits match `/usage`, the marker and the countdown are correct, a reset window follows FR-C5.

### Phase 3. PRs
The `github` provider has been running since 2026-11-18: under launchd, `gh` is
found and reads its token from the Keychain; a poll takes ~2 s
(`PR poll ok: mine=7 review=6`).
- [ ] The counters match the provider's web interface. (The query is the same as in GitHub search; compare by eye.)
- [ ] With the network off, the data stays, and the screen shows the `net` mark and a growing age. (Provider: unreachable proxy → `net`, checked 2026-11-18; the screen is still to be checked.)
- [ ] A bad token gives the `auth` mark and the agent doesn't crash. (Provider: `GH_TOKEN=bogus` → `auth`, checked 2026-11-18; the screen is still to be checked.)

### Phase 3a. Meeting and Slack in the header
Done 2026-11-18: the calendar helper got its access, the agent picks meetings
from a real calendar, the Slack badge is read.
- [x] The calendar helper works under launchd; access is granted in a single system dialog.
- [x] Meeting selection on a real calendar: holidays, all-day events, solo blocks and declined events are filtered out.
- [ ] The countdown in the header matches the calendar and is orange at ≤ 5 min; a running meeting shows the progress bar and the time left, and the next one follows right after it ends. (Renders with fixtures; still to be checked live.)
- [ ] `S6` appears and disappears together with the Slack badge within ~15 s.

### Phase 5. Wi-Fi (the `e32r32p-wifi` build)
- [x] Both builds compile; the Wi-Fi build without a configured network works over USB as before (2026-11-19).
- [x] Agent: TCP link, HMAC, "Wi-Fi, then USB" selection, IP update from `net`; tests with a fake board.
- [x] Pairing on a real board (`scripts/wifi.sh add`), snapshots over Wi-Fi (2026-11-19, after granting Python the Local Network permission).
- [x] Unplug the cable (board on battery): the data keeps coming; plug it back in: the board doesn't restart (2026-11-19, see "Verified" in TRANSPORTS §2.2).
- [ ] The signal glyph in the header: check by eye.
- [ ] Other networks: phone hotspot, office, hotel ([TRANSPORTS §6](TRANSPORTS.md#6-where-wi-fi-will-not-work)). Hotel (2026-11-24): the board joins the open network but the Mac can't see it because of client isolation; the way out is USB or BLE.

### Phase 4. Ready to travel
- [ ] An "all day" run: laptop sleep and wake, cable reconnects, laptop reboot. Everything recovers by itself.
- [ ] Installation on a clean laptop with one command, `host/install.sh`; removal with `host/uninstall.sh`.
- [ ] README: installation, flashing, diagnostics.

## 8. Backlog (after the MVP)

Roughly in order of value:
1. **Sound** on the transition to `waiting`: a short beep through DAC IO26 and the FM8002E amplifier, enabled by a flag.
2. **Touch**: tapping the PR zone opens a page with all PRs, tapping the header changes the brightness, tapping a PR opens it in the laptop's browser (an `input` message → agent → `open <url>`).
3. **Status of my PRs**: approved, changes requested, CI red, as icons next to the rows. The ready-to-merge counter is already there (FR-P8).
4. **Night mode**: brightness by the laptop's clock.
5. **Home version**: Wi-Fi v1 is done (FR-L7); next are TLS-PSK, OTA over Wi-Fi and an agent-to-HA bridge. The plan is in [TRANSPORTS §7](TRANSPORTS.md#7-roadmap).
6. **BLE transport**: v1 is done and verified on the board (FR-L8), the radio is switched by a command (FR-L9); next are `radio` / `wifi here` without a cable and battery drain over BLE ([TRANSPORTS §7](TRANSPORTS.md#7-roadmap)).
7. **Battery**: ~~percentage in the header~~ (done: `power.cpp`; the cable is detected by the RX line from the CH340), ~~auto-dimming on battery~~ (FR-U9), ~~sleep by button~~ (FR-U5; the sleep current hasn't been measured, see HARDWARE §3.13), calibrating the curve with a full discharge. `bat_mv`/`bat_pct`/`usb_pwr` are in `hello`. 2026-11-19: 3820–3890 mV on battery (the ×2 divider is plausible); on USB without a battery ~4.1–4.2 V, which is the charger output on an empty connector, not a battery.
8. An LVGL interface (if we hit the limits of Arduino_GFX, see [ARCHITECTURE D3](ARCHITECTURE.md#5-decisions)).
9. OTA through the agent: flashing over the same serial link without `pio`.

## 9. Open questions

| # | Question | What depends on it | Status |
|---|---|---|---|
| Q1 | Where the PRs live | Provider and authorization | **Resolved:** GitHub, through the `gh` CLI (`gh api graphql`). On a machine without `gh`, use `stub` or `none` |
| Q2 | 3.2" 240×320 screen (8.13 cm) | Driver and layout | Assumed by default: E32R32P |
| Q3 | Touch in the MVP | Scope of phase 1 | Assumed: no, only the BOOT button |
| Q4 | How many parallel sessions | The sessions zone | Assumed: up to 3 chips plus `+N` |
| Q5 | Subscription | Limits | **Resolved:** both Pro and Max provide `rate_limits`. With one account per machine, labels are not shown; FR-C11 covers two accounts on one machine |
| Q6 | Laptop OS and restrictions | Running the agent | **Resolved:** macOS, no restrictions → launchd |
| Q7 | Language of the captions | Fonts | Assumed: short English captions, Cyrillic supported in the data |
| Q8 | Arduino_GFX or LVGL | Phase 1 | Assumed: Arduino_GFX |
| Q11 | Slack: alert only on DMs and messages from VIPs | FR-D2 | **Resolved for now:** the number on the Dock icon (DMs + mentions). Telling DMs and VIPs apart takes a Slack token (the app must be approved by the workspace admin) or reading the macOS notification database (the agent needs Full Disk Access). Both were judged too costly for a corporate laptop |

Q9 (deadline) and Q10 (repository) were project-management questions and are closed.
