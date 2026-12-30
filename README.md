# Work Monitor

An ESP32 desk display with a 3.2" screen (LCDwiki E32R32P, 240×320, portrait).
It shows what Claude Code is doing: a traffic light, the current action, parallel
sessions, the 5 h and 7 d limits. Below that, how many PRs you have open and how
many are waiting for your review.

**No cloud service, Home Assistant or Wi-Fi required.** An agent on your Mac
collects the data and sends JSON snapshots over the USB cable that also powers the
board. Wi-Fi and Bluetooth LE are optional, for running the board without a cable.

```
Claude Code ─hooks/statusline─▶ files ─▶ wm-agent ─USB / Wi-Fi / BLE─▶ ESP32 + 3.2" screen
                          GitHub API ─▶ (PRs)
```

> **Status.** The agent, the hooks and the statusline wrapper are in use and send
> live Claude data to the board; PRs come from GitHub through `gh`; the header
> shows the next meeting from the calendar and a Slack alert. The checks still to
> be done are listed in
> [SPEC §7](docs/SPEC.md#7-phases-and-acceptance-criteria).

## What you need

- An LCDwiki **E32R32P** board (3.2" ESP32-32E Display with touch), see
  [HARDWARE](docs/HARDWARE.md).
- A **Mac**: the agent relies on launchd, the Keychain, EventKit and CoreBluetooth.
- Python ≥ 3.11 and [PlatformIO](https://platformio.org/) (the scripts expect it in
  `~/.platformio/penv`; override with `PIO=/path/to/pio`).
- Optional: the `gh` CLI for PRs; the Xcode Command Line Tools (`swiftc`) for the
  calendar helper and the Bluetooth bridge.

## Documentation

| Document | About |
|---|---|
| [docs/SPEC.md](docs/SPEC.md) | **the spec**: requirements, phases, acceptance criteria, open questions |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | how it works: hooks, agent, firmware, decisions, failures |
| [docs/PROTOCOL.md](docs/PROTOCOL.md) | the agent ↔ device protocol (JSON lines), the snapshot schema |
| [docs/UI.md](docs/UI.md) | the 240×320 screen layout, zones, states, colors, fonts |
| [docs/HARDWARE.md](docs/HARDWARE.md) | the E32R32P board: pinout, gotchas, bring-up checklist |
| [docs/TRANSPORTS.md](docs/TRANSPORTS.md) | USB, Wi-Fi, Bluetooth: options, pairing, security, battery, firmware builds |

## Layout

```
firmware/                    PlatformIO project (open this folder in VS Code)
  platformio.ini             envs e32r32p[-wifi|-ble|-wifi-ble] (pioarduino, arduino-esp32 3.x)
  src/main.cpp               loop: links → protocol → screen, BOOT button, link watchdog
  src/board.h                E32R32P pins + boardInit()
  src/config.h               timings, buffers, palette
  src/model.h                the snapshot model in memory
  src/link_serial.*          assembling lines from the UART
  src/link_wifi.*            Wi-Fi: networks in NVS, mDNS, TCP server
  src/link_ble.*             Bluetooth LE: GATT service (NimBLE)
  src/pairkey.*, radio.*     pairing key and HMAC; which radio runs since boot
  src/power.*                battery level, cable detection
  src/protocol.*             JSON → model + which zones changed; hello / ack / err
  src/ui.*                   drawing zones through a buffer (no flicker)
  src/fonts.*                u8g2 fonts with Cyrillic
host/                        everything that runs on the laptop
  wm_agent/                  the agent: CLI, daemon, collectors, transports, settings.json merge
  hooks/                     the Claude Code hook and the statusline wrapper
  calendar/                  the calendar helper (Swift, EventKit) and its installer
  ble/                       the Bluetooth LE bridge (Swift, CoreBluetooth) and its installer
  tests/                     unittest: hooks, collectors, settings, links with a fake board
  fixtures/                  sample snapshots = protocol and screen tests
  install.sh / uninstall.sh  installs the agent + hooks (with a backup of settings.json)
  config.example.toml        → ~/.config/work-monitor/config.toml
  launchd/                   LaunchAgent templates
scripts/agent.sh             control the installed agent
scripts/flash.sh             flashing, with the agent stopped and started around it
scripts/wifi.sh, ble.sh      pairing the board over the cable
scripts/radio.sh             which radio runs: Wi-Fi or Bluetooth
case/lcdwiki/                board drawings and a 3D model from LCDwiki, for designing an enclosure
```

## Quick start (without installing anything)

```bash
# firmware
scripts/flash.sh                                      # or: scripts/flash.sh usb  (no radio)

# agent: Python ≥ 3.11 + pyserial
python3 -m venv .venv && .venv/bin/pip install -r host/requirements.txt
cd host
../.venv/bin/python -m wm_agent ports                 # find the board (CH340)
../.venv/bin/python -m wm_agent send --probe          # does the board reset when the port is opened
../.venv/bin/python -m wm_agent send --big            # do 4 KB lines get through
../.venv/bin/python -m wm_agent send fixtures/state_waiting.json
```

The bring-up checklist for a new board is in
[HARDWARE §4](docs/HARDWARE.md#4-bring-up-checklist-phase-0).

## Installing on the laptop

```bash
host/install.sh                                # the account in ~/.claude
host/install.sh --claude-dir ~/.claude-work    # a second account in its own CLAUDE_CONFIG_DIR
```

The script copies the code to `~/.local/share/work-monitor`, creates a venv, adds
hooks to `settings.json` (leaving a `settings.json.bak-*` next to it), puts your
current status line behind the wrapper, and starts the LaunchAgent. To roll back,
run `host/uninstall.sh`. The agent log is `~/Library/Logs/work-monitor/agent.log`.

## PRs from GitHub

The agent gets PRs through `gh`; the token stays with `gh` in the Keychain:

```bash
brew install gh && gh auth login         # once
gh auth status                           # should be logged in
```

In `~/.config/work-monitor/config.toml`, the `[prs]` section:
`provider = "github"` (default), `"stub"` for demo data, `"none"` to hide the
block. The `query_mine` / `query_review` strings are ordinary GitHub searches: add
`org:<org>` to see only work PRs, `-is:draft` to skip drafts. After editing, run
`scripts/agent.sh restart`. On success the log says `PR poll ok: mine=N review=M`,
on an error `PR poll failed: auth|net|rate|no gh|other (…)`, and the screen shows
the same mark in the PR block header.

## Meeting and Slack in the header

**The next meeting** comes from Calendar.app (Google Workspace can be synced into
it) through a small Swift helper (`host/calendar/`). `install.sh` builds it; to do
it separately, run `host/calendar/install.sh` (it doesn't touch `settings.json`).
On the first run macOS asks once for "Work Monitor Calendar" to get access: allow
full access. A meeting is an event with someone besides you; holidays, all-day
events and declined ones don't count. In the header it is `15:30` (gray, if more
than an hour away), `12m`, and orange for the last 5 minutes. While a meeting is
on, there is a progress bar and the time left (for the first 5 minutes the bar is
red: time to join); when it ends, the next one appears right away. The settings are
in the `[calendar]` config section. The helper log is
`~/Library/Logs/work-monitor/calendar.log`.

**Slack**: if the Slack Dock icon has a number (DMs and mentions), the header shows
an orange `S6`. No tokens needed. "DMs only" or "VIP only" can't be told apart this
way (the reason is in SPEC Q11).

## Without a cable: Wi-Fi and Bluetooth

The default firmware build (`e32r32p-wifi-ble`) also has Wi-Fi and Bluetooth LE and
runs one of them per boot, so the board can be unplugged (it has a Li-Po connector)
and carried away. Pair it once over the cable:

```bash
scripts/wifi.sh here             # the network this Mac is on now
scripts/wifi.sh add "Network"    # password: from the Keychain (macOS asks) or a hidden dialog
scripts/wifi.sh status           # what the board is connected to, what the laptop remembers
scripts/wifi.sh forget           # erase the networks and the key

scripts/radio.sh ble             # switch to Bluetooth LE (~6 s, no reflash)
scripts/radio.sh wifi            # and back to Wi-Fi
scripts/ble.sh status            # the Bluetooth bridge, its permission, the pairing
```

After that the agent finds the board (`work-monitor-XXXX.local` or over Bluetooth)
and talks to it by itself; the cable only charges it. A glyph on the left of the
header shows which link is in use. On networks where devices can't see each other
(hotels, many offices) Wi-Fi won't work: use Bluetooth, USB or a phone hotspot.

Only a paired laptop can draw on the screen, but the data itself **isn't encrypted**
over Wi-Fi or Bluetooth: anyone who can capture that traffic can read meeting
titles, PR titles and what Claude is doing. All the options, pairing, security and
the plan are in [docs/TRANSPORTS.md](docs/TRANSPORTS.md). For USB only, with no
radio at all: `scripts/flash.sh usb`.

## Controlling the agent

The agent is the LaunchAgent `local.work-monitor.agent`. It starts at login, and
launchd brings it back after a crash. So `kill` won't stop it: launchd will start
it again. Stop it with the script:

```bash
scripts/agent.sh            # status: pid, CPU, memory, last log lines
scripts/agent.sh stop       # stop; it starts again at the next login
scripts/agent.sh start      # start
scripts/agent.sh restart    # restart (for example, after editing config.toml)
scripts/agent.sh disable    # stop and don't start at login until 'enable'
scripts/agent.sh log        # follow the log
scripts/flash.sh            # flash the board: stops and starts the agent itself
```

While the agent is stopped, the Claude Code hooks keep writing their files. That is
cheap, and the status line works as usual. To remove everything, run
`host/uninstall.sh`.

**If you unplug the board** (and it isn't paired over a radio), the agent writes one
`link down` line to the log, pauses PR polling and checks every 2 s whether the
board is back. That is ~0 % CPU. Plug it back in, and in 1–3 s there is fresh data
on the screen.

## Tests

```bash
cd host && python3 -m unittest discover -s tests    # needs pyserial
```

The tests don't need a board: the agent runs against a fake one.

## License

[MIT](LICENSE), except for `case/lcdwiki/`: the board drawings and the 3D model
there come from [LCDwiki](https://www.lcdwiki.com/3.2inch_ESP32-32E_Display), belong
to their authors and are included only for convenience.
