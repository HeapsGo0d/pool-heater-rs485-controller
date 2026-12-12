# Pool heater RS485 controller

Local control of an **EvoHeat DHP-50R** pool heat pump over RS485 (Modbus RTU), replacing the cloud-dependent Aquatemp wifi module.

An ESP32-S3 running ESPHome sits on the heat pump main board's central-control port (port 3, connector CN13), polls it every 5 seconds and serves a password-protected web page. No Home Assistant and no cloud account are needed.

**Status:** version 1.0 installed and working since 8 December 2026. Live status, power on/off, heating setpoint, fault flags and firmware updates over wifi all work. The MCP server is not built yet (see [TODO](#todo)).

## Repository layout

| Path | What it is |
|---|---|
| `esphome/pool-heater.yaml` | ESPHome configuration for the controller (the version running on the unit) |
| `esphome/secrets.yaml.example` | Template for the credentials file. Copy to `secrets.yaml` and fill in |
| `tools/evoheat_scan.py` | Read-only Modbus probe: passive listen, address scan, register dump |
| `tools/evoheat_peek.py` | Read-only: read any register(s). Needs `evoheat_scan.py` beside it |
| `tools/evoheat_write.py` | Guarded write tool: power, mode and setpoints only, with confirm and read-back |

The three Python tools were used with a USB RS485 adapter to work out the protocol before the ESP32 arrived. They remain useful as a second opinion if the controller ever shows something odd.

## Hardware

- **Heat pump:** EvoHeat DHP-50R. Main board sticker `35005-310569`, `V2.7`; over Modbus it reports software code 569 and board version 2.7.
- **Controller:** Waveshare **ESP32-S3-RS485-CAN-U** (external antenna version, takes 12 V directly). ESP32-S3 with 16 MB flash.
- **For protocol work only:** a USB RS485 adapter (terminals marked `TXD+(A+)`, `TXD-(B-)`, `GND`).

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

The register map comes from the document "PC1002 with Centralized" (`302020_00000028 communication protocol.xls`). That document is not in this repository.

### Registers used

"Confirmed" means observed behaving as described on this unit. "From the map" means taken from the protocol document and not yet checked against the unit.

| Register | Meaning | Status |
|---|---|---|
| 1011 | Power (0 off, 1 on). Same as the panel's power button | Confirmed writable. When the panel changes power, this can take a minute or two to follow |
| 1012 | Mode (0 cooling, 1 heating, 2 auto) | Read confirmed. **Write never tested**, so the controller shows mode read-only |
| 1013 | Current setting temperature | Doesn't follow the panel on port 3. Not used |
| 1016 | Inlet water temperature | Confirmed on port 3 |
| 1135 / 1136 / 1137 | R01 cooling / R02 heating / R03 auto setpoint | 1136 write confirmed (setpoint test, panel followed) |
| 1140 to 1143 | Setpoint limits: cooling low/high, heating low/high | Used by `evoheat_write.py` |
| 1148 | H37 central control address | Read 0 on port 3 and 1 on the panel bus. Treated as unreliable |
| 2011 / 2012 | Status on/off / running mode | Lag behind the outputs. 2012 reads 0 in standby. Not used for "is it running" |
| 2019 | Outputs, bit flags: bit 0 compressor, bit 1 fan, bit 3 pump | Confirmed. Reacts at once, so it is the source of truth for running state |
| 2020 to 2023 | EEV output, compressor frequency, compressor current, IPM temperature | From the map. Not used. This unit has an on/off compressor (nothing on the inverter port) |
| 2034 | Switch inputs. **Bit 2 = water flow switch** | Confirmed 4 December 2026: bit clear with the pool pump running, set about 30 s after it stops. So flow = bit **not** set |
| 2045 to 2051 | T01 suction, T02 water in, T03 water out, T04 coil, T05 ambient, T06 exhaust, T07 compressor current | Confirmed (T01 to T06) |
| 2074 to 2077 | Fault flags: sensors, protection, driver board, antifreeze/fans | Read as 0 with no fault. Bit meanings not yet observed |
| 2083 / 2084 | Main board version / software code | Confirmed (27 = 2.7, 569) |

## The web page

Sections: **Control** (power switch; heating setpoint 15 to 38 °C in 0.5 steps), **Status** (plain-language state, compressor, fan, pump output, water flow, mode), **Temperatures** (water in, water out, the rise between them, ambient, suction, coil, exhaust), **Faults** (fault active, last fault with date and time, the four raw flag registers) and **Controller** (IP address, wifi signal, uptime, restart). The page also has a live debug log and a browser OTA upload, both behind the same login.

The State line is worked out in this order:

1. No reply from the heat pump
2. **On, no water flow**: switched on but the flow switch is open. This is the normal daily case when the pool pump timer stops: the unit raises E03 and restarts by itself when flow returns. It is checked before "Fault" so the daily pump-off doesn't read as a fault. Fault active and Last fault still record it.
3. Fault
4. Heating (compressor on)
5. Starting (fan on)
6. Pump running on
7. On, idle
8. Off

Trade-off: if an unrelated fault happens at the same moment as a loss of flow, State still says "On, no water flow". Check Fault active and the flag values if the heater doesn't restart once the pump comes back.

The controller only writes to the heat pump when you press something on the page. The 5-second poll is reads only. If an automation is added later, it should write only when a value needs to change, as the board saves settings to permanent memory.

## Set up and flash

These steps are for Windows with Python already installed. They were used for the install on 7 to 8 December 2026 with ESPHome 2026.11.2.

1. Install ESPHome:
   ```
   python -m pip install esphome
   python -m esphome version
   ```
   If `esphome` on its own isn't recognised, it isn't on your PATH; use `python -m esphome` everywhere.
2. Make a short folder with no spaces, for example `C:\esphome` (ESP32 builds on Windows can fail on long paths).
3. Copy `esphome/pool-heater.yaml` into it.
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

## Reading the numbers

- **Water temperature rise** is the quickest health check. EvoHeat's quick start guide gives a target of about 2 °C. On this unit it was 3.1 to 3.2 °C with the pool pump on low and 1.8 to 1.9 °C on high. A slow creep upward over weeks suggests a dirty filter or basket.
- **E03, no water flow** when the pool pump stops is normal per EvoHeat's manual; the unit restarts once flow returns.
- After a stoppage the unit won't restart for at least 3 minutes, and once at temperature it restarts when the pool falls more than 1 °C below the setpoint (EvoHeat manual).
- With the compressor stopped, suction, coil and exhaust drift toward the air temperature.

## TODO

- [ ] **MCP server.** Planned as a small Python server on the PC calling the web page's API, with four tools: get status, get faults, set power, set heating setpoint (15 to 38 °C enforced on the PC side too). Address, username and password to come from a local settings file. Open question from the chat: launched from the Claude desktop app on the PC, or elsewhere.
- [ ] **Fault bit names.** Capture the Faults section during a real fault (for example the daily pump-off E03) and map the bits in 2074 to 2077 to EvoHeat's fault code table.
- [ ] **Register 2034 bits 4 and 5** are set in every read. Meaning unconfirmed; ignored for now.
- [ ] **Mode control** is read-only. A mode write has never been tested, and cooling isn't used.
- [ ] **Stale comment in `pool-heater.yaml`:** the RS485 section still says GPIO21 (transmit enable) is unverified. The install on 8 December 2026 proved GPIO17, GPIO18 and GPIO21 are all correct. Left as is so the file matches what is running on the unit.
- [ ] **History** beyond the browser tab's graphs: a later nice-to-have.
- [ ] **Exhaust temperature cut-out** for this unit is unknown.

## Background

- The original wifi module (Aquatemp, HF-LPT230 based) died from weathering. Its FCC manual: <https://fccid.io/2ACSV-HF-LPT230/User-Manual/Users-Manual-3552381>
- Home Assistant community thread on Aqua Temp controllers: <https://community.home-assistant.io/t/implementation-of-aqua-temp-controller/230400>
- Another owner's write-up (heatpumps4pools) also used CN13 and noted that writing register 1013 didn't work for them, which matches what was seen here.
