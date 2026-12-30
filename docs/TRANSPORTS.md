# Transports: USB, Wi-Fi, Bluetooth and firmware builds

| | |
|---|---|
| Status | USB works. Wi-Fi is version 1, verified on the board (2026-11-19). Bluetooth LE is version 1, verified end to end (2026-11-25) |
| Related documents | [SPEC](SPEC.md) · [ARCHITECTURE](ARCHITECTURE.md) · [PROTOCOL](PROTOCOL.md) · [HARDWARE](HARDWARE.md) |

Why: to unplug the cable and carry the board away from the laptop (the board has
a Li-Po connector and a charger), and to get a home version of the same device
along the way. The principle stays: **the snapshots are the same, only the link
changes**. Every link carries the same JSON lines ([PROTOCOL](PROTOCOL.md)):
`hello` → snapshots → `ack`. The agent picks the link, the board accepts
snapshots from any of them.

## 1. Firmware builds

Each transport is its own PlatformIO environment; the code is shared and gated by
the `WM_WIFI` / `WM_BLE` flags. All of them use the `min_spiffs.csv` partition
table (two 1.875 MB slots instead of 1.25): Wi-Fi + BLE didn't fit into the old
slot. NVS stays where it was, so networks and the pairing key survive a change of
build.

| Environment | Links | Flash | Free heap (hello) | When |
|---|---|---|---|---|
| `e32r32p-wifi-ble` (**default**) | USB + Wi-Fi **or** BLE: one radio per boot, switched by a command | 1.37 MB | Wi-Fi: ~109 KB, BLE: ~90 KB | everywhere: Wi-Fi at home and in the office; BLE in a hotel, on a train or with client isolation (`scripts/radio.sh`) |
| `e32r32p-wifi` | USB + Wi-Fi | 1.13 MB | ~150 KB | when you surely don't need Bluetooth and want the most memory |
| `e32r32p-ble` | USB + Bluetooth LE | 0.87 MB | ~90 KB | BLE only |
| `e32r32p` | USB only | 0.55 MB | ~200 KB | radio off, less heat |

```bash
scripts/flash.sh                 # default (e32r32p-wifi-ble)
scripts/flash.sh all             # the same, explicitly
scripts/flash.sh wifi | ble | usb
scripts/radio.sh                 # what is running now
scripts/radio.sh wifi | ble      # switch the radio (over USB, ~6 s, no reflash)
```

**One radio per boot** (`radio.cpp`). The `e32r32p-wifi-ble` build has both
radios but turns on one: the choice is stored in NVS (`wmnet/radio`) and changed
by `cmd radio` over USB; the board answers and restarts into the new mode. Until
a choice is made, it is Wi-Fi if there is a saved network, otherwise BLE. On a
board in BLE mode, `wifi.sh here` / `add` save the network and switch the board to
Wi-Fi themselves.

Why a restart: the Bluetooth controller memory (~46 KB) can be given to the heap
only before the controller starts, and it can't be taken back. When booting into
Wi-Fi, the first thing `radio::begin()` does is release it with a single
`esp_bt_mem_release(BTDM)` call. The Arduino core would do this by itself, but it
doesn't when a BLE library is linked in; and when it does, it goes in parts
(classic, then BLE), and the controller sections stay occupied. So its
`bleInUse()` / `btClassicInUse()` checks are overridden ("in use"). In BLE mode
Wi-Fi simply isn't started, and the BLE receive buffer (6 KB) is taken from the
heap only in that mode.

**Memory, measured 2026-11-29** (free heap: after the screen → in `hello`):

| | after the screen | `hello` | under load |
|---|---|---|---|
| both radios at once (before 2026-11-29) | 109 KB | 38 KB | 29–31 KB, `heap_min` **5 KB** (2026-11-25, office) |
| `e32r32p-wifi-ble`, Wi-Fi mode | 161 KB | 109 KB | 99–101 KB, `heap_min` 96 KB (agent over Wi-Fi, home) |
| `e32r32p-wifi-ble`, BLE mode | 116 KB | 90 KB | 91 KB, `heap_min` 88 KB (agent over BLE) |
| `e32r32p-wifi` | 203 KB | ~150 KB | — |

Wi-Fi mode is ~40 KB short of the build without Bluetooth: NimBLE statics
(+14 KB `.bss`) and the BT controller code, which the linker puts into IRAM/DRAM
regardless of the mode. The screen canvas (55 KB) and the Wi-Fi buffers are the
same as always. `hello` reports `heap` and `heap_min`.

## 2. Options

### 2.1. USB serial: available

The cable provides power and the CH340C at 115200. Nothing to set up, works on
any network and without one (decision D1). The downside is the cable. On macOS
opening the port restarts the board (HARDWARE §3.6).

### 2.2. Wi-Fi: TCP + mDNS, version 1

```
laptop                                    board (on the same network)
wm-agent ──getaddrinfo("work-monitor-0230.local")──▶ mDNS answer: 192.168.1.80
wm-agent ──TCP connect :7777──────────────────────▶ single-client server
         ◀── {"t":"hello",…,"link":"wifi","nonce":"9f…"}
         ─── {"v":1,"t":"auth","mac":HMAC(key, nonce)} ──▶ check
         ─── snapshots / ◀── ack  (the same lines as over USB)
```

- **Who connects to whom.** The agent connects to the board. The laptop doesn't
  need to accept incoming connections: on a corporate Mac that means a firewall
  prompt or a policy ban.
- **Discovery.** The board announces itself over mDNS as
  `work-monitor-XXXX.local` (XXXX is the tail of the MAC) and as the `_wmon._tcp`
  service. macOS resolves `.local` names itself, so `getaddrinfo` is enough for
  the agent, with no new dependencies. The fallback is the IP the board reported
  during pairing and reports over USB each time it joins a network.
- **Protocol.** Raw JSON lines over TCP rather than HTTP: a two-way stream with
  the same `hello`/`ack`, the agent loop waits for the socket in the same
  `select()` as the port, and a drop is visible right away. Port 7777.
- **Link selection (agent).** If the board is paired, Wi-Fi first, then USB. A
  board on Wi-Fi with the cable plugged in means the cable only charges it: the
  agent doesn't open the port and doesn't restart the board. Unplug the cable
  and nothing changes. If Wi-Fi is gone (the laptop moved to another network),
  the agent takes USB if there is a cable. Wi-Fi is retried every 5 s while there
  is no link; name resolution is limited to 2 s so as not to delay the switch to
  USB.
- **Board.** Joins one of the saved networks (up to 4, in turn if the current one
  doesn't respond), runs mDNS and the server. It accepts snapshots from any link;
  a second TCP client replaces the first (the agent reconnected). A client that
  sends nothing for 60 s is disconnected. Wi-Fi power saving (modem sleep) is on:
  a latency of 0.1–0.3 s, within NFR-1.
- **Header.** When snapshots arrive over Wi-Fi, there is a signal strength glyph
  on the left (4 bars by RSSI). Over USB it is a plug.
- **A Wi-Fi drop** is noticed by the agent through a closed socket, or when there
  is no `ack` within 3 s after a snapshot (TCP either delivers or breaks, so
  silence means the board is gone). For USB the earlier rule applies: 3 snapshots
  without an `ack`.

**Verified 2026-11-19** (2.4 GHz home network, board with a Li-Po):

| Scenario | Result |
|---|---|
| Pairing with `scripts/wifi.sh add` | network and key on the board, an IP ~1 s after the command, signal −49 dBm |
| First Wi-Fi attempt from the LaunchAgent | `No route to host`, fell back to USB: Python needs the Local Network permission; after granting it, Wi-Fi right away |
| Agent on USB, cable unplugged | port gone → Wi-Fi after 2.2 s, the board didn't restart |
| Agent on Wi-Fi, cable plugged in and out | nothing: the same TCP link, no restart |
| Cable out / in with a Wi-Fi link (firmware with the battery in the header) | `usb_pwr` false / true after 4–6 s, the link stays, `boots` unchanged |
| Cable unplugged without a battery | the board turned off (expected); battery connected: it booted, joined Wi-Fi by itself, the agent connected |
| After flashing | the agent was ready before the board got its IP (8.5 s after start) and settled on USB, as link selection intends |

### 2.3. Bluetooth LE, version 1

```
laptop                                                        board
wm-agent ── Unix socket ──▶ wm-ble bridge (Swift, CoreBluetooth) ── BLE ──▶ GATT service
         ◀── {"t":"hello",…,"link":"ble","nonce":"…"} ◀─── TX notification
         ─── auth, snapshots ──▶ RX writes in MTU-sized chunks ──▶
```

- **Board** (`firmware/src/link_ble.cpp`, NimBLE): a peripheral named
  `work-monitor-xxxx` (the same as mDNS), one central. A service with two
  characteristics: the agent writes lines to RX (write without response, in
  MTU-sized chunks), the board answers with TX notifications, also in chunks.
  While someone is connected the board doesn't advertise, so a second central
  won't find it. Advertising follows Apple's guidelines: every 20 ms for the
  first 30 s after start or a disconnect, then every 152.5 ms; the Mac finds the
  board and connects in 1–3 s. After 60 s of silence the board disconnects (as
  with TCP); it also does so if the central unsubscribed from TX, or connected
  but didn't subscribe within 10 s, so that it doesn't stay silent on the air.
- **Mac** (`host/ble/`): Python can't use CoreBluetooth without `pyobjc`, and
  Bluetooth is under TCC, so the bridge is its own `.app` in its own LaunchAgent,
  like the calendar helper ([ARCHITECTURE §3.7](ARCHITECTURE.md#37-calendar-and-slack-fr-d)).
  The Bluetooth permission is asked once. The bridge listens on
  `<state>/ble.sock`: when the agent connects, the bridge scans by service UUID,
  connects, subscribes to TX and then just moves bytes. If it doesn't find the
  board within 6 s, or the board goes away, it closes the socket. When the agent
  disconnects, it releases the board. Without the agent it doesn't scan.
- **For the agent** this is one more link with the same `fileno/read/send/close`
  (`transport/ble_link.py`). An attempt is a connection to the socket; it becomes
  a link only when `hello` arrives (waiting up to 10 s), so failed attempts are
  not logged, only counted in the line written on success.
- **Order of links**: Wi-Fi → BLE → USB. A failed BLE attempt postpones the next
  one by 15 s *from the moment of failure*, so that USB has time to connect.
  While a link works, the agent doesn't change it (plug the cable in while on BLE
  and nothing happens, same as with Wi-Fi). A BLE drop is a closed socket or no
  `ack` for 5 s.
- **Security** is the same as for Wi-Fi: a `nonce` in `hello`, an HMAC with the
  pairing key (one key for both radios), `cmd` over USB only. The air link is not
  encrypted (BLE without bonding): a snapshot can be captured with a sniffer
  within ~10 m.
- **Header**: with snapshots over BLE, a Bluetooth rune in place of the link
  glyph.
- Pros: doesn't depend on the network, so it works in an office with client
  isolation, a hotel with a captive portal, on a train. Cons: ~10 m, one more
  helper with a permission, and one boot has either BLE or Wi-Fi (§1).

**Verified 2026-11-25** (`e32r32p-wifi-ble`, board on battery): the bridge finds
the board in 0.8–3.3 s, the link is ready in 2.4–5 s, snapshots flow, the rune is
in the header. Mac sleep turns Bluetooth off (`bluetooth off` in `ble.log`);
after waking up the agent reconnects by itself.

**Found and fixed 2026-11-29** (stress test: bridge sessions back to back and
with 10–120 s pauses, with the board's log over USB in parallel):

- Advertising every 200–300 ms: the Mac found the board in 0.2 s one time and not
  at all within 6 s another (2 of 8 sessions), which looks like beating against
  the macOS scan windows. With Apple's intervals: 20 ms gives ~1.1 s (8 of 8);
  after that, 211.25 ms gave up to 5.8 s (right at the bridge's 6 s), 152.5 ms
  gives 1.0–3.3 s (7 of 7).
- NimBLE's `advertiseOnDisconnect()` sometimes didn't resume advertising after a
  disconnect (when the bridge gave up mid-connection), and the board stayed
  silent until a restart. Now `poll()` restarts advertising and checks every 2 s
  that it is running while nobody is connected.
- A central that connected but didn't subscribe held the connection forever (the
  idle timeout counted only after the subscription). Now it is 10 s.

### 2.4. Rejected and fallback options

| Option | Why not |
|---|---|
| The board connects to the agent (the agent is the server) | The laptop accepts incoming connections: firewall, policy. The board has to know the laptop's address, which changes |
| HTTP `POST /api/v1/state` (the earlier plan) | One-way, a drop isn't visible, a new connection for each snapshot |
| A cloud relay (MQTT, tunnel) | Needs a server and internet; meeting and PR titles leave the laptop (NFR-4) |
| Phone hotspot | Not an option but a workaround for 2.2: the laptop and the board both join the phone, and Wi-Fi works anywhere |

### 2.5. Comparison

| | USB | Wi-Fi | BLE |
|---|---|---|---|
| Cable | required | no | no |
| Range | the cable | the whole network (home, floor) | ~10 m |
| Other people's networks (office, hotel) | works | often doesn't (client isolation) | works |
| On the Mac side | pyserial | stdlib | Swift bridge + Bluetooth permission |
| Board on battery | — | ~4–8 h | longer |
| Flash (1.875 MB slot) | 28 % | 57 % | 44 % (Wi-Fi + BLE: 70 %) |
| Status | available | v1 | v1 |

## 3. Pairing

Once, over the cable, with the agent stopped (the agent holds the port; the
scripts stop and start it themselves):

```bash
scripts/wifi.sh here             # the network this Mac is on now (you came to a new place)
scripts/wifi.sh add "Network"    # password: from the Keychain or a hidden system dialog
scripts/wifi.sh status           # what the board knows and what it is connected to
scripts/wifi.sh forget           # erase the networks and the key on the board and the laptop
scripts/ble.sh pair              # key only (BLE build; with Wi-Fi, add/here already sets it)
scripts/ble.sh status            # the bridge, its permission, the pairing
scripts/radio.sh wifi | ble      # two-radio build: which one to turn on (sets the key for BLE itself)
```

**`wifi.sh here`** is the same as `add`, but it finds the network itself:

- The name: `ipconfig getsummary`, then `system_profiler`. Since macOS 14.4 both
  return `<redacted>` if the caller has no location access. In that case the
  script shows the known networks (the first is usually the current one) and asks
  you to pick: by number in a terminal, or from a system list without one. To
  stop it from asking, run `sudo ipconfig setverbose 1` once.
- Visible even without the name: the channel and the security of the current
  network. Open: no password is asked. WPA-Enterprise: refused (the board can't
  do a login). 5/6 GHz: a warning that the board needs 2.4 GHz under the same
  name.
- After the board's `net`, a check from this Mac: TCP to the board and its
  `hello`. If that fails (client isolation, or the terminal has no Local Network
  permission), the script says so: the agent will stay on BLE / USB. A captive
  portal doesn't bother the board: it needs only the laptop, not the internet.
- The board stores up to 4 networks; a fifth pushes out the oldest.

**Verified 2026-11-24** (an open hotel network with a captive portal, the Mac on
5 GHz, the `e32r32p-wifi-ble` build): macOS hid the network name, the channel and
"open" were visible; the board joined the 2.4 GHz part of the same network in
~4 s (−42…−71 dBm); the check from the Mac gave `No route to host`: client
isolation, the agent stayed on USB. An old bug in cycling through networks
turned up there as well: with two or more saved networks, `WiFi.begin` was called
while the driver was still trying to join the first one (the core's
auto-reconnect), and failed (`sta is connecting, cannot set config`), so the
board was stuck on network #0 forever. Now `switchNet()` first aborts the attempt
(`disconnect`, reason ASSOC_LEAVE, which auto-reconnect leaves alone) and joins
the next network 300 ms later; after a restart the board moved to the second
network in 16 s.

**Verified 2026-11-29** (home): `radio.sh ble` → the board is on BLE in 6 s;
`radio.sh wifi` → back on the home network in 9 s (joined 3.5 s after boot,
starting with the last working network), agent over Wi-Fi.

**Verified 2026-11-25** (office, WPA2/WPA3 guest network, the Mac on 5 GHz): the
name was picked from the list, the password came from the Keychain, the board
joined the network, the Mac can see it (TCP `hello` in 0.33 s), the agent works
over Wi-Fi. But the board joined only after 52 s, not right away: `wifi here`
opens the port → the board restarts and begins with network #0, which isn't
around; the core retries a failed first join once by itself, and our
`WiFi.begin` landed in that retry (`sta is connecting`), so the new network had
to wait for a full cycle (3 × 15 s). Fixed: if the driver refuses, `disconnect`
again and retry after 300 ms (up to 10 times), and after boot the board starts
with the network it was last online on (NVS `wmnet/last`), so in a new place it
returns to the network within seconds after `here`. The agent now also takes the
board's IP from its `hello` (`wifi.ip`): over BLE the `net` line doesn't reach
it, and mDNS often doesn't answer on large networks.

How pairing works:

1. The network name is an argument: on macOS 15 the command line can't see the
   name of the current network (`<redacted>`).
2. The password: `security find-generic-password -D "AirPort network password" -a <network> -w`
   (macOS asks for permission to access the keychain). If the password isn't
   there, a hidden input dialog through `osascript`. The password is not printed
   and doesn't end up in the terminal history.
3. The pairing key is 128 random bits (`secrets.token_hex(16)`), one per
   laptop–board pair; it is reused on a repeated `add`.
4. `{"t":"cmd","cmd":"wifi_add","ssid":…,"psk":…,"token":…}` goes over USB. The
   board saves the network (up to 4) and the key in NVS, connects and sends
   `{"t":"net","ip":…,"host":…,"ssid":…,"rssi":…}` over USB.
5. The agent saves `{"host","ip","port","token"}` to
   `~/.config/work-monitor/device.json` (mode 600) and works over Wi-Fi after a
   restart.

The board accepts `cmd` commands **over USB only**: physical access to the cable
is the authorization. There is one pairing key for both radios (`pairkey.cpp`,
NVS `wmnet/tok`, the same place as in the first Wi-Fi firmware). In `device.json`
the Wi-Fi fields are joined by `name`, the board's advertised name; for BLE the
key is enough.

## 4. Security

- **A stranger on the same network can't draw on the screen:** after a connection
  the board sends a random `nonce`, the agent answers with
  `HMAC-SHA256(key, nonce)`. The key isn't sent over the network. Without a
  correct answer, snapshots are rejected (`err auth`) and the socket is closed.
- **The data isn't encrypted** (v1): a snapshot contains meeting titles, PRs and
  the Claude action detail. At home the encryption of the network itself (WPA2)
  is enough. For other people's networks the plan is TLS with a pre-shared key
  (TLS-PSK: Python ≥ 3.13 supports it; on the ESP32 it is mbedTLS, ~30–40 KB of
  memory).
- The Wi-Fi password is stored in the board's NVS in plain text, as on any
  ordinary ESP32 device. To erase it: `scripts/wifi.sh forget`.

## 5. Power and battery

- 1.25 mm Li-Po connector, TP4054 charger at ~290 mA (HARDWARE §1). The voltage
  is on IO34 through a divider (×2 expected, to be measured).
- Consumption: the screen with the backlight ~160 mA, Wi-Fi another ~40–100 mA.
  For 1000 mAh: ~4–5 h at full brightness; ~8 h with a 15 % backlight and modem
  sleep.
- The header shows the link and the battery (UI.md Z0): the percentage from a
  typical Li-Po curve (`firmware/src/power.cpp`), and a bolt instead of the number
  on the cable. The cable is detected by the RX line: a powered CH340C holds its
  TXD high, without power the line drops to zero through the ESP32's internal
  pull-down (HARDWARE §3, item 12). In `hello`: `bat_mv`, `bat_pct`, `usb_pwr`.
  2026-11-19: 3820–3890 mV on battery with a ×2 divider, which is plausible. On
  USB without a battery the board shows ~4.1–4.2 V, the charger output on an empty
  connector, so the voltage alone can't tell whether there is a battery.
- On battery the backlight is at 40 % (UI.md §6). For carrying the board there is
  sleep by holding BOOT, and a press wakes it (FR-U5). Meanwhile the agent tries
  to connect every 5 s, as it does with a board that is turned off.
  Next: calibrating the curve with a full discharge.

## 6. Where Wi-Fi will not work

- Client isolation (guest, hotel and many office networks): the board and the
  laptop are on the same network but can't see each other. mDNS is often blocked
  as well.
- Corporate Wi-Fi with a login (WPA2-Enterprise): the ESP32 is capable of it, but
  this firmware doesn't support it, and a personal device on a corporate network
  is probably against the rules.
- What to do: USB, Bluetooth (a build with BLE) or a phone hotspot.
- **macOS 15, Local Network.** A LaunchAgent needs a permission to access devices
  on the local network (Privacy & Security → Local Network → Python). A denial
  looks like `No route to host` for the board's address; the agent writes a hint
  about it to the log once. Verified 2026-11-19: before the permission,
  `No route to host` and a fallback to USB; after it, Wi-Fi right away. Homebrew
  Python may get a new signature after an update, and then the switch has to be
  turned on again.

## 7. Roadmap

- [x] This document, the `e32r32p` / `e32r32p-wifi` builds.
- [x] Wi-Fi v1: pairing over USB, mDNS, TCP, HMAC, link selection in the agent, signal glyph; verified on a board with a battery.
- [ ] The agent is on USB and the board reported `net` (joined Wi-Fi): switch to Wi-Fi automatically (closing the port doesn't reset the board), so that the cable is charge-only again.
- [ ] Wi-Fi on other networks: phone hotspot, office, hotel; record what works.
- [x] Battery: percentage and cable in the header.
- [x] Battery: auto-dimming (40 % without the cable), sleep on the BOOT button.
- [ ] Battery: calibrate the curve with a full discharge.
- [ ] TLS-PSK for other people's networks.
- [x] Bluetooth LE: the `e32r32p-ble` / `e32r32p-wifi-ble` builds, the Swift bridge, the link in the agent.
- [x] `wifi.sh here`: the Mac's current network → the board, reachability check.
- [x] BLE on the board: end-to-end check (2026-11-25).
- [ ] BLE: snapshot latency, battery drain.
- [x] Wi-Fi: retry the join when the driver refuses + start with the last working network (2026-11-29).
- [x] `e32r32p-wifi-ble`: `heap_min` 5 KB with both radios at once (2026-11-25) → one radio per boot, `scripts/radio.sh` (2026-11-29).
- [ ] `radio` without a cable: the board is on BLE and a working Wi-Fi is around, so switch over the authorized radio (`cmd` is USB-only for now).
- [ ] `wifi here` without a cable: through the running agent over BLE (needs `cmd` over an authorized radio and `psk` encryption with the pairing key).
- [ ] OTA over Wi-Fi (flashing without a cable and without `pio`).
- [ ] Home version: a Home Assistant bridge from the agent (ARCHITECTURE §7).
