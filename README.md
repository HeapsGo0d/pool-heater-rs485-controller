# Pool heater RS485 controller

Local control of an **EvoHeat DHP-50R** pool heat pump over RS485 (Modbus RTU), replacing the cloud-dependent Aquatemp wifi module.

An ESP32-S3 running ESPHome sits on the heat pump main board's central-control port (port 3, connector CN13), polls it every 5 seconds and serves a password-protected web page. No Home Assistant and no cloud account are needed.

**Status:** version 1.0 has been installed and working since 8 December 2026. Live status, power on/off, heating setpoint, fault flags and firmware updates over wifi all work. Version 1.1 (installed 19 December 2026) adds "no reply" detection that works after start-up, named fault bits, a defrost indicator, a short event history, the day's compressor run time and starts, controller health figures and the MCP server. Its first read confirmed the E03 fault bit; see [Not yet tested on the unit](#not-yet-tested-on-the-unit) for what remains.

Version **1.1.1** (installed 19 December 2026) adds verified MCP readbacks and shows a failed temperature sensor as unavailable instead of −0.1 °C. On its first read both readback records were present, with the boot id and sequence numbers advancing on every 5-second poll. The YAML now needs its companion header `pool_heater_helpers.h` beside it for every compile; reads remain usable with older firmware, but the MCP write tools refuse to act without the readback records.

## Repository layout

| Path | What it is |
|---|---|
| `esphome/pool-heater.yaml` | ESPHome configuration for the controller; see version status above |
| `esphome/pool_heater_helpers.h` | Temperature validity and atomic control-readback helpers; keep beside the YAML |
| `esphome/secrets.yaml.example` | Template for the credentials file. Copy to `secrets.yaml` and fill in |
| `tools/evoheat_scan.py` | Read-only Modbus probe: passive listen, address scan, register dump |
| `tools/evoheat_peek.py` | Read-only: read any register(s). Needs `evoheat_scan.py` beside it |
| `tools/evoheat_write.py` | Guarded write tool: power, mode and setpoints only, with confirm and read-back |
| `mcp/pool_heater_mcp.py` | MCP server so Claude can read and control the heater through the web page. See [MCP server](#mcp-server) |
| `mcp/settings.json.example` | Template for the MCP server's settings (address and web login). Copy to `settings.json` and fill in |
| `docs/302020_00000028_communication_protocol.xls` | The manufacturer's register map. The "PC1002 with Centralized" sheet is the one this unit follows |
| `docs/Gullberg_Janson_poolVP_Modbus.pdf` | A scanned English copy of much of the same map from another brand of pool heat pump (3 pages, image only) |

The three Python tools were used with a USB RS485 adapter to work out the protocol before the ESP32 arrived. They remain useful as a second opinion if the controller ever shows something odd.

## Hardware

- **Heat pump:** EvoHeat DHP-50R. Main board sticker `35005-310569`, `V2.7`; over Modbus it reports software code 569 and board version 2.7.
- **Heat pump specs (from EvoHeat's documents):** 23 kW, rated water flow 125 L/min. The compressor is on/off, not inverter: register H12 (compressor type) reads 0, so compressor frequency and current always read 0.
- **Controller:** Waveshare **ESP32-S3-RS485-CAN-U**. The `-U` version has an external antenna and takes 7 to 36 V directly, so it runs from the board's 12 V with no converter. ESP32-S3 with 16 MB flash. An optional DIN-rail case is sold for it (91.6 × 23.3 × 58.7 mm). With the antenna inside the closed cabinet, wifi read about −59 dBm, so no antenna extension was needed.
- **For protocol work only:** a DSD TECH **SH-U11F** USB RS485 adapter (isolated, FTDI chip, TX/RX LEDs). Terminals used: `TXD+(A+)`, `TXD-(B-)`, `GND`. Leave `RXD+`/`RXD-` (RS422 only) and the `5V→` power output empty, and leave the 120 Ω jumper as it arrives. On Windows it shows as "USB Serial Port (COMx)" plus "USB Serial Converter"; no driver install was needed.
- **The original wifi module** (LinkedGo "WIFI_TXMK V1.4", an Aquatemp dongle built on an HF-LPT230 wifi module with a separate MCU) died from weathering. Its terminal block is +12V, 485A, 485B, GND, and it plugged into the panel bus (CN8). A replacement costs a few hundred dollars and keeps the cloud dependency, which is why this project exists.

### Main board connectors

| Connector | Labels | Use |
|---|---|---|
| CN2 | G, B1, A1, V | Port 1, for an inverter board. Empty on this unit |
| CN8 | G, B2, A2, V | Port 2, the panel and the original wifi module bus. **Don't use** |
| CN13 | V, A3, B3, G | Port 3, central control. **The controller goes here** |
| CN9 | V A B C D | Expansion valve. Leave alone |
| SWD header | 3V3/GND/SWD | Programming port. Leave alone |

CN13 is the separate four-way spring-lever block at the bottom right of the board. Read left to right on this unit: **V, A3, B3, G**. Bare wire ends push in; no plug is needed.

## Wiring

**Isolate mains power at the isolator before touching the cabinet.** V carries 12 V whenever the unit has power. Keep the controller's wires clear of the thick mains wiring and relays at the top of the cabinet, and fix the board so it can't shift onto the main board.

### Controller (permanent install)

| CN13 terminal | Waveshare ESP32-S3-RS485-CAN-U |
|---|---|
| V (12 V) | power terminal + |
| G (GND) | power terminal - |
| A3 | RS485 A+ |
| B3 | RS485 B- |

### USB RS485 adapter (protocol work only)

| CN13 terminal | Adapter |
|---|---|
| V | nothing, leave empty |
| A3 | TXD+(A+) |
| B3 | TXD-(B-) |
| G | GND |

**Only one device may poll port 3 at a time.** The adapter and the controller polling together will collide. The adapter can sit on the same terminals to listen.

If you see "unreadable reply" lines on an otherwise silent bus, A and B are swapped. Isolate the power before swapping them.

## Modbus settings

Confirmed on this unit, 3 to 4 December 2026:

- Port 3 (CN13) is silent until polled; nothing else talks on it.
- Slave address **1**
- **9600 baud, 8N1**
- Function **03** to read holding registers, function **06** to write a single register
- Temperatures are signed 16-bit values in tenths of a degree. `65535` means a sensor failure.
- Each read was answered in roughly 170 ms with no errors.

The register map comes from the "PC1002 with Centralized" sheet of [`docs/302020_00000028_communication_protocol.xls`](docs/302020_00000028_communication_protocol.xls). Its code 569 entry ("35005-310569") matches the sticker on this unit's main board. Two other sheets in the same file, a Chinese 1200-baud protocol using registers 3000 to 3038 and a data-types table, describe a different controller and don't apply here.

[`docs/Gullberg_Janson_poolVP_Modbus.pdf`](docs/Gullberg_Janson_poolVP_Modbus.pdf) has the same table for registers 1011 to 2020 and 2075 to 2084 (2021 to 2074 aren't in it). It adds two rows the XLS lacks, 1166 (R12, power-on temperature difference of an inverter heat pump) and 1173 (H38, use pressure sensor), and marks 2011 onwards as read-only.

### Registers used

"Confirmed" means observed behaving as described on this unit. "Map only" means taken from the documents in `docs/` and never read or tested on this unit. Values in the map's ranges are the documents' figures, not this unit's settings.

| Register | Meaning | Status |
|---|---|---|
| 1011 | Power (0 off, 1 on). Same as the panel's power button (the soft on/off, not mains) | Confirmed writable (4 December 2026). Reads back at once when written from port 3. When the panel changes power, it takes up to about two minutes to follow |
| 1012 | Mode (0 cooling, 1 heating, 2 auto) | Read confirmed. **Write never tested**, so the controller shows mode read-only |
| 1013 | Current setting temperature | Follows the panel, but with the same lag as 1011. heatpumps4pools reported that writing it didn't work. Not used |
| 1016 | Inlet water temperature | Confirmed on port 3 (read 0.0 on the panel bus). The controller uses 2046 instead |
| 1135 / 1136 / 1137 | R01 cooling / R02 heating / R03 auto setpoint | 1136 write confirmed (setpoint test, panel followed) |
| 1122 / 1138 | E07 "setting temperature of exhaust temperature" (map range 40 to 120 °C) / R04 restart band (map 0.0 to 10.0 °C) | Read-only on the page from version 1.1, polled once a minute. First read 19 December 2026: 66.0 °C and 1.0 °C, so both are in tenths. E07 is in the map's expansion valve block, so it is most likely the valve's target discharge temperature rather than a safety cut-out; shown as "Exhaust target". R04 matches the manual's 1 °C |
| 1140 to 1143 | Setpoint limits: cooling low/high, heating low/high | Heating limits read 15.0 / 38.0 °C. Used by `evoheat_write.py` |
| 1148 | H37 central control address | Read 0 on port 3 and 1 on the panel bus. Treated as unreliable |
| 2011 / 2012 | Status on/off / running mode | 2011 trails by about a minute. 2012 read 0 only on the first read after power-up and 1 thereafter, even fully off; it looks like "mode of the last run". Neither is used for "is it running" |
| 2019 | Outputs, bit flags: bit 0 compressor, bit 1 fan high speed, bit 2 fan low speed, bit 3 circulation pump, bit 4 four-way valve | Bits 0, 1 and 3 confirmed; they react at once, so this is the source of truth for running state. Bits 2 and 4 map only (never seen set) |
| 2020 to 2023 | EEV output, compressor frequency, compressor current, IPM temperature | EEV reads about 250 at rest. Frequency and current read 0 (on/off compressor). IPM reads 64986, probably a "no reading" marker (not confirmed). Not used |
| 2034 | Switch inputs, 1 = open, 0 = closed: bit 0 high-pressure switch, bit 1 low-pressure switch, **bit 2 water flow switch**, bit 3 remote on/off, bit 4 mode remote, bit 5 master/slave | Bit 2 confirmed 4 December 2026: clear with the pool pump running, set about 30 s after it stops, so flow = bit **not** set. Bits 4 and 5 read set (open) in every read; their names are map only. Bits 0, 1 and 3 read clear |
| 2045 to 2051 | T01 suction, T02 water in, T03 water out, T04 coil, T05 ambient, T06 exhaust, T07 compressor current | Confirmed (T01 to T06) |
| 2074 to 2077 | Fault flags. Bit names below | All four read 0 with no fault. **2074 bit 9 (E03) confirmed** 19 December 2026 during the daily pump-off (2074 = 512), with **2075 bit 3** ("water flow lockout", 2075 = 8) set at the same time. The lockout bit cleared when the unit was switched off at 09:10, E03 cleared the moment flow returned at 09:28, and the unit restarted by itself: the bit is a counter, not a block. Other bit meanings are map only. Version 1.1 names the set bits on the page ("Active faults") and shows 2074 bit 15 as "Defrosting" rather than a fault |
| 2083 / 2084 | Main board version / software code | Confirmed (27 = 2.7, 569) |

### Other registers in the map (never read or written on this unit)

All map only. Listed because they answer questions that came up; none is used by the controller or allowed by `evoheat_write.py`.

| Register | Map name | Map range |
|---|---|---|
| 1018 (H01) | Disable automatic restart | 0 no, 1 yes |
| 1026 (H12) | Compressor type | 0 = on/off compressor. Read 0 on this unit |
| 1081 to 1084 (P01 to P04) | Water pump mode (normal/special/interval), interval, run time, pump run before compressor | |
| 1101 to 1112 (D01 to D10) | Defrost settings | |
| 1116 to 1126 (E01 to E12) | Expansion valve settings | |
| 1139 (R05) | Shutdown temperature difference at constant temperature | 0.0 to 10.0 °C |
| 1144 (H34) | Ambient temperature for stopping the heat pump | −30 to 15 °C |
| 1145 (H03) | Temperature unit | 0 °C, 1 °F |
| 1149 (U02) | Water flow | |
| 1150 to 1161 | Two on/off timers (hour, minute, enable) | |
| 2052 to 2068 | AC fan output, pressure sensor, power figures, superheat, fan speeds, antifreeze temperature and others | |

### Fault flags (map only)

From the XLS. The panel codes are the map's; whether they match the codes in EvoHeat's own manual hasn't been checked.

- **2074:** bit 0 inlet water sensor (P01), 1 outlet water sensor (P02), 2 ambient sensor (P04), 3 coil sensor (P05), 4 suction sensor (P07), 5 discharge sensor (P081), 6 compressor over-current (E051), 7 high pressure (E01), 8 low pressure (E02), **9 water flow failure (E03)**, 10 primary winter antifreeze (E19), 11 secondary winter antifreeze (E29), 12 antifreeze (E07), 13 high discharge temperature, 14 inlet/outlet difference too big (E06), **15 defrosting**.
- **2075:** bits 0 to 5 are lockouts after more than 3 events (compressor overload, high pressure, low pressure, water flow, antifreeze, high discharge temperature); bits 6 to 15 are inverter driver faults (F01, F02, F03, F04, F17, F18, F20, F07, F08, input under-voltage).
- **2076:** inverter and power faults (input over-voltage, sampling voltage, F12, F19, F28, F27, F15, F16, F24, F22, input over-current, F25, IPM protection, DC fan driver board, pressure sensor PP, F26). On an on/off compressor most of these shouldn't apply.
- **2077:** bit 0 antifreeze, 1 antifreeze in heating mode, 2 EC fan feedback, 3 fan motor 1, 4 fan motor 2, 5 DC fan communication.

Two consequences, both untested: the daily pump-off should show as 2074 bit 9 (E03), and a defrost would show as 2074 bit 15. Version 1.0 treated any non-zero bit as "Fault active", so a defrost would have read as a fault. Version 1.1 leaves bit 15 out of "Fault active" and shows it as "Defrosting"; the first real pump-off and the first cold morning will show whether the map is right.

### Where the documents disagree

- The XLS marks registers 2011 to 2084 as "W" (2011 as "Write"); the Gullberg Janson PDF and the heatpumps4pools write-up mark them read-only. They are treated as read-only here and never written.
- The XLS packet-format sheet lists function 16 (write multiple) for writes. This unit accepted function 06 (write single), which is what the controller uses; `evoheat_write.py --fc16` is the fallback.
- 1013 is documented as a setting, but another owner found writing it didn't work. Setpoints are written to 1135 to 1137 instead.
- heatpumps4pools describes the panel/wifi port as a dead end for control; that matches what was found here (see below), so port 3 is used.

## How the protocol was worked out

Dates are December 2026. All captures used the USB adapter and `evoheat_scan.py`.

**3 December, on the old wifi module's cable (panel bus, CN8).** The bus is busy. Every 1.8 seconds the main board polls address 1 (the panel, which replies with its clock), polls address 2 (no reply; probably the empty seat of the dead wifi module, which is an inference) and broadcasts a full status block. Reads worked but collided with that traffic, so a device on this cable should only listen, never poll.
- A change on the panel travels by handshake: the panel sets a flag in register 3011 (64 for a setpoint change, 1 for power), the main board reads the changed parameter block (1091 or 1001) from the panel, clears the flag and rebroadcasts.
- After a power cycle the panel asks for everything (flag 0x8084, meaning inferred) and the main board writes blocks 1001 and 1091 back to it within 1.5 seconds. The expansion valve homes over about 20 seconds.
- A power cycle leaves the unit **off**; it must be switched on again at the panel.
- Posing as the wifi module at address 2 was kept as a fallback. It was rejected as the main route because each change means handing the board a whole 90-register block that also holds defrost, valve and compressor settings.

**4 December, on port 3 (CN13).** Silent until polled, every read answered first time, values matched the panel bus. Panel changes were followed through the snapshots in the register table above. Then the write tests, with `evoheat_write.py`:
- Heating setpoint 34.0 → 34.5: acknowledged, read back 34.5, the panel showed 34.5, and the restore to 34.0 was confirmed the same way.
- Power on: acknowledged and read back within a second; pump and fan outputs on 44 seconds later. Power off 60 seconds after on (before the compressor's usual start, about 72 seconds after power on): fan stopped, pump ran on.
- Flow switch: register 2034 bit 2 set about 20 to 30 seconds after the pool pump stopped.

**7 to 8 December:** ESPHome controller flashed and installed on CN13. GPIO17 (TX), GPIO18 (RX) and GPIO21 (transmit enable) all confirmed by it working.

## Design decisions

- **No Home Assistant.** ESPHome's built-in web page for control, plus a planned MCP server so Claude can read and control it. The config has no `api:` section, so the board never reboots looking for Home Assistant.
- **Remote access** is meant to be through a VPN such as Tailscale. Never port-forward the web page to the internet.
- **Writes are limited** to 1011 (power), 1012 (mode) and 1135 to 1137 (setpoints). The register map also exposes compressor, expansion valve and defrost settings that could damage the unit; nothing here writes them.
- **Mode is read-only.** A mode write was never tested, a wrong mode could put a pool heater into cooling, and cooling is never used.
- **"Running" comes from the outputs register (2019)**, which reacts immediately, not from 1011 or 2011, which lag.
- **"No reply" is detected by the modbus controller, not guessed from stale values.** ESPHome keeps the last value of every sensor when the device stops answering, so version 1.0 could only say "No reply" before the first reply after a controller start. Version 1.1 uses the modbus controller's offline detection (three unanswered polls) to drive a "Heat pump link" indicator and the State line.
- **Events and the day's figures live on the controller**, saved in its flash, because there is no other computer always on. Flash writes are batched to at most one a minute and these values change a few times a day, so wear is not a concern. The one figure that would change every minute (compressor run time) is not saved.
- **The MCP server is a thin client of the web page.** It has no Modbus code and can only do what the page can do: read, switch power, set the heating setpoint. Mode stays read-only there too.
- **History** beyond the event list is still a later addition: a logger polling the web page's API, or the MCP server's `get_status` on a schedule.

## The web page

Sections: **Control** (power switch; heating setpoint 15 to 38 °C in 0.5 steps), **Status** (plain-language state, heat pump link, compressor, fan, pump output, water flow, defrosting, mode), **Temperatures** (water in, water out, the rise between them, ambient, suction, coil, exhaust, and two settings read from the heat pump: the expansion valve's exhaust target E07 and the restart band R04), **Today** (compressor run time and starts since midnight), **Faults** (fault active, active faults by name, last fault with date and time, the four raw flag registers), **Events** (recent events, newest first) and **Controller** (IP address, wifi signal, uptime, seconds since the heat pump last replied, reset reason, free memory, longest loop time, restart). The page also has a live debug log and a browser OTA upload, both behind the same login.

**Heat pump link** is on while the heat pump answers the 5-second polls. After three unanswered polls in a row (`max_cmd_retries: 2`) it goes off, State reads "No reply from heat pump", and the other values stop changing: they are the last ones seen, not current readings. It comes back on with the first reply. Both changes are noted in Recent events.

The State line is worked out in this order:

1. No reply from the heat pump
2. **On, no water flow**: switched on but the flow switch is open. This is the normal daily case when the pool pump timer stops: the unit raises E03 and restarts by itself when flow returns. It is checked before "Fault" so the daily pump-off doesn't read as a fault. Fault active and Last fault still record it.
3. Fault
4. Defrosting (2074 bit 15; map only, never seen on this unit yet)
5. Heating (compressor on)
6. Starting (fan on)
7. Pump running on
8. On, idle
9. Off

Trade-off: if an unrelated fault happens at the same moment as a loss of flow, State still says "On, no water flow". Check Fault active and the flag values if the heater doesn't restart once the pump comes back.

**Active faults** lists the set bits of registers 2074 to 2077 by the names in [Fault flags](#fault-flags-map-only), for example "E03 water flow failure". A bit the map doesn't name shows as "2077 bit 6". The names have never been confirmed on this unit; the raw flag values are still shown beside it. Bit 15 of 2074 is treated as "Defrosting" rather than a fault. **Last fault** records the date, time, names and raw flags of the most recent fault, and is kept across controller restarts. It is stamped when a fault bit newly appears (including one found at a controller start), not when a bit clears while others remain: on 19 December 2026 the "water flow lockout" bit dropped at power-off while E03 stayed, which the first build wrongly recorded as a new fault.

**Recent events** is a one-line history, newest first, of about the last six things worth knowing afterwards: controller started (with the reset reason, such as power on, software restart or brownout, stamped with the actual start time once the clock is known), heat pump link up or lost, power on or off (whether from the page or the panel), setpoint changes (likewise), no water flow and flow back, a fault raised (by name, when a bit newly appears) and cleared (when none remain), defrost started and ended, wifi dropped and back, and a firmware update starting. Compressor starts and stops are deliberately not listed, as several a day would push everything else out; see Today instead. The list is saved in the controller's flash, so it survives a restart and a power cut. The same lines go to the debug log with the tag `events`.

**Today** shows the compressor's run time since midnight (hours, two decimals, from the outputs register, so it is actual compressor time rather than time switched on; it stops counting while the heat pump link is down) and the number of compressor starts. Both reset at midnight Adelaide time. Starts are saved across controller restarts; run time is not (saving it would write flash every minute while heating), so after a restart it counts from the restart. If the controller starts on a new day, both are reset at the first clock sync.

The controller only writes to the heat pump when you press something on the page or call the MCP server's two write tools. The 5-second poll is reads only. If an automation is added later, it should write only when a value needs to change, as the board saves settings to permanent memory.

## Set up and flash

These steps are for Windows with Python already installed. They were used for the install on 7 to 8 December 2026 with ESPHome 2026.11.2. Version 1.1 was compiled with ESPHome 2026.12.1.

1. Install ESPHome:
   ```
   python -m pip install esphome
   python -m esphome version
   ```
   If `esphome` on its own isn't recognised, it isn't on your PATH; use `python -m esphome` everywhere.
2. Make a short folder with no spaces, for example `C:\esphome` (ESP32 builds on Windows can fail on long paths).
3. Copy `esphome/pool-heater.yaml` and `esphome/pool_heater_helpers.h` into it. Keep both files together for every compile and update.
4. Copy `esphome/secrets.yaml.example` into it as `secrets.yaml` and fill in:
   - `wifi_ssid`, `wifi_password`: your network. The board only uses **2.4 GHz** wifi.
   - `fallback_ap_password`: for the "Pool Heater Setup" hotspot the board creates if it can't join your wifi. 8+ characters.
   - `ota_password`: guards wireless firmware updates. ESPHome reads it from the file; you never type it.
   - `web_username`, `web_password`: the web page login.

   Keep the quotes, avoid `"` and `\` inside values, and use a different password for each line.
5. Optional test compile before the board arrives (the first one downloads the build tools and can take 15 minutes or more):
   ```
   cd C:\esphome
   python -m esphome compile pool-heater.yaml
   ```

### First flash, over USB

1. Find the board's COM port: run `python -m serial.tools.list_ports -v` with the board unplugged, plug it in with a USB-C **data** cable, run it again, and take the new entry. The ESP32-S3 shows as vendor ID `303A` (Espressif). Windows needed no driver.
2. Flash it, replacing `COMx`:
   ```
   python -m esphome run pool-heater.yaml --device COMx
   ```
3. If the upload can't connect: hold **BOOT**, press and release **RESET**, release **BOOT**, run the command again, then press **RESET** once after flashing.
4. Open `http://pool-heater.local` on the same wifi and log in. With nothing wired yet, State reads "No reply from heat pump", which is correct. If the name doesn't resolve, `ping pool-heater.local` or check the router's device list for the IP address.

### Updates over wifi

```
python -m esphome run pool-heater.yaml --device pool-heater.local --no-logs
```

No password prompt; ESPHome takes the OTA password from `secrets.yaml`. The board restarts and the page is back in about 20 seconds. The heat pump keeps running throughout; a controller restart sends it no commands.

`--no-logs` is there because the command-line log viewer was refused by the page's login after upload (probably the digest auth; not verified). The browser's Debug Log panel shows the same information.

Back up your `C:\esphome` folder, including `secrets.yaml`, somewhere safe. If the OTA password is lost, the fix is reflashing over USB at the heat pump.

## Using the Python tools

Requires `python -m pip install pyserial` and the USB RS485 adapter wired to CN13 as above. Replace `COM8` with your adapter's port. Each tool writes a log file in the folder you run it from.

```
python evoheat_scan.py --port COM8                       full run: listen, scan, dump (about 2 minutes)
python evoheat_scan.py --port COM8 --addr 1 --listen 0   quick snapshot of all registers
python evoheat_peek.py COM8 2034                         one register
python evoheat_peek.py COM8 2045 6                       six registers from 2045
python evoheat_write.py --port COM8 show                 read power, mode and setpoints
python evoheat_write.py --port COM8 test                 guided setpoint write-and-restore test
python evoheat_write.py --port COM8 setpoint 34.5
python evoheat_write.py --port COM8 power on
```

`evoheat_write.py` refuses any register other than 1011, 1012 and 1135 to 1137, refuses setpoints outside 15 to 38 °C or the unit's own limits, asks you to type `yes` before every write, never re-sends a write automatically, and reads the value back to confirm it.

## MCP server

`mcp/pool_heater_mcp.py` lets Claude read and control the heat pump. It runs on the PC (wherever Claude runs), not on the ESP32, and talks to the controller's web page over the local network or the VPN. It has four tools:

| Tool | What it does |
|---|---|
| `get_status` | State line, link, power, mode, setpoint, outputs, water flow, defrosting, all temperatures, the E07 (exhaust target) and R04 (restart band) settings, today's run time and starts, controller details |
| `get_faults` | Fault active, active faults by name, last fault, the raw flag registers, recent events |
| `set_power(on)` | Power on or off. Requires a fresh register read; skips an unchanged setting and confirms a change only from a new read after the command |
| `set_heating_setpoint(celsius)` | 15 to 38 °C in 0.5 steps. Uses the same fresh-read checks and avoids writing an already-satisfied setpoint |

It reads by opening the page's event stream (`/events`), which begins with the current value of every entity, so one request gives the whole picture. Writes go to the page's REST API. Nothing else is writable: there is no Modbus code in it and it cannot touch a register the page can't.

The writable Power and Heating setpoint entities show requested values immediately, so they are **not** used to verify a command. Version 1.1.1 also reads registers 1011 and 1136 through read-only sensors sharing the existing polling ranges. Each successful read publishes an atomic diagnostic record (`Power readback` or `Heating setpoint readback`) containing the value, a sequence number and a controller boot ID. Queued writes, failed reads and Modbus exceptions do not advance these records.

Before acting, the server waits for a new successful read of the target register. If it already matches, the tool returns `confirmed: true, write_sent: false` without writing. Otherwise it makes one POST, captures a read sequence after that POST, and waits for a later matching read from the same boot while the link is up. Each verification phase allows up to 15 seconds. A timeout, restart, lost link or uncertain delivery returns `confirmed: false` with a reason; the command is never retried automatically. `write_sent` means a POST was attempted, not that the heater accepted it. MCP control calls are serialized.

Older firmware lacks these readback records: the updated server can still read status, but refuses control until matching firmware is installed. There is no fallback to optimistic confirmation.

The event-stream reader handles both named initial events and subsequent ID-only updates. Connection/authentication has its own timeout; the four-second collection budget starts after connecting, with each receive bounded by the remaining budget.

A failed temperature sensor (raw `0xFFFF`) now appears unavailable rather than −0.1 °C. Water temperature rise is also unavailable if either water sensor is invalid, and MCP reports these values as JSON `null`.

Setting up, on the PC:

1. `python -m pip install mcp` (Python 3.10 or later).
2. Copy `mcp/settings.json.example` to `mcp/settings.json` and fill in the controller's address (`pool-heater.local`, or its IP address if that doesn't resolve) and the `web_username` and `web_password` from `secrets.yaml`. The file is in `.gitignore`.
3. Check it: `python mcp\pool_heater_mcp.py --check` prints the status as JSON and exits.
4. For the Claude desktop app, add it to `claude_desktop_config.json` (Settings > Developer > Edit Config) and restart the app:
   ```json
   {
     "mcpServers": {
       "pool-heater": {
         "command": "python",
         "args": ["C:\\path\\to\\pool-heater-rs485-controller\\mcp\\pool_heater_mcp.py"]
       }
     }
   }
   ```
   For Claude Code instead: `claude mcp add pool-heater -- python C:\path\to\mcp\pool_heater_mcp.py`.

It has been tested against a stand-in for the controller (digest login, event stream, both forms of entity URL that ESPHome has used) and over the MCP protocol with the SDK's own client, but not yet against the real controller.

## Regression tests

Install `mcp/requirements.txt`, then run from the repository root:

```
python -m unittest discover -s tests -v
```

This covers stale/failed readbacks, fresh confirmation, controller restarts, unchanged settings, limits, SSE updates and deadlines. The integration test launches the real MCP SDK over stdio and talks only to a loopback fake HTTP controller; it never reads your settings or contacts the heater.

The small C++ helpers can be tested with a C++17 compiler:

```
c++ -std=c++17 tests/test_firmware_helpers.cpp -o /tmp/pool-heater-tests
/tmp/pool-heater-tests
```

On Windows, choose an output path and compiler appropriate to your installation. For firmware validation, copy `esphome/secrets.yaml.example` to `esphome/secrets.yaml` using placeholder credentials, then run `python -m esphome config esphome/pool-heater.yaml` and `python -m esphome compile esphome/pool-heater.yaml` with ESPHome 2026.12.1. Compiling does not flash the device.

## Reading the numbers

- **Water temperature rise** is the quickest health check. EvoHeat's quick start guide gives a target of about 2 °C. On this unit it was 3.1 to 3.2 °C with the pool pump on low and 1.8 to 1.9 °C on high. A slow creep upward over weeks suggests a dirty filter or basket.
- **E03, no water flow** when the pool pump stops is normal per EvoHeat's manual; the unit restarts once flow returns.
- After a stoppage the unit won't restart for at least 3 minutes, and once at temperature it restarts when the pool falls more than 1 °C below the setpoint (EvoHeat manual).
- With the compressor stopped, suction, coil and exhaust drift toward the air temperature.
- The registers only show faults active at the moment of a read; there is no fault history over Modbus. EvoHeat's manual puts the panel's own fault history in menu 6.2.5. The controller's "Last fault" line is its own record since its last restart.

## Troubleshooting

- **Which COM port is the USB adapter?** Run this with the adapter plugged in. The FTDI adapter is the "USB Serial Port (COMx)" line; "USB Serial Device" entries belong to other hardware.
  ```
  Get-PnpDevice -PresentOnly | Where-Object { $_.FriendlyName -match 'COM\d|FT232|UART|Serial' } | Format-Table FriendlyName, Status, Class
  ```
  A different USB socket can get a different COM number. An FTDI line with status Error means the driver is missing (FTDI's VCP driver).
- **"Unreadable reply" lines on port 3:** A and B are swapped. On the panel bus they are just other devices' traffic.
- **Web page says "No reply from heat pump":** check the A/B wiring and that nothing else is polling port 3. With a fresh board, the transmit-enable pin (GPIO21) was the first suspect; it is now confirmed correct.
- **Python on Windows:** install with `winget install Python.Python.3.12` (native Windows Python, not WSL2). If `python` opens the Microsoft Store, turn off the `python.exe` and `python3.exe` App execution aliases in Windows settings.

## Not yet tested on the unit

Versions 1.1 and 1.1.1 were installed on 19 December 2026. The 1.1.1 readback records are confirmed present and advancing on the unit; a verified MCP write (`confirmed: true` from a fresh read) and the failed-sensor display have not yet been exercised against it. The following observations distinguish what has been confirmed on the unit from what remains:

Confirmed at the install on 19 December 2026: Heat pump link on with "Since last reply" at 1 s; Active faults reading "E03 water flow failure, water flow lockout" (flags 512 / 8 / 0 / 0) during the daily pump-off, which confirms the E03 bit and the decoder; E07 and R04 reading 66.0 °C and 1.0 °C (tenths scale confirmed); Recent events and Last fault written with real times; memory free 251 KB a minute after start.

Still to see:

- **Heat pump link** going off when the heat pump stops answering, and State reading "No reply from heat pump" (isolate the heat pump, or lift the A/B wires with the power off), then coming back.
- **Defrosting** showing on a cold morning rather than "Fault".
- **Recent events** and **Last fault** still being there after "Restart controller", and after a power cut.
- The start-up event carrying the reset reason (the first install wrote "unknown reason" because the reason is published a little after the clock syncs; fixed afterwards so the event waits for both).
- **Today** resetting at midnight, and at the first clock sync when the controller starts on a new day.
- Power and setpoint changes made at the panel appearing as events (with the usual lag of up to two minutes).
- Memory: "Memory free, lowest" on the Controller section should settle and stay put over a day. The additions are small, but watch it.
- **Since last reply** sitting under 6 s, and climbing when the link is lost.
- The MCP server against the real controller: the digest login over the event stream, and the two write tools.

## TODO

- [ ] **Try version 1.1 on the unit** and tick off the list above.
- [ ] **Confirm the fault bits.** The page now names them; capture the Faults section during the daily pump-off to check 2074 bit 9 (E03).
- [ ] **Defrost** is implemented from the map (2074 bit 15 shown as Defrosting, left out of Fault active). Confirm it on a cold morning.
- [ ] **Register 2034 bits 4 and 5** are set in every read. The map calls them the mode remote and master/slave switch inputs (1 = open). Ignored for now.
- [ ] **Mode control** is read-only. A mode write has never been tested, and cooling isn't used.
- [ ] **History** beyond Recent events (about six entries) and the browser tab's graphs: a logger polling the web page's API, or the MCP server's `get_status` on a schedule.
- [ ] **Compressor run time** is lost at a controller restart. If restarts turn out to be common, save it hourly.
- [ ] **High-discharge trip point** is still unknown. E07 (1122) read 66.0 °C and sits in the expansion valve block, so it is probably the valve's target rather than the cut-out; the map has no other candidate. The exhaust temperature during a long heating run will show how close to 66 °C it sits.
- [ ] **HTTPS for the web page.** ESPHome 2026.12 has the TLS plumbing for its ESP-IDF web server, but the `web_server` component (this page) still declares it needs plain HTTP because its event stream writes to the socket directly, and `captive_portal` does too, so there is no way to switch it on yet. Unlike the recorder, the certificate and key would be compiled in from `secrets.yaml` rather than made on the device. Revisit when `web_server` drops that requirement; until then access is over Tailscale with digest login. If HTTPS is wanted sooner, a Caddy proxy on the PC is the route, and the MCP server would then need a setting to trust its certificate.
- [ ] **Alerts (ntfy).** About 40 lines of YAML with `http_request`: fault raised, heat pump link lost for more than a few minutes, exhaust temperature within a few degrees of E07, no water flow for far longer than the pump's usual off period. The catch is where ntfy runs: the public ntfy.sh is a cloud service (the project has none so far, though control would stay local), and a self-hosted ntfy needs an always-on box. Decide that first.
- [ ] **Always-on box?** The same decision settles three things: alerts (self-hosted ntfy), history (a logger polling the page, or the MCP server's `get_status` on a schedule) and any energy logging. Without one, alerts mean ntfy.sh and history stays in the browser tab.
- [x] **MCP server**: built in `mcp/`, runs on the PC from the Claude desktop app (or Claude Code) over stdio. Needs trying against the controller.
- [x] **Stale comment in `pool-heater.yaml`** about GPIO21: fixed in version 1.1.

## Future considerations

Ideas looked at on 18 December 2026 and set aside, with the reason, so they aren't re-litigated from scratch.

- **History on the controller's flash.** ESPHome has no component for storing a time series or serving graphs from it; it would be a custom component plus a page, the sort of thing the recorder needed an SD card and its own firmware for. Six events in flash is about the limit of what ESPHome does gracefully. History belongs on a PC or box polling the page.
- **"Heat added" from water rise × flow.** There is no flow measurement, only a flow switch. The rise measured on this unit was 3.1 to 3.2 °C with the pool pump on low and 1.8 to 1.9 °C on high, so a rated-flow assumption would be out by about 40% depending on pump speed. If figures are wanted, first peek at the map's power registers (2052 to 2068) with `evoheat_peek.py`; on an on/off compressor they may read zero. Real kWh needs a current clamp on a spare ADC pin (ESPHome has a `ct_clamp` platform) or a Modbus power meter on a **second** UART, never on the heat pump's port 3 bus.
- **Scheduling (overnight setpoint, boost window).** The pool pump timer already gates heating, the pool's thermal mass makes an overnight setpoint change nearly pointless, and every write goes into the board's permanent memory. The panel has its own two timers (registers 1150 to 1161) if a schedule is ever wanted. Not planned.
- **Modbus error counters, CRC counts, raw register dump on the page.** ESPHome's modbus controller doesn't expose counters, and the link indicator with "Since last reply" covers the practical question. For a raw dump the Python tools remain the way.
- **"Safety watchdog" that forces a safe state when Modbus goes silent.** Not possible as framed: if Modbus is silent the controller can't write anything, and the heat pump runs on its own regardless, by design. The link indicator and events are the right response; an alert on top needs ntfy.
- **Web page polish (mobile layout, colours, dark mode).** The ESPHome page is what it is; a custom page is a different project.
- **Silent-mode or timer registers exposed for writing.** Nothing in the map is called silent mode; the timer registers are untested writes to a board that saves to permanent memory. Not without a reason.
- **Optional Home Assistant `api:` or MQTT.** Easy to add commented out (`api:` would need `reboot_timeout: 0s` so the board doesn't restart without HA), but nobody is asking for it.
- **Status LED on the Waveshare board** for link / fault / wifi, readable while standing at the unit. Cheap if the board's LED is on a usable pin; not checked.
- **DIN-rail case.** Waveshare sells one for this board (91.6 × 23.3 × 58.7 mm). A hardware decision for whoever is at the cabinet.

## Background

- The original wifi module's HF-LPT230 FCC manual: <https://fccid.io/2ACSV-HF-LPT230/User-Manual/Users-Manual-3552381>
- Home Assistant community thread on Aqua Temp controllers: <https://community.home-assistant.io/t/implementation-of-aqua-temp-controller/230400>
- Another owner's write-up (heatpumps4pools) also used CN13 and noted that writing register 1013 didn't work for them, which matches what was seen here.

