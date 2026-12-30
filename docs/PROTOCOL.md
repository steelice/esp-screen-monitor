# Protocol v1: agent ↔ device

The protocol doesn't depend on the transport: the same JSON lines go over USB
serial, over TCP on Wi-Fi and over Bluetooth LE (the `e32r32p-wifi`,
`e32r32p-ble` and `e32r32p-wifi-ble` builds). Links, pairing and link selection
are described in [TRANSPORTS](TRANSPORTS.md).

## 1. Framing

- USB: 115200 8N1. Wi-Fi: TCP, port 7777, the board is a server for one client
  (a new connection replaces the old one). BLE: a GATT service with one central;
  the agent's lines are written to the RX characteristic in MTU-sized chunks,
  the board's lines arrive as TX notifications, also in chunks. It is a byte
  stream, chunk boundaries mean nothing
  ([TRANSPORTS §2.3](TRANSPORTS.md#23-bluetooth-le-version-1)). The encoding is
  UTF-8 everywhere.
- **One message is one line**: a JSON object with no newlines inside and `\n` at
  the end (`\r\n` is accepted too).
- The maximum line length is **4096 bytes** including `\n`. The agent must fit
  into it (see §5). The device drops a longer line and answers with `err` and
  `code: "too_long"`.
- From the device to the agent: lines starting with `{` are protocol messages,
  everything else is a debug log (the agent writes it to its own log as
  `device: …`).
- From the agent to the device: only JSON lines. The device ignores the rest.

## 2. Versioning

Every message from the agent has `"v": 1`. On an unknown major version the
device answers with `err` (`code: "proto"`) and shows "update agent/firmware" on
the screen. New **optional** fields are added without a version change, and both
sides ignore unknown fields.

## 3. Messages

### 3.1. Agent → device

| `t` | When | Fields |
|---|---|---|
| `ping` | USB: after opening the port, only if no `hello` from the boot arrived within 3 s (§7) | `v` |
| `auth` | Wi-Fi and BLE: right after a `hello` with a `nonce`, before the first `state` | `v`, `mac`: `HMAC-SHA256(pairing key, nonce)` in hex |
| `state` | on a change (150 ms debounce) and as a keepalive every 10 s; over a radio only after a correct `auth` | the whole snapshot, §4 |
| `cmd` | **USB only** (over a radio: `err cmd`): pairing ([TRANSPORTS §3](TRANSPORTS.md#3-pairing)) | `cmd: "wifi_add"` + `ssid`, `psk` (empty for an open network), `token` (the pairing key, 32 hex); `cmd: "wifi_forget"` (networks and key); `cmd: "pair"` + `token` (key only: a BLE build or a key change); `cmd: "unpair"`; `cmd: "radio"` + `mode` (`wifi` / `ble`: which radio to turn on at boot; a two-radio build answers `ok`, saves the choice in NVS and restarts into it after ~0.3 s, and the same mode gives `ok` without a restart; a single-radio build answers with an error to the other mode). *Backlog:* `brightness`, `beep`, `reboot` |

### 3.2. Device → agent

| `t` | When | Fields |
|---|---|---|
| `hello` | at boot, in response to `ping`, immediately on each TCP connection and on a BLE subscription to TX | `proto` (int), `fw` (str), `board` (str), `w`, `h` (int), `heap` (int, free heap), `heap_min` (the lowest since boot), `boots` (int, *opt.*), `rst` (reason of the last reset: `poweron`, `brownout`, `panic`, `task_wdt`, …), `up` (s since boot), `link` (`usb` / `wifi` / `ble`), `nonce` (16 hex, radio only), `wifi` (only in builds with Wi-Fi: `nets`, the number of saved networks; `host`, the mDNS name without `.local`; when connected also `ssid`, `ip`, `rssi`; `ip_ms`, how many ms after boot the IP was obtained), `ble` (only in builds with BLE: `name`, the advertised name, same as `host`; `conn`, whether a central is connected), `paired` (bool, in builds with a radio: the board has a pairing key), `radio` (`wifi` / `ble`, in builds with a radio: which radio runs since this boot; a two-radio build has both `wifi` and `ble`, which shows that the mode can be switched), `bat_mv` (battery voltage, mV, smoothed; ×2 divider), `bat_pct` (charge estimate 0–100 from a typical Li-Po curve, the same number as in the header), `usb_pwr` (bool: the cable is plugged in, i.e. the CH340 bridge is powered). All of these are *opt.*, for diagnostics |
| `ack` | after each `state` is applied | `seq` (int), `ms` (int, time to parse and render) |
| `err` | a parsing, length or access error | `code`: `json`, `too_long`, `overrun` (BLE: the bytes didn't fit into the receive buffer, the line is dropped), `proto`, `schema`, `auth` (a wrong `mac`, or `state` before `auth`; the link is closed), `cmd` (a `cmd` not over USB); `msg` (str); `seq` (int, if it could be extracted) |
| `cmd` | the answer to `cmd` | `cmd` (str), `ok` (bool), `err` (str, if not ok: `bad ssid`, `bad psk`, `bad token`, `no wifi in this build`, `no radio in this build`, `unknown cmd`) |
| `net` | over USB, when the board has joined Wi-Fi (the agent updates the stored IP) | `host`, `ssid`, `ip`, `rssi` |
| `input` | *(backlog)* a tap or a button | `src`: `touch` or `button`; `ev`: `tap` or `long`; `target` (str); `index` (int) |

## 4. The `state` snapshot

```json
{
  "v": 1, "t": "state", "seq": 1842,
  "now": 1763472125, "tz": 3600,
  "claude": {
    "light": "waiting",
    "focus": {
      "sid": "3f9c1a", "project": "work-monitor", "activity": "waiting",
      "detail": "approve: Bash", "since": 1763472100,
      "model": "Opus 5.5", "ctx": 43, "cost": 1.23
    },
    "sessions": [
      {"sid": "a07be2", "project": "api", "activity": "working"},
      {"sid": "c1d2e3", "project": "infra", "activity": "idle"}
    ],
    "more": 0,
    "limits": {
      "h5": {"pct": 24.0, "reset": 1763480000},
      "d7": {"pct": 41.0, "reset": 1763900000},
      "at": 1763472000
    }
  },
  "prs": {
    "ok": true, "at": 1763472050, "err": null,
    "mine":   {"n": 4, "ready": 0, "items": []},
    "review": {"n": 2, "items": [
      {"repo": "api", "num": 123, "title": "Fix auth retry on 401", "upd": 1763299325, "draft": false},
      {"repo": "web", "num": 88,  "title": "Bump deps",             "upd": 1763454125, "draft": false}
    ]}
  },
  "cal": {"title": "Standup", "start": 1763472845, "end": 1763473745},
  "slack": {"n": 3}
}
```

### 4.1. Top-level fields

| Field | Type | Req. | Meaning |
|---|---|---|---|
| `v` | int | yes | protocol version, `1` |
| `t` | str | yes | `"state"` |
| `seq` | int | yes | grows with each snapshot within one agent run, returned in `ack` |
| `now` | int | yes | the laptop's Unix time, seconds; the device runs its clock from it |
| `tz` | int | yes | local time offset from UTC in seconds (for the meeting start time `15:30`) |
| `claude` | obj | no | missing or `null` → the Claude block shows "no data" |
| `prs` | obj | no | missing or `null` → the PR block is hidden (no provider configured) |
| `cal` | obj | no | the next meeting for the header (§4.4); missing or `null` → not shown |
| `slack` | obj | no | the Slack alert for the header (§4.5); missing or `null` → no alert |

### 4.2. `claude`

| Field | Type | Meaning |
|---|---|---|
| `light` | str | `waiting` / `working` / `idle` / `off`: the traffic light (FR-C1) |
| `focus` | obj / null | the focus session; `null` if there are no live sessions |
| `focus.sid` | str | the first 6 characters of `session_id`, for debugging only |
| `focus.project` | str | ≤ 24 bytes, `basename(cwd)` |
| `focus.activity` | str | `waiting` / `working` / `idle` |
| `focus.detail` | str | ≤ 64 bytes, the action detail (FR-C3) |
| `focus.since` | int | Unix time of the status change; the device computes "in status 3m" |
| `focus.model` | str / null | ≤ 24 bytes, `model.display_name` |
| `focus.ctx` | int / null | context fill in %, 0–100 |
| `focus.cost` | float / null | $ per session |
| `sessions[]` | arr | the other live sessions, at most 3: `sid`, `project`, `activity` |
| `more` | int | how many more live sessions didn't fit |
| `limits` | obj / null | `null` → `--` bars (no Pro/Max, or no API response yet) |
| `limits.h5`, `limits.d7` | obj / null | the 5 h (18000 s) and 7 d (604800 s) windows |
| `.pct` | float / null | % used |
| `.reset` | int / null | Unix time of the window reset. If `now ≥ reset`, the window has reset (FR-C5) |
| `limits.at` | int | when the limits were last updated (from the statusline) |
| `limits.acct` | str | ≤ 8 bytes, the label of the account these limits belong to (FR-C11); empty or missing with a single account |

### 4.3. `prs`

| Field | Type | Meaning |
|---|---|---|
| `ok` | bool | the last poll succeeded |
| `at` | int / null | time of the last **successful** poll; `null` → there has been no data yet |
| `err` | str / null | `auth` / `net` / `rate` / `no gh` / `other` if `ok=false` |
| `mine.n`, `review.n` | int | counters (FR-P1, FR-P2) |
| `mine.ready` | int / null | how many of my PRs are ready to merge (FR-P8); missing or `null` → 0, only `n` is shown |
| `*.items[]` | arr | at most 3: `repo` (≤ 20 bytes), `num`, `title` (≤ 80 bytes), `upd` (Unix time of the PR's last update), `draft` |

### 4.4. `cal`

The meeting the agent picked for the header (FR-D1): the one on now or, if there
is none, the nearest one starting within `calendar.horizon_h`. What counts as a
meeting and which of several overlapping ones to show is up to the agent. The
device works out the mode from `now` by itself: before `start` it counts down,
from `start` to `end` it shows the progress bar and the time left, after `end`
it shows nothing (the agent sends the next one exactly on the boundary).

| Field | Type | Meaning |
|---|---|---|
| `title` | str | ≤ 40 bytes, no emoji (the fonts don't have them) |
| `start` | int | Unix start time; `now ≥ start` → the meeting is on |
| `end` | int | Unix end time: for the time left and the progress bar fill; `now ≥ end` → not shown |

### 4.5. `slack`

| Field | Type | Meaning |
|---|---|---|
| `n` | int | > 0: the number on the Slack Dock icon (direct messages + mentions). With no badge, only a "•" dot, or Slack not running, `slack` = `null` |

All times in a snapshot are absolute (`now`, `since`, `reset`, `at`, `upd`,
`start`, `end`); the device computes durations. So a snapshot changes only when
the data changes, and the agent doesn't send updates every second just for
ticking ages.

## 5. Size limits (the agent's job)

- Strings are cut on a UTF-8 character boundary, and `…` is added at the end.
- A typical snapshot is 0.8–1.5 KB, the worst case with the limits from §4 is
  ~2.5 KB, comfortably below 4096.
- The agent checks the final length. If it is over 4000 bytes, it drops `items`
  (first `mine`, then `review`), then `sessions`.

## 6. Timings

| Parameter | Value | Where |
|---|---|---|
| change debounce | 150 ms | agent |
| keepalive | 10 s | agent |
| silence after opening the port, waiting for `hello` | up to 3 s, then `ping` + snapshot | agent |
| no `ack` for 3 snapshots in a row | reopen the port | agent |
| port open retry | 2 s | agent |
| "no link" (`NO LINK`) | 30 s without `state` | device |
| dim the backlight | 10 min without `state` | device |

## 7. Exchange on connection

```
agent                                device
  │  open the port (dtr=rts=False)       │  on macOS this resets the board
  │  … stay quiet …                      │  boot ~1 s, RX buffer flushed at the end
  │ ◀──── {"t":"hello","proto":1,…} ──── │
  │ ───────── {"v":1,"t":"state",…} ───▶ │
  │ ◀──────── {"t":"ack","seq":1,…} ──── │
  │            … changes / keepalive …   │

  if no hello arrived within 3 s (the board didn't restart):
  │ ───────── {"v":1,"t":"ping"} ──────▶ │
  │ ───────── {"v":1,"t":"state",…} ───▶ │
```

**Why the agent stays quiet.** Bytes sent while the board is booting arrive as a
fragment without `\n` and stick to the next real line. That line then doesn't
start with `{`, and the device drops it silently. This bug was caught on real
hardware in phase 0. The protection is on both sides: the agent stays quiet until
`hello`, and the firmware throws away everything that arrived before the end of
`setup()`.

On every `hello`, including an unsolicited one (after a reset), the agent sends a
snapshot right away without waiting for the keepalive.

## 8. Wi-Fi (TCP)

```
agent                                       board (server :7777)
  │  getaddrinfo(work-monitor-0230.local) or the IP from the pairing
  │ ── TCP connect ───────────────────────▶ │  the previous client, if any, is closed
  │ ◀── {"t":"hello",…,"link":"wifi","nonce":"9f3c…"} ── │
  │ ── {"v":1,"t":"auth","mac":"<hmac hex>"} ──────────▶ │  wrong: err auth + close
  │ ── {"v":1,"t":"state",…} ──────────────────────────▶ │
  │ ◀── {"t":"ack","seq":1,…} ─────────────────────────── │
```

The board doesn't restart on a connection (that is specific to serial on macOS),
so the agent doesn't stay quiet but answers `hello` right away. The board
disconnects a client that sends nothing for 60 s (the laptop fell asleep). The
agent notices a drop on the board's side by a closed socket, or by the absence
of an `ack` within 3 s after a snapshot. The earlier plan with an HTTP
`POST /api/v1/state` was rejected
([TRANSPORTS §2.4](TRANSPORTS.md#24-rejected-and-fallback-options)).

## 9. Bluetooth LE

```
agent ── Unix socket ── wm-ble bridge (CoreBluetooth) ── BLE ── board (GATT peripheral)
  │ connect(<state>/ble.sock) ─▶ │ scan by service UUID, connect,
  │                              │ find RX/TX, subscribe to TX ──────▶ │
  │ ◀── {"t":"hello",…,"link":"ble","nonce":"…"} ◀── TX notifications ─ │
  │ ── auth / state ──▶          │ ── RX writes w/o response, by MTU ─▶ │
  │ ◀── ack ◀─────────────────────────────────────── TX notifications ─ │
```

The service is `dce30001-be63-4ca8-b3ef-969997b8a4a8`, RX (write) `…0002…`, TX
(notifications) `…0003…`; the advertised name is `work-monitor-xxxx` (in the scan
response). The bridge is a dumb pipe: lines, `auth` and timeouts live in the
agent. The board sends `hello` at the moment of the TX subscription. If the
bridge doesn't find the board within 6 s, or the board disconnects, the bridge
closes the socket and the agent sees EOF. With no `ack` within 5 s after a
snapshot, the agent closes the link itself. The board disconnects a client that
sends nothing for 60 s, one that unsubscribed from TX immediately, and one that
connected but didn't subscribe within 10 s. Advertising: every 20 ms for the
first 30 s after start or a disconnect, then every 152.5 ms (intervals from
Apple's guidelines, TRANSPORTS §2.3).

## 10. Fixtures

Sample snapshots are in [`host/fixtures/`](../host/fixtures/). They serve both as
protocol tests and as scenarios for debugging the screen without Claude Code:

```bash
cd host && python3 -m wm_agent send fixtures/state_waiting.json fixtures/state_edge.json --wait 5
```

The sender shifts all times in a fixture (`now`, `since`, `reset`, `at`, `upd`,
`start`, `end`) to the current moment, so countdowns and ages look alive.

| Fixture | What it checks |
|---|---|
| `state_waiting.json` | the main scenario: 3 sessions, focus `waiting`, limits, PRs to review; a meeting in 12 min, `S3` |
| `state_working_single.json` | one session, a long detail, the 5 h limit ≥ 80 %, `review.n = 0` → the list of my PRs; a meeting in 3 min (orange) |
| `state_idle_no_limits.json` | `limits = null`, `prs = null`, empty model and context; a meeting in 2 h 15 min (gray start time) |
| `state_edge.json` | overflow: `more`, a reset 5 h window, limits ≥ 95 %, a `net` PR error, three-digit counters, long strings, Cyrillic text (deliberately: it checks multi-byte truncation and the fonts); a meeting 20 min into 30 (bar at 2/3, `10m`), `S99` |
