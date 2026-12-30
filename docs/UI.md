# Screen: 240×320 layout (portrait)

The width is the same as in claude-esp32bar, the predecessor project (240 px),
so the limit bars carry over almost unchanged. The height grew from 135 to
320 px, which makes room for the traffic light, the action detail, the sessions
and the PR block.

## 1. Mockup

```
x=0                                          x=239
┌────────────────────────────────────────────┐ y=0
│ ▂▄▆█ ▯62  S3                   Standup 12m │ Z0 header: link + battery, Slack, meeting
│ ▂▄▆█ ▯62  S3  [▓▓▓▓▓▓▓▓▓▓░░░░░░░░░░░░] 25m │    meeting on: no title, a large bar
├────────────────────────────────────────────┤ y=18
│ ╭─────╮                                    │
│ │ (●) │  WAITING  2m                       │ Z1 status in large type + time in status
│ │     │  work-monitor                      │    project
│ │ ( ) │  approve: Bash                     │    detail, up to 2 lines
│ │     │                                    │
│ │ ( ) │  Opus 5.5 · ctx 43% · $1.23        │    model · context · cost
│ ╰─────╯  ▓▓▓▓▓▓▓▓▓▓▓▓▓▓░░░░░░░░░░░░░░░░░░  │    context fill: green → red
├────────────────────────────────────────────┤ y=132
│ ● api   ● infra   +1                       │ Z2 other sessions
├────────────────────────────────────────────┤ y=150
│ 5h ▓▓▓▓▓░░░░░░░╎░░░░░░░░░   24%     2:13   │ Z3 limits: bar, %, time to reset
│ 7d ▓▓▓▓▓▓▓▓░░░░░░░░╎░░░░░   41%       3d   │    ╎ = elapsed share of the window
├────────────────────────────────────────────┤ y=202
│ PULL REQUESTS                           3m │ Z4 title + freshness
│ ┌───────────────────┐ ┌──────────────────┐ │
│ │  4            ↑   │ │  2            ↓  │ │ Z5 counters: ↑ mine, ↓ to review
│ └───────────────────┘ └──────────────────┘ │
│ api#123 Fix auth retry on 401…          2d │ Z6 top 3 to review
│ web#88 Bump deps                        5h │
│ infra#9 Terraform: VPC module           1h │
└────────────────────────────────────────────┘ y=319
```

## 2. Zones

The coordinates are a starting point, to be adjusted on the real screen (in the
firmware they are constants in `ui.cpp`).

| Zone | y | Height | Contents | When it is redrawn |
|---|---|---|---|---|
| Z0 header | 0 | 18 | On the left, the link glyph (FR-U2): Wi-Fi is 4 bars by RSSI (`≥ −55/−65/−75` dBm, all dark without an IP), BLE is a 7×9 Bluetooth rune, USB is a plug seen from the side; 11×9 px. On a lost link it is replaced by a red `● NO LINK` (`NO HOST` before the first snapshot). Next is the battery: a vertical 6×10 px "can" filled from the bottom and the percentage as a gray number without `%`; orange at ≤ 20 %, red at ≤ 10 %. On the cable (USB link, or the CH340 is powered) the can is green with a bolt instead of the number: the voltage while charging says almost nothing about the charge. The battery is shown during `NO LINK` too: the board measures it, so the data doesn't go stale. The whole group is ~35 px (~28 on the cable). Then an orange `S6` if the Slack icon has a number (FR-D2). No clock. On the right, the meeting (FR-D1): the title in the regular font, cut to fit, and the time in bold. Before it starts: more than an hour away, the start time `15:30`, all gray; ≤ 1 h, `12m`; ≤ 5 min, orange. While it is on, no title (you know which meeting it is): `[▓▓▓▓▓▓░░░░] 25m`, a bar across all the free space like the limit bars (rounded frame, 14 px high, fill = elapsed share), and on the right the time left in the font of the limit percentages (7×14 bold); for the first 5 minutes the fill is red (time to join), then light. If `NO LINK` and `S99` took the space and less than 30 px is left for the bar, only the time is shown. Once it ends, the spot is empty until the agent sends the next one (which it does exactly on the boundary) | the link state, the link type, `cal` or `slack` changed; the percentage moved by 2, or the cable was plugged/unplugged; the minute changed (meeting countdown) |
| Z1 Claude | 18 | 114 | traffic light on the left (x 6, w 44, h 106, lamps r=14 centered at y 41/75/109); on the right (x 58…235) the status, project, detail, meta line (baseline y 99 within the zone); below the meta line, a 178×4 px context bar (y 105–108 within the zone, bottom flush with the traffic light frame), fill = `ctx` %, color smoothly green → yellow (50 %) → orange (75 %) → red (≥ 90 %); no bar when `ctx = null` | `light` or `focus` changed; once a minute (time in status) |
| Z2 sessions | 132 | 18 | "● project" chips in the status color, up to 3 + `+N`; on the right the limits' account label (`limits.acct`), if there is one | `sessions`, `more` or `acct` changed |
| Z3 limits | 150 | 52 | two 18 px rows (y 154 and 180): label at x 4, bar at x 22 w 136 h 14, % right-aligned to x 198, countdown right-aligned to x 236 | `limits` changed; once a minute (marker, countdown) |
| Z4 PR title | 202 | 18 | separator, `PULL REQUESTS`, age or error on the right | `prs.ok`/`err`/`at` changed; once a minute |
| Z5 PR counters | 220 | 46 | two 114 px tiles: a large number and, instead of a caption, an arrow on the right as tall as the digits (28 px, drawn with primitives because the digit font has no arrows): ↑ my PRs (outgoing), ↓ waiting for my review (incoming). The arrow is gray; when n > 0 the review tile has its frame, number and arrow in the accent color. With `ready > 0` the "mine" tile shows `6/1` (FR-P8): a gray slash, the ready-to-merge number and the frame in green; if `n/ready` is wider than 72 px (`12/10`), the slash and the ready number use the 9x15 font | `n` / `ready` changed |
| Z6 PR list | 266 | 54 | 3 rows of 18 px: `repo#num title…` on the left, age on the right | `items` changed |

## 3. States

| Situation | What is drawn |
|---|---|
| Before the first snapshot | Boot screen: `work-monitor`, `fw x.y.z · proto 1`, `waiting for host…`, a running strip (as in claude-esp32bar) |
| `claude` = null or no live sessions | All lamps are off (dim), a gray `no active sessions` on the right |
| `limits` = null | Empty bars, `--` instead of %, no countdown |
| The window has reset (`now ≥ reset`) | Empty bar, gray `0%`, `reset` on the right |
| `prs` = null | Z4–Z6 as one panel: `PR: not configured` |
| `prs.ok=false` | The last data stays; on the right in Z4, `net 12m` / `auth` / `rate` in orange (red if older than 15 min) |
| `prs.at` = null and an error | Counters show `--`, the error is in Z4 |
| `review.n = 0` | Z6 shows `mine.items`; `repo#num` is gray instead of the accent color (so it is clear these are my PRs and not a review queue). If both counters are 0: `nothing open` |
| Draft | The whole row is gray |
| `NO LINK` (30 s without snapshots) | A red `NO LINK` in Z0; all data colors are dimmed to gray, the lamps are off; countdowns keep ticking |
| Sleep (BOOT held ≥ 1 s) | The screen goes dark at once, the board falls asleep when the button is released; it wakes on a press, through the boot screen (§6) |

## 4. Colors

The RGB565 palette comes from claude-esp32bar. **One change:** the color of the
status word now matches the traffic light. In claude-esp32bar `working` was green
and `idle` was blue, which was confusing.

| Name | RGB565 | Where |
|---|---|---|
| `C_BG` | `0x0000` | background |
| `C_TRACK` | `0x2124` | frames, empty bars, separators |
| `C_TEXT` | `0xE73C` | main text |
| `C_DIM` | `0x8410` | secondary text, dimming on `NO LINK` |
| `C_ACCENT` | `0xD2A6` | titles, the review tile frame (Claude orange) |
| `C_GREEN` | `0x2665` | `idle`, limit < 50 % |
| `C_YELLOW` | `0xE560` | `working`, limit ≥ 50 % |
| `C_ORANGE` | `0xFB60` | limit ≥ 80 %, PR warnings |
| `C_RED` | `0xF9C6` | `waiting`, limit ≥ 95 %, window marker, `NO LINK` |
| `C_LAMP_OFF_*` | dark versions of R/Y/G | unlit traffic light lamps |

## 5. Fonts

The font data comes from the U8g2 library and is drawn by Arduino_GFX
(`firmware/src/fonts.*`). All fonts used for data include Cyrillic.

| Constant | Font | Where |
|---|---|---|
| `F_SMALL` | `6x13_t_cyrillic` | detail, meta line, chips, PR rows, countdowns |
| `F_SMALL_B` | `6x13B_t_cyrillic` | header, `PULL REQUESTS` |
| `F_MED` | `9x15_t_cyrillic` | project name |
| `F_PCT` | `7x14B_tr` (ASCII) | limit percentages |
| `F_STATUS` | `helvB18_tr` (ASCII) | status word, boot screen title |
| `F_BIG` | `logisoso28_tn` (digits) | PR counters |

Interface captions are short and in English (Q7). The agent truncates strings
with `…`, which these fonts don't have, so the firmware replaces it with `...`
(also 3 bytes). The firmware then trims strings to the width in pixels. Sizes
are checked on the real screen.

**The window marker** on a limit bar is white over the fill and red over the
empty track, so that it stays visible on a red bar at ≥ 95 % too.

## 6. Brightness and sleep

Backlight: 100 % on the cable (`BL_FULL`), 40 % on battery (`BL_BAT`; "no cable"
comes from `power.cpp`, and a USB link counts as a cable), 10 % after 10 min of
`NO LINK` (`BL_DIM`). When the link comes back or the cable is plugged in, the
level is recalculated at once. Nothing else dims: "dim after N minutes without
events" was tried and removed, because a single step when the cable is unplugged
is enough. The button doesn't change the brightness (no need). One function
decides: `applyBacklight()` in `main.cpp`.

**Sleep** is on the BOOT button, to carry the board around without draining the
battery:

- hold for 1 s (`SLEEP_HOLD_MS`): the backlight and the panel (`SLPIN`) go off at
  once, as a sign that you can let go; the RGB LED goes off, Wi-Fi closes the
  client (the agent sees the disconnect immediately) and turns off;
- once the button has been released for 100 ms in a row (`SLEEP_QUIET_MS`; ext0
  is level-triggered, so with the button still down the board would wake right
  up), the ESP32 enters deep sleep. The backlight, the amplifier and both CS
  lines are held at safe levels (`gpio_hold_en`, HARDWARE §3.13);
- pressing BOOT wakes it (ext0 on IO0 = LOW), and so does RESET. It is an
  ordinary boot: boot screen, Wi-Fi, `hello` with `rst: deepsleep`, then the
  agent sends a snapshot. The press that woke the board doesn't put it back to
  sleep: only a press after a release counts.

There is no info screen any more: version, uptime, memory, counters, network and
battery arrive in `hello` (agent log, `scripts/wifi.sh status`).

## 7. On-board RGB LED

Mirrors the traffic light: red for `waiting`, yellow (R+G) for `working`, green
for `idle`, off for `off` or `NO LINK`. The LED is common-anode and lights on
LOW. The brightness is set by PWM. Disabled with the `RGB_MIRROR 0` flag.
