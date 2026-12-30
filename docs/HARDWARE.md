# Hardware: LCDwiki E32R32P (3.2" ESP32-32E Display)

Sources: [LCDwiki: 3.2inch ESP32-32E Display](https://www.lcdwiki.com/3.2inch_ESP32-32E_Display)
and the [E32R32P/E32N32P specification](https://www.lcdwiki.com/res/E32R32P/E32R32P_E32N32P_Specification_V1.0.pdf).
The model with touch is E32R32P (resistive, XPT2046), without touch it is E32N32P.

> **Q2.** A diagonal of 8.13 cm is 3.2", which means 240×320 and ST7789. Some
> store listings show photos of the 3.5" version, which has a different
> controller (ST7796) and 320×480. If your board turns out to be the 3.5" one,
> check the pins against its own LCDwiki page and build an `e32r35t` environment
> (there is a placeholder in `platformio.ini`).

## 1. Characteristics

| | |
|---|---|
| Module | ESP32-32E (ESP32-D0WD-V3), 2 LX6 cores, up to 240 MHz |
| Memory | 520 KB SRAM, **no PSRAM**, 4 MB QSPI flash |
| Screen | 3.2" IPS, **ST7789P3**, 240×320, 4-wire SPI, RGB565 (up to RGB666) |
| Touch | resistive, **XPT2046** on the **same** SPI bus as the screen |
| USB | Type-C, **CH340C** bridge, auto-program circuit (DTR/RTS → EN/IO0) |
| Power | 5 V over USB; consumption: screen only ~160 mA, backlight ~106 mA, everything including speaker and charging ~510 mA |
| Battery | 1.25 mm 2P connector, 3.7 V Li-Po (check the polarity!), TP4054 charger, ~290 mA |
| Audio | DAC → FM8002E amplifier → speaker connector |
| Other | microSD, RGB LED, RESET and BOOT buttons, I2C / SPI / UART / 2 input connectors |

## 2. Pinout

| Unit | Signal | GPIO | Note |
|---|---|---|---|
| **Screen** | CS | 15 | active LOW; strapping pin |
| | DC (RS) | 2 | HIGH = data; strapping pin |
| | SCK | 14 | shared with touch |
| | MOSI | 13 | shared with touch |
| | MISO | 12 | shared with touch; **strapping pin (flash voltage)** |
| | RST | — | wired to **EN** (resets the whole ESP32), the panel has no software-controlled reset line |
| | Backlight | 27 | HIGH = on, PWM through LEDC |
| **XPT2046 touch** | CS | 33 | active LOW |
| | IRQ | 36 | input only, LOW when touched |
| **RGB LED** | R / G / B | 22 / 16 / 17 | **common anode: LOW = lit** |
| **Audio** | DAC | 26 | |
| | Amplifier EN | 4 | **LOW = enabled**, HIGH = disabled |
| **Battery** | ADC | 34 | input only; measure the divider ratio (×2 expected). 2026-11-19: on battery `analogReadMilliVolts`×2 = 3820–3890 mV, which looks right; on USB without a battery ~4.1–4.2 V (the TP4054 output on an empty connector). Percentage: `power.cpp` |
| **microSD** | CS / MOSI / SCK / MISO | 5 / 23 / 18 / 19 | bus shared with the SPI connector |
| **BOOT button** | | 0 | active LOW; an ordinary button after boot |
| **SPI connector** | CS / SCK / MISO / MOSI | 21 / 18 / 19 / 23 | |
| **I2C connector** | SCL / SDA | 25 / 32 | |
| **UART connector** | RX / TX | 3 / 1 | the same UART0 as USB |
| **Inputs** | | 35, 39 | input only, no pull-ups |

## 3. Gotchas

1. **Screen RST = EN.** The panel can't be reset from software through a pin. We
   pass `GFX_NOT_DEFINED` as the RST pin, and Arduino_GFX does a software reset
   with the `SWRESET` command.
2. **Screen and touch share a bus** (14/13/12). While touch is unused, the
   screen owns the bus alone (`Arduino_ESP32SPI`, HSPI host). When touch is
   added, both move to one `SPIClass(HSPI)`: the screen through
   `Arduino_HWSPI(…, &hspi, true)`, touch through `XPT2046_Touchscreen` with the
   same `hspi`. Touch is read in a transaction at ≤ 2 MHz, the screen is written
   at 40 MHz.
3. **IO12 (MISO) is the flash voltage strapping pin.** If it is HIGH at boot,
   the flash gets 1.8 V and the board doesn't start. Don't pull IO12 up with
   anything.
4. **The amplifier may be on by default** (EN is active LOW). `boardInit()` sets
   IO4 = HIGH first, otherwise there may be hiss and extra current draw.
5. **The RGB LED is inverted** (LOW = lit). Set all three pins HIGH at startup,
   otherwise it lights up white.
6. **CH340C auto-reset, verified 2026-11-18.** On macOS **every time the port is
   opened, the board restarts** (`rst:0x1 POWERON_RESET`), even if `dtr=False,
   rts=False` are set before `open()`. Booting to `hello` takes ~1 s. A
   consequence, also found on real hardware: whatever the host sends right after
   opening arrives as a fragment without `\n` and sticks to the next line, which
   is then silently dropped. So the agent stays quiet until `hello`, and the
   firmware calls `seriallink::flush()` at the end of `setup()` (PROTOCOL §7).
   The agent keeps the port open all the time, so the board restarts only when
   the agent starts.
7. **The default Serial RX buffer is 256 bytes.** A snapshot of up to 4 KB
   doesn't fit. Call `Serial.setRxBufferSize(4096)` **before** `Serial.begin()`.
8. **UART0 is shared** by USB, the UART connector and the logs. Firmware logs go
   to the same stream as the protocol. Protocol lines start with `{`, logs don't.
9. **Color inversion.** ST7789 IPS panels usually need it (`ips=true` in
   `Arduino_ST7789`). Check with the color test (`DISPLAY_TEST=1`).
10. **Flashing while the agent is running** doesn't work: the port is busy. Use
    `scripts/flash.sh`, which stops and starts the agent.
11. **The CH340 driver on macOS** is built in; the port looks like
    `/dev/cu.usbserial-XXXX`. With the WCH driver installed it is
    `/dev/cu.wchusbserial-XXXX`. The agent searches by VID:PID and doesn't care
    about the name.
12. **Is the cable plugged in?** There is no VBUS line on a GPIO. The sign is RX
    (IO3): a powered CH340C holds its TXD high, without power the line floats.
    The Arduino core pulls RX up, which always reads as "high", so
    `power::begin()` switches the pull to down. Disable with `-D USB_SENSE=0`
    (then "cable" = the USB link only). While charging, the voltage on IO34 is
    too high (the CV phase is 4.2 V), so the percentage isn't shown on the cable.
    Verified 2026-11-19: Wi-Fi link, cable out → `usb_pwr=false`, in → `true`,
    without a restart; the change shows after 4–6 s (two measurements 2 s apart).
13. **Deep sleep** (BOOT button, UI.md §6). It wakes by ext0 on IO0 (an RTC pin).
    In sleep the digital outputs are released and float, so `boardSleep()` uses
    `gpio_hold_en` to latch the backlight (27 = LOW), the amplifier (4 = HIGH,
    otherwise it turns on) and both CS lines (15, 33 = HIGH). The hold survives
    the wake-up and IO0 stays an RTC pin, so `boardInit()` first sets the levels
    and then calls `gpio_hold_dis` and `rtc_gpio_deinit(0)`; otherwise the
    backlight and the button are dead. The ESP32 itself draws ~10 µA in sleep,
    but the 3.3 V regulator, the battery divider on IO34 and the TP4054 stay on
    the board; we don't know their current and can't turn them off, and only a
    multimeter will give the real figure. For a true zero, disconnect the
    battery. IO0 is a strapping pin, but it isn't re-read after sleep: verified
    2026-11-19, pressing BOOT → `rst:0x5 (DEEPSLEEP_RESET),boot:0x17`, a boot
    from flash and not the download mode.

## 4. Bring-up checklist (phase 0)

- [x] `pio run -e e32r32p -t upload` flashes the board without pressing BOOT/RESET by hand (CH340 `1A86:7523`).
- [ ] `DISPLAY_TEST=1`: red, green, blue, white, black; the colors are right (if not, flip `ips`).
- [ ] Orientation: portrait, USB-C at the bottom or at the top, whichever stands better on the desk. Record the chosen `DISPLAY_ROTATION` (0 or 2).
- [ ] The fixtures (`python -m wm_agent send fixtures/*.json --wait 5`) look well proportioned, the text is readable at arm's length, the Cyrillic in `state_edge.json` is displayed.
- [x] Sleep: holding BOOT turns the screen off, the board sleeps after the release; a press wakes it (`rst: deepsleep` in `hello`) and the picture comes back. Verified 2026-11-19 on the cable.
- [ ] Sleep current from the battery (multimeter in series): ____ mA.
- [ ] The RGB LED blinks R → G → B at boot and goes out; it doesn't light up white at startup.
- [ ] The speaker is silent, no hiss.
- [x] `python -m wm_agent send --probe`: **yes, it resets** on every open (see §3.6).
- [x] `python -m wm_agent send --big`: 4000 bytes → `ack`, 4200 bytes → `err too_long`.
- [x] Memory after startup, with the 55 KB zone buffer already allocated: heap 263 KB, largest block 110 KB.
- [x] All fixtures are accepted; rendering takes 46–96 ms per snapshot.

## 5. For later

- An external SK6812 traffic light (as in claude-esp32bar) if the on-board LED
  and the screen turn out not to be enough: data on IO21 (SPI connector) or IO32
  (I2C connector), 3V3 power.
- An ambient light sensor on I2C (IO25/IO32) for automatic brightness.
