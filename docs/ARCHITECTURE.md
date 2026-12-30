# Work Monitor architecture

How it works and why. What exactly is required is in [SPEC](SPEC.md), the wire
format is in [PROTOCOL](PROTOCOL.md).

## 1. Overview

```
┌──────────────────────────────── laptop (macOS) ───────────────────────────────┐
│                                                                               │
│  Claude Code ──(hooks)───────▶ wm_hook.py ─────────┐                          │
│  (N sessions) ─(statusline)──▶ wm_statusline.py ───┤──▶ original statusline,  │
│                                                    ▼    its output goes to    │
│                       ~/.local/state/work-monitor/      Claude Code           │
│                         sessions/<sid>.activity.json                          │
│                         sessions/<sid>.metrics.json                           │
│                         limits/<account>.json                                 │
│  Calendar ──EventKit─▶ wm-calendar ─▶ calendar.json                           │
│                                    │ checked every 250 ms                     │
│  Slack (Dock badge) ──lsappinfo───▶▼                                          │
│   GitHub API ◀── PR thread ── wm-agent (LaunchAgent) ── builds the snapshot   │
│                                    │                                          │
└────────────────────────────────────┼──────────────────────────────────────────┘
                                     │ USB-C: power + CH340C 115200
                                     │ ▼ JSON snapshots   ▲ hello / ack
                           ┌─────────┴─────────┐
                           │ ESP32 E32R32P     │  draws the snapshot; computes
                           │ ST7789 240×320    │  only time by itself:
                           │ USB; Wi-Fi/TCP or │  countdowns, staleness,
                           │ BLE in radio      │  a lost link
                           │ builds            │
                           └───────────────────┘
```

## 2. Principles

1. **Fat agent, thin device.** All logic lives in Python: aggregating sessions,
   choosing the focus, classifying notifications, formatting the detail strings,
   truncation, polling PRs. The firmware parses JSON, draws and keeps time. To
   change behavior, restart the agent instead of reflashing the board. This also
   makes the home version easier: the agent is the same, only the transport
   changes.
2. **Snapshots, not events.** The agent always sends the full state. A lost line,
   a board reset or a reconnect is healed by the next snapshot (keepalive every
   10 s). The device keeps no event log that could get out of sync.
3. **Files as the bus between hooks and the agent.** A hook writes a file and
   exits. The agent doesn't have to be running at that moment, and after a
   restart it reads the current state. Each writer has its own file, so there are
   no races.
4. **Hooks are cheap.** Stdlib only, no network and no locks, always `exit 0`.
   Claude Code must not notice they exist.
5. **The transport is a replaceable layer** on both sides. The same JSON travels
   over serial, over TCP on Wi-Fi and over BLE ([TRANSPORTS](TRANSPORTS.md)).

## 3. Laptop

### 3.1. The `wm_hook.py` hook

One script for all events, one and the same command with no arguments. The event
is taken from the `hook_event_name` field of the JSON on stdin (which also has
`session_id`, `cwd`, `tool_name`, `tool_input`, `message` …). The account is
determined by the `CLAUDE_CONFIG_DIR` environment variable, which the hook
inherits from Claude Code: the `basename` of the directory, or `default` without
the variable. The script is compatible with Python 3.8+ but is run from the
agent's venv.

| Claude Code event | Status | Detail (`detail`) |
|---|---|---|
| `SessionStart` | `idle` | `started` |
| `UserPromptSubmit` | `working` | `thinking…` |
| `PreToolUse` | `working` | `<tool>: <argument>`, see below |
| `PostToolUse` | `working` | unchanged (the event only keeps the session "live") |
| `PermissionRequest` | `waiting` | `approve: <tool>: <argument>` |
| `Notification` | `waiting`, but `idle` for the inactivity "nudge" (FR-C8) | the notification text |
| `Stop` | `idle` | `done` |
| `StopFailure` | `idle` | `error` |
| `SessionEnd` | the session file is deleted | — |

The tool argument (`PreToolUse`), truncated by the agent and not by the hook:

| Tool | What is shown |
|---|---|
| `Bash` | `tool_input.description`, otherwise the first line of `command` |
| `Edit`, `MultiEdit`, `Write`, `Read`, `NotebookEdit` | `basename(file_path)` |
| `Grep`, `Glob` | `pattern` |
| `Task`, `Agent` | `description` |
| `WebFetch` | the domain from `url` |
| `WebSearch` | `query` |
| `mcp__<server>__<tool>` | `<server>/<tool>` |
| other | the tool name only |

The hook writes `sessions/<session_id>.activity.json` atomically (`tmp` +
`os.replace`):

```json
{"sid": "3f9c1a…", "account": "default", "cwd": "/Users/me/src/api",
 "activity": "working", "detail": "Bash: Run unit tests", "event": "PreToolUse",
 "since": 1763472100, "updated_at": 1763472125}
```

`since` is when the status last changed, `updated_at` is the last event of any
kind. Deduplication: if neither the status nor `detail` changed, only
`updated_at` is rewritten, and at most once every 5 s. That way a series of
`PostToolUse` events doesn't turn into a storm of writes.

### 3.2. The `wm_statusline.py` statusline wrapper

Claude Code allows **one** status line, and the user may already have one. So the
wrapper works like `tee`:

1. it reads all of stdin;
2. it writes `sessions/<sid>.metrics.json` (model, context, cost) and
   `limits/<account>.json` (`rate_limits.five_hour` and
   `rate_limits.seven_day`). Limits are shared by the whole account, so there is
   one file per account, and it is rewritten only when the input contains
   `rate_limits`;
3. it runs the original status line and prints its output. The original command is
   stored **verbatim** in `~/.config/work-monitor/statusline-chain.sh` (put there
   by the installer), and the wrapper runs it through `/bin/sh` with the same
   stdin. A separate file avoids escaping nested quotes in `settings.json`, which
   some status lines have plenty of. For manual setup there is `--chain FILE`.
   The timeout is 3 s; if there is no file or the command failed, the wrapper
   prints its own compact line.

The statusline JSON fields in use: `model.display_name`,
`context_window.used_percentage`, `cost.total_cost_usd`,
`rate_limits.{five_hour,seven_day}.{used_percentage,resets_at}`, `session_id`.
See the Claude Code [documentation](https://code.claude.com/docs/en/statusline).

### 3.3. Directories on the laptop

| Path | What is there |
|---|---|
| `~/.local/share/work-monitor/` | installed code (`wm_agent/`, `hooks/`), `venv/` with `pyserial`, the calendar helper `WorkMonitorCalendar.app` and the BLE bridge |
| `~/.config/work-monitor/config.toml` | config (mode 600) |
| `~/.config/work-monitor/statusline-chain.sh` | the original status line command, verbatim |
| `~/.config/work-monitor/device.json` | radio pairing with the board: `name`, `host`, `ip`, `port`, key (mode 600) |
| `~/.local/state/work-monitor/` | state files (`sessions/`, `limits/`, `calendar.json` with mode 600), the bridge socket `ble.sock`, the agent lock |
| `~/Library/Logs/work-monitor/` | logs of the agent (`agent.log`), the calendar helper (`calendar.log`) and the BLE bridge (`ble.log`) |
| `~/Library/LaunchAgents/local.work-monitor.{agent,calendar,ble}.plist` | autostart of the agent, the calendar helper and the BLE bridge |

The installer copies the code instead of running it from the repository, so the
installed agent doesn't depend on where the checkout is or what state it is in.

### 3.4. The `wm-agent` agent

Python ≥ 3.11 (`tomllib` from the stdlib is needed), one dependency: `pyserial`.
Structure:

```
wm_agent/
  __main__.py          CLI: run | snapshot | ports | send | wifi | ble | radio | claude-install | claude-uninstall
  agent.py             main daemon loop, lock, logs
  claude_settings.py   merging hooks/statusline into settings.json and rollback
  config.py            TOML loading + defaults
  snapshot.py          building the snapshot, string truncation, size control
  collectors/
    claude.py          reads sessions/*.json + limits/*.json -> the claude block
    prs.py             provider interface + cache of the last result
    prs_github.py      GitHub through `gh api graphql`
    calendar.py        calendar.json -> the next meeting (§3.7)
    slack.py           the number on the Slack Dock icon (§3.7)
  transport/
    serial_link.py     port discovery, opening, reading/writing lines
    tcp_link.py        Wi-Fi: TCP to the board, .local resolution with a timeout
    ble_link.py        Bluetooth LE: the Unix socket of the Swift bridge (host/ble)
  pairing.py           device.json, key, HMAC, Wi-Fi password from the Keychain
  macwifi.py           the network this Mac is on now (`wifi here`)
```

The loop is event-driven: the agent sleeps in `select()` on the port descriptor
until data arrives or the nearest deadline comes. There is no fixed-step polling
of the port, which matters for the battery.

```
main thread
  no link             -> only look for the port every 2 s (~0.5 ms); Claude files
                         aren't read, PR polling is paused
  port open           -> stay quiet until hello (≤ 3 s), then a full rescan + snapshot
  lines from the port -> hello: rescan + snapshot right away; ack: the link is alive;
                         err: to the log; other: to the log as "device: …"
  every scan_ms       -> stat() files in sessions/ and limits/ (name, mtime, size);
                         JSON is parsed only if something changed or every 30 s
                         (staleness rules depend on time)
  snapshot changed    -> (ignoring now/seq) debounce 150 ms -> send
  10 s without sends  -> send (keepalive)
  port error          -> close, go back to searching
  SIGTERM             -> a self-pipe wakes select(), exit in a fraction of a second
PR thread             -> while the board is connected: every poll_s provider.fetch() -> cache
```

Measurements on an Apple Silicon Mac (2026-11-18): board disconnected: 0.006 %
CPU; connected during active work in Claude Code: 0.35 % (it was 0.9 % when
polling every 50 ms). Most of it is `stat()` on the files 4 times a second. If
more savings are needed, `scan_ms` can be raised to 500: the latency stays under a
second. Memory ~25 MB.

**Choosing the focus and the traffic light** (in `collectors/claude.py`):
1. live sessions = activity files that pass the staleness rules from FR-C9;
2. priority: `waiting`=3, `working`=2, `idle`=1;
3. `light` = the status of the session with the highest priority, or `off` if there are no live ones;
4. `focus` = the session with the highest `(priority, updated_at)`;
5. `sessions` = the rest, sorted the same way, at most 3; the remainder goes to `more`;
6. `limits` = the file of the focus session's account; with no sessions, the
   freshest limits file. The `acct` label is sent only if there is more than one
   account, or if the account has a label in the `[accounts]` config section.

**Serial link** (`serial_link.py`):
- the port is found by VID:PID `1A86:7523` (CH340); with several matches or an
  explicit `serial.port` in the config, the config is used;
- the port is opened with `dtr=False, rts=False`, but on macOS **the board still
  restarts** on opening (verified on hardware, see HARDWARE §3.6);
- so after opening, the agent **stays quiet** until the boot `hello` arrives.
  Anything sent to a booting board arrives as a fragment without `\n` and corrupts
  the next line. On `hello` the agent sends a snapshot right away. If no `hello`
  arrived within 3 s (the board didn't restart), the agent sends `ping` and a
  snapshot. The firmware, for its part, throws away everything that managed to
  arrive by the end of the boot;
- the port is gone (`SerialException` or `OSError`): the agent closes it and tries
  to open it again every 2 s;
- 3 snapshots in a row without an `ack`: the port is reopened.

The Wi-Fi and BLE links and the order in which they are tried are described in
[TRANSPORTS §2](TRANSPORTS.md#2-options).

**PR provider** (`prs.py`): the interface is `fetch() -> PrResult(mine_n,
review_n, mine_items, review_items, mine_ready)` or a
`PrError(kind="auth"|"net"|"rate"|"no gh"|"other")` exception. The cache keeps the
last successful result, the time of the success and the last error; the `PrPoller`
thread polls the provider. The first successful poll and a recovery after an error
are logged (`PR poll ok: mine=7 review=6`), and each error gets its own line. The
provider is selected in `prs.provider`:

| `provider` | What it does |
|---|---|
| `github` (default) | real PRs through `gh` |
| `stub` | obviously fake data (`stub#1 …`) to show the lower half of the screen without GitHub |
| `none` | the PR block is hidden (`PR: not configured`) |

**GitHub through `gh`** (`prs_github.py`). `gh` owns the authentication
(`gh auth login` once, the token is in its Keychain entry); the agent doesn't
touch tokens. One `gh api graphql` call gets both counters and the top N:

```graphql
query($mine: String!, $review: String!, $n: Int!, $scan: Int!) {
  mine:   search(query: $mine,   type: ISSUE, first: $scan) { issueCount nodes { ...pr ...merge } }
  review: search(query: $review, type: ISSUE, first: $n)    { issueCount nodes { ...pr } }
}
fragment pr on PullRequest {
  number title url isDraft updatedAt repository { name }
}
fragment merge on PullRequest {
  reviewDecision mergeStateStatus
  latestOpinionatedReviews(first: 10) { nodes { state } }
}
```

- the query strings are set in the config. The defaults are
  `is:pr is:open archived:false author:@me` and
  `is:pr is:open archived:false review-requested:@me`; the "only me personally"
  variant is `user-review-requested:@me`, and adding `-is:draft` skips drafts.
  Narrow the scope by adding `org:<org>` or `repo:<owner>/<name>`;
- GitHub search sorts by relevance by default, so the agent appends
  `sort:updated-desc` unless the query has its own `sort:` (FR-P3);
- ready to merge (FR-P8) is counted over all my PRs (`scan` = 30), while the list
  is still the top N: not a draft; `reviewDecision = APPROVED`, or, if it is
  `null` (reviews aren't required on the base branch), `latestOpinionatedReviews`
  has an APPROVED and no CHANGES_REQUESTED; `mergeStateStatus` is CLEAN or
  HAS_HOOKS (UNSTABLE, BEHIND, BLOCKED and DIRTY don't count). GitHub computes
  mergeability lazily and returns UNKNOWN after a push to the base branch: the PR
  then keeps its previous verdict, otherwise the counter would drop to 0 for one
  poll. The `mergeStateStatus` field is returned without a preview header
  (github.com, checked 2026-11-19);
- Enterprise: `prs.gh_hostname` → `gh api --hostname`;
- `gh` is run with `GH_PROMPT_DISABLED`, `GH_NO_UPDATE_NOTIFIER` (no extra network
  request on each poll) and a 20 s timeout;
- errors are classified by `gh`'s exit code and stderr, the first match wins: no
  `gh` in PATH is `no gh`; a rate limit is `rate` (GitHub returns it as HTTP 403,
  so it is checked before `auth`); HTTP 401 / Bad credentials / `gh auth login` /
  SAML is `auth`; DNS, connection refused, timeout, 502–504 is `net`; anything
  else is `other`;
- launchd has a reduced `PATH`, so the plist sets a `PATH` with
  `/opt/homebrew/bin`, otherwise `gh` wouldn't be found. The Keychain is
  accessible from a LaunchAgent (the `gui/<uid>` domain), checked 2026-11-18.

### 3.5. Config

[`host/config.example.toml`](../host/config.example.toml) has all the keys with
comments. There are no secrets in the config: `gh` itself stores the GitHub token.

### 3.6. Installation and flashing

`host/install.sh`:
1. copies `host/wm_agent` and `host/hooks` to `~/.local/share/work-monitor/`;
2. creates a `venv` and installs `pyserial`;
3. creates `config.toml` from the example if there isn't one yet;
4. **merges** the hooks into `settings.json` (`python -m wm_agent claude-install`):
   it adds its own entries and leaves others alone. It saves the current
   `statusLine.command` to `statusline-chain.sh` and puts its wrapper in its
   place. Before the change it makes a backup, `settings.json.bak-<date>`. For a
   second account: `install.sh --claude-dir ~/.claude-<name>`;
5. installs and loads the LaunchAgent;
6. builds the calendar helper and loads its LaunchAgent
   (`host/calendar/install.sh`, which can also be run on its own: it doesn't touch
   `settings.json`). It needs `swiftc` from the Command Line Tools; without it the
   step is skipped;
7. does the same for the BLE bridge (`host/ble/install.sh`).

`host/uninstall.sh` removes the entries marked with `work-monitor/hooks/`,
restores the original status line from `statusline-chain.sh`, unloads the calendar
helper and the BLE bridge and resets their calendar and Bluetooth permissions
(`tccutil reset`).

`scripts/flash.sh` does `launchctl bootout` of the agent → `pio run -t upload` →
`launchctl bootstrap`. While the agent holds the port, esptool can't flash the
board.

### 3.7. Calendar and Slack (FR-D)

**Calendar.** The Calendar.app files are protected by TCC and can't be read
directly. We read through EventKit: it expands recurring events itself and knows
my answer to an invitation. TCC attributes the access to the *responsible*
process. If the agent ran the helper as a child process, Python would be the one
checked; it has no usage description string, and access would be denied. So the
helper (`host/calendar/wm_calendar.swift`, ~130 lines) lives in a tiny
`WorkMonitorCalendar.app` with its own `Info.plist` and is started by its own
LaunchAgent `local.work-monitor.calendar`. The first run shows the system dialog
in which "Work Monitor Calendar" asks for full access to the calendar.

- The helper is dumb: it dumps the events in the window −12 h … +36 h as they are
  (title, start, end, calendar, calendar type, my status, number of participants,
  "all-day", "free") to `calendar.json`. The agent decides what counts as a
  meeting (principle 1), and the rules change without rebuilding the helper.
- It is event-driven: it rewrites the file on `EKEventStoreChanged` (with a 2 s
  delay, since a sync arrives in bursts) and every 15 min so that the window
  moves. It writes only if the contents changed: the agent notices the file with
  the same cheap `stat()`.
- The signature is ad-hoc: TCC ties the permission to the code hash. Any rebuild
  with changed code means a new permission dialog. So the installer leaves the
  built `.app` alone if the binary hasn't changed, and the selection logic is kept
  in the agent.
- Meeting selection (`collectors/calendar.py`): not all-day, not "free", not
  declined, participants ≥ `min_attendees` (the count includes the user, so 2 =
  someone else is invited), a calendar from `calendars`, or any except subscribed
  ones and birthdays. If a meeting is on, it is shown (the device draws the
  progress bar and the time left), otherwise the earliest one starting within
  `horizon_h` (with the same start, the accepted one). Overlaps are rare and the
  rule is simple: among running meetings, an accepted one beats a tentative one,
  then the one that started later wins. So a meeting inside a long block (an
  offsite, a hackathon) covers the block, and the block returns after it ends.
  `title`, `start` and `end` go on the wire; the device computes the time.
- Switching is exact: along with the choice, the agent computes the nearest
  boundary (the start or end of any meeting, or a start entering the horizon) and
  wakes up at that moment instead of waiting for a full rescan (30 s). So the next
  meeting appears exactly when the current one ends.

**Slack.** The number on the Dock icon comes from LaunchServices:
`lsappinfo info -only StatusLabel -app com.tinyspeck.slackmacgap` → `"label"="6"`.
It takes about 1 ms, with no tokens and no app in the workspace. It is polled every
`slack.poll_s` (15 s) and only while the board is connected. Slack puts DMs and
mentions on the badge; a "•" dot (channels only) doesn't count as an alert. DMs and
VIPs can't be told apart from the badge (see SPEC Q11).

## 4. Firmware

### 4.1. Modules

| File | Responsibility |
|---|---|
| `main.cpp` | the loop, the link watchdog, the backlight, the BOOT button (hold = deep sleep) |
| `board.h` | E32R32P pins, `boardInit()` (amplifier off, RGB off, button), `rgbSet()`, `boardSleep()` |
| `config.h` | timings, buffer sizes, colors |
| `model.h` | `AppState`: snapshot, link, host clock (`now` from the snapshot + `millis()` offset), counters |
| `link_serial.*` | non-blocking assembly of lines from `Serial` (up to 4 KB), hands them to `protocol` |
| `protocol.*` | parsing JSON → `AppState`, sending `hello` / `ack` / `err` |
| `ui.*` | screen zones, changed-zone flags, rendering |
| `fonts.*` | u8g2 fonts with Cyrillic |
| `power.*` | battery voltage and percentage, cable detection |
| `link_wifi.*` *(builds with `WM_WIFI`)* | networks in NVS, Wi-Fi station, mDNS, a single-client TCP server → the same `protocol`; replies go to the link the line came from (`LinkCtx`) |
| `link_ble.*` *(builds with `WM_BLE`)* | NimBLE: a GATT service (RX for writes, TX for notifications), one central; NimBLE callbacks only put bytes into a `StreamBuffer`, `loop()` assembles the lines |
| `pairkey.*` *(builds with a radio)* | the board name (`work-monitor-xxxx`), the pairing key in NVS, the `nonce`, the HMAC check; shared by Wi-Fi and BLE |
| `radio.*` *(builds with a radio)* | which radio runs since this boot (NVS `wmnet/radio`), `cmd radio` + restart; when booting into Wi-Fi it gives the BT controller memory to the heap |

### 4.2. Main loop

Schematically:

```
loop():
  links poll      -> for each complete line protocol.handle(line)
                     state: parse -> compare with the current one -> mark changed zones -> ack
                     ping:  hello
  button poll     -> BOOT held: sleep
  clock tick      -> once a minute mark the zones with countdowns and ages
  link watchdog   -> 30 s without snapshots: NO LINK; 10 min: backlight 10 %
  ui render       -> redraw only the marked zones
```

Nothing blocks: there is no `delay()` longer than a few ms.

### 4.3. Memory

ESP32-D0WD-V3, 520 KB SRAM, **no PSRAM**. With the radio off, the free heap is
~250–280 KB, but the largest contiguous block is about 110 KB. The figures for the
radio builds are in [TRANSPORTS §1](TRANSPORTS.md#1-firmware-builds).

| What | How much |
|---|---|
| Serial RX buffer (`setRxBufferSize()` **before** `begin()`) | 4 KB |
| Line assembly buffer | 4 KB |
| `JsonDocument` for parsing a snapshot (ArduinoJson 7, dynamic) | ~6–8 KB while parsing |
| `AppState` (fixed-length strings) | ~2 KB |
| Shared zone buffer 240×114×2 | ~55 KB |
| Full 240×320×2 framebuffer | **150 KB, not used** |

### 4.4. Flicker-free rendering

- Each zone from [UI](UI.md) has a "changed" flag. A snapshot is compared with the
  previous one by the zone's fields, and only the changed zones are redrawn.
- A zone is drawn into one shared `Arduino_Canvas` (240×114, as tall as the
  tallest zone) and copied to the panel in a single blit. Nothing is drawn directly
  on the panel, and the whole screen is never cleared.

### 4.5. Time

The device doesn't use NTP. Each snapshot carries `now` (the laptop's Unix time)
and `tz` (the local time offset in seconds). The device remembers the received
`now` and the `millis()` at that moment, and the current time is
`now + (millis() - receivedAt) / 1000`. The drift between snapshots (10 s
keepalive) is negligible. There is no clock on the screen (removed 2026-11-18: the
laptop has one); the time is needed for countdowns, ages and the meeting.

### 4.6. Build

PlatformIO, the pioarduino platform (arduino-esp32 3.x), `board = esp32dev`. The
environments for the E32R32P (ST7789 240×320) differ by transport and are listed in
[TRANSPORTS §1](TRANSPORTS.md#1-firmware-builds). `platformio.ini` also has a
commented-out placeholder, `e32r35t`, for the 3.5" sibling (ST7796 320×480), see
Q2.

Libraries: GFX Library for Arduino 1.6.x, ArduinoJson 7.4.x, U8g2 (only the data of
the `*_t_cyrillic` fonts, drawn by Arduino_GFX), NimBLE-Arduino 2.5.x (builds with
BLE; 2.6 clashes with `radio.cpp`).

## 5. Decisions

| # | Decision | Why | Rejected options |
|---|---|---|---|
| D1 | **USB serial** as the transport for travel | A cable is needed for power anyway. Doesn't depend on the network, captive portals, client isolation or 2.4/5 GHz. Zero setup in a new place. | Wi-Fi: guest networks often keep devices from seeing each other. A phone hotspot works but takes fiddling. BLE: fine but more complex, postponed to the backlog (done later, see D15–D17). |
| D2 | The agent in **Python + pyserial** | Nothing to build on macOS, one dependency. | Swift (building and signing), Go (an extra toolchain) |
| D3 | **Arduino_GFX** rather than LVGL for the MVP | Proven on the same stack in claude-esp32bar, the old functions (limit bars, reset marker) carry over almost as they are, a quick start. The screen is static, LVGL widgets aren't needed. | LVGL 9: anti-aliased fonts and ready-made widgets, but `lv_conf` setup, converting Cyrillic fonts, more memory and time. We may return to it in the home version for looks and touch pages. |
| D4 | **Full snapshots** instead of events and deltas | Self-healing, simplicity, ~1–2 KB in size (≤ 0.2 s at 115200). | Deltas: the savings aren't needed, and desync is guaranteed. |
| D5 | **Files** between hooks and the agent | They survive an agent restart, no races, the hook doesn't depend on the agent. | A Unix socket or UDP: if the agent is down, the event is lost. |
| D6 | **No HA** | HA isn't reachable on a trip. A bridge to HA, if needed, is done from the agent. | — |
| D7 | Firmware builds = **transports** (`e32r32p` without a radio, `e32r32p-wifi`, `e32r32p-ble`, `e32r32p-wifi-ble`) | The USB build stays minimal; the radio builds are a superset: without setup they behave like USB. Wi-Fi and BLE fit together (`min_spiffs.csv` partitions), but running both at once leaves ~38 KB of heap, hence D17. | A single firmware with everything running at once: memory. |
| D8 | **Time from the laptop** | No NTP without Wi-Fi, and the laptop's clock is accurate anyway. | An RTC: the board has none. |
| D9 | Limits from the **statusline** | The only documented source of `rate_limits` in Claude Code. | The undocumented OAuth endpoint `/usage`: it may break and needs a token. |
| D10 | All logic in the **agent** (principle 1) | Iterations without reflashing, tests in Python. | Logic on the device: every tweak means flashing. |
| D11 | Calendar through an **EventKit helper** in its own `.app` and its own LaunchAgent | EventKit expands recurrences and knows the invitation status; a separate responsible process is needed for TCC. Google Workspace data is already synced into Calendar.app. | Google Calendar API: an OAuth client and tokens. A secret iCal address: often disabled in Workspace, and we would have to expand recurrences (RRULE) ourselves. AppleScript to Calendar.app: slow, bad with recurrences. `icalBuddy`: an extra dependency, the same TCC questions. |
| D12 | Slack through the **Dock badge** | No tokens or approvals, ~1 ms, works with desktop Slack. | Slack API: needs a user token and app approval by an admin. The macOS notification database: tells DMs and VIPs apart but requires Full Disk Access for the agent. |
| D13 | Wi-Fi: **the agent connects to the board over TCP**, the same JSON lines, mDNS + the IP from the pairing | The laptop doesn't need an incoming port; a two-way stream with `hello`/`ack`; the agent loop waits for the socket with the same `select()`; macOS resolves `.local` itself. | HTTP POST (one-way), the board as a client of the agent (an incoming port on the laptop), a cloud relay (NFR-4). Details: [TRANSPORTS §2](TRANSPORTS.md#2-options). |
| D14 | Access over Wi-Fi and BLE by **HMAC over a nonce**; the key is set over USB, one for both radios | A stranger on the network or nearby can't draw on the screen, the key never goes over the air, ~20 lines on each side. | The key in plain text (can be intercepted); TLS-PSK right away (memory, complexity), which is the next step; BLE bonding (macOS dialogs, storing link keys on the board). |
| D15 | BLE on the Mac: a **Swift bridge** (its own `.app` and LaunchAgent), a Unix socket with the same lines for the agent | CoreBluetooth from Python is available only through `pyobjc`/`bleak` (dependencies, NFR-6); Bluetooth is under TCC, and a child process of the agent would count as Python. The bridge is dumb: it scans only while the agent is connected; lines, authorization and link selection are in the agent (principle 1). | `bleak` + `pyobjc` in the agent's venv; a bridge that holds the connection itself and decides when to connect. |
| D16 | **NimBLE-Arduino** on the board, not the core's BLE | The arduino-esp32 core's BLE is Bluedroid: roughly twice the flash and memory, and memory is already tight with Wi-Fi. | Bluedroid (the core's `BLEDevice.h`). |
| D17 | The two-radio build turns on **one per boot**; switching is `cmd radio` over USB and a restart (`scripts/radio.sh`) | Both at once: 38 KB of free heap, and `heap_min` 5 KB on an office network (2026-11-25). The BT controller memory can be given to the heap only before the controller starts, and irrevocably, so the choice is made at boot; one at a time gives Wi-Fi 109 KB, BLE 90 KB. Reflashing just to change the radio (1.5 min, `pio`) is worse than a 6 s command. | Both radios at once (the agent picks the link); separate builds + `flash.sh`; automatic switching to BLE when Wi-Fi is unavailable (the board doesn't know whether the laptop can see it). |

## 6. Failures and recovery

| Situation | What the user sees | How it recovers |
|---|---|---|
| Cable unplugged (no battery, no radio) | The screen goes dark, the board has no power. The agent writes one `link down` line to the log, then looks for the port every 2 s (~0 % CPU), PR polling is paused | Plug it in: the board boots and sends `hello`, the agent finds the port in ≤ 2 s and sends a fresh snapshot |
| The laptop is asleep (USB may stay powered) | `NO LINK` after 30 s, gray data; backlight 10 % after 10 min | After waking up the agent sends a snapshot and everything returns |
| The agent crashed | The same as with sleep | launchd restarts the agent |
| The board reset when the port was opened | The boot screen flashes by | `hello` → a snapshot in ≤ 1 s |
| A corrupted or truncated line | Nothing | The device sends `err` and waits for the next snapshot (keepalive ≤ 10 s) |
| No internet | The `net` mark in the PR block, the age grows | The next successful poll |
| The `gh` login expired | The `auth` mark | `gh auth login`; no agent restart needed |
| A Claude session was killed without `SessionEnd` | The session stays until the staleness rule applies | FR-C9: gone after 30 min or 2 h |
| The port is busy with flashing | The agent logs it and retries | `scripts/flash.sh` stops and starts the agent itself |
| Calendar access not granted or revoked | No meeting in the header; `access denied` in `calendar.log` | System Settings → Privacy & Security → Calendars → Work Monitor Calendar. The helper restarts by itself |
| The calendar helper crashed | The agent picks meetings from the last dump; new calendar changes aren't visible | launchd restarts the helper |
| Slack is closed | No alert | Open Slack: the badge appears in ≤ 15 s |

## 7. Towards the home version

Wi-Fi is already there (since 2026-11-19): `link_wifi.cpp` in the firmware,
`transport/tcp_link.py` and `pairing.py` in the agent, pairing over USB, the
networks and the key in the board's NVS. The details, the comparison with BLE and
the plan are in [TRANSPORTS](TRANSPORTS.md). What is left for the home version:
1. TLS-PSK for other people's networks, OTA over Wi-Fi.
2. Optionally, the agent also writes the state to HA so that automations can use
   it.
3. The protocol, the snapshot, the UI and the hooks don't change.
