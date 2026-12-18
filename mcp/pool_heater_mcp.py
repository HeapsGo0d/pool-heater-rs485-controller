#!/usr/bin/env python3
"""
pool_heater_mcp.py - MCP server for the pool heater controller.

Talks to the ESPHome web page on the controller (digest login) and offers
four tools: get_status, get_faults, set_power, set_heating_setpoint.

Settings come from  settings.json  beside this file (or the file named by the
POOL_HEATER_SETTINGS environment variable):

    {"host": "pool-heater.local", "username": "...", "password": "..."}

Requires:  python -m pip install mcp

Run from the Claude desktop app (claude_desktop_config.json), or by hand to
check it starts:  python pool_heater_mcp.py
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:                                   # mcp 2.x
    from mcp.server import MCPServer as _Server
except ImportError:                    # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
try:
    from mcp.types import ToolAnnotations
except ImportError:                    # very old SDK: no annotations
    ToolAnnotations = None
# A ToolError's message reaches the model; any other exception is reported
# only as "error executing tool".
try:
    from mcp.server.mcpserver.exceptions import ToolError   # mcp 2.x
except ImportError:
    try:
        from mcp.server.fastmcp.exceptions import ToolError  # mcp 1.x
    except ImportError:
        class ToolError(Exception):
            pass

SETPOINT_MIN, SETPOINT_MAX, SETPOINT_STEP = 15.0, 38.0, 0.5
# ESPHome's modbus switch and number publish the requested value as soon as the
# write is queued, before the heat pump has answered. The controller polls the
# heat pump every 5 s, so a read-back is only meaningful after the next poll.
POLL_S = 5.0
SETTLE_S = POLL_S + 2.0   # how long to wait before reading a write back
SNAPSHOT_S = 4.0          # how long to wait for the controller's state burst

# Entity names as they appear in esphome/pool-heater.yaml. The web page's
# event stream labels every value with its name, so the names are the key.
ENTITIES = {
    "State": "text_sensor", "Heat pump link": "binary_sensor", "Power": "switch",
    "Mode": "text_sensor", "Heating setpoint": "number",
    "Compressor": "binary_sensor", "Fan": "binary_sensor", "Pump output": "binary_sensor",
    "Water flow": "binary_sensor", "Defrosting": "binary_sensor",
    "Water in": "sensor", "Water out": "sensor", "Water temperature rise": "sensor",
    "Ambient": "sensor", "Suction temperature": "sensor", "Coil temperature": "sensor",
    "Exhaust temperature": "sensor", "Exhaust target (E07)": "sensor", "Restart band (R04)": "sensor",
    "Compressor run time today": "sensor", "Compressor starts today": "sensor",
    "Fault active": "binary_sensor", "Active faults": "text_sensor", "Last fault": "text_sensor",
    "Fault flags 2074 (sensors)": "sensor", "Fault flags 2075 (protection)": "sensor",
    "Fault flags 2076 (driver board)": "sensor", "Fault flags 2077 (antifreeze, fans)": "sensor",
    "Recent events": "text_sensor",
    "IP address": "text_sensor", "Wifi signal": "sensor", "Uptime": "sensor",
    "Reset reason": "text_sensor", "Memory free": "sensor", "Since last reply": "sensor",
}

# --------------------------------------------------------------------------
# Settings and HTTP


def _load_settings() -> dict[str, Any]:
    path = Path(os.environ.get("POOL_HEATER_SETTINGS") or Path(__file__).with_name("settings.json"))
    if not path.exists():
        raise ToolError(
            f"Settings file not found: {path}. Copy settings.json.example to settings.json and fill it in."
        )
    with open(path, encoding="utf-8") as f:
        s = json.load(f)
    for key in ("host", "username", "password"):
        if not s.get(key):
            raise ToolError(f"'{key}' is missing from {path}")
    s.setdefault("timeout_s", 5)
    return s


class Controller:
    """The controller's web page: one event-stream snapshot for reads, POSTs for writes."""

    def __init__(self, settings: dict[str, Any]):
        host = settings["host"]
        self.base = host if "://" in host else f"http://{host}"
        self.base = self.base.rstrip("/")
        self.timeout = float(settings["timeout_s"])
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, self.base, settings["username"], settings["password"])
        self.opener = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(mgr))

    # ---- reads ----
    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Return {name: {"domain", "value", "state"}} for every entity the page sends.

        The page's /events stream begins with the current state of every entity,
        so one short connection gives the whole picture in one request.
        """
        req = urllib.request.Request(self.base + "/events", headers={"Accept": "text/event-stream"})
        wanted = set(ENTITIES)
        found: dict[str, dict[str, Any]] = {}
        deadline = time.monotonic() + SNAPSHOT_S
        try:
            resp = self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            raise ToolError(_http_error(e, "opening the event stream")) from None
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            raise ToolError(f"Cannot reach the controller at {self.base}: {e}") from None
        with resp:
            event = ""
            while time.monotonic() < deadline and not wanted.issubset(found):
                try:
                    raw = resp.readline()
                except (socket.timeout, TimeoutError):
                    break
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:") and event == "state":
                    try:
                        d = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    name = d.get("name")
                    if not name:
                        continue
                    domain = re.split(r"[-/]", str(d.get("id", "")), maxsplit=1)[0]
                    found[name] = {"domain": domain, "value": d.get("value"), "state": d.get("state")}
                elif line == "":
                    event = ""
        if not found:
            raise ToolError("The controller answered but sent no values. Is the web page's login right?")
        return found

    # ---- writes ----
    def post(self, domain: str, name: str, action: str, **params: Any) -> None:
        """POST an action. Tries the two URL forms ESPHome has used for entity ids."""
        object_id = re.sub(r"[^a-zA-Z0-9_-]", "_", name.replace(" ", "_").lower())
        query = ("?" + urllib.parse.urlencode(params)) if params else ""
        last: Exception | None = None
        for ident in (object_id, urllib.parse.quote(name, safe="")):
            url = f"{self.base}/{domain}/{ident}/{action}{query}"
            req = urllib.request.Request(url, data=b"", method="POST")
            try:
                with self.opener.open(req, timeout=self.timeout):
                    return
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 404:
                    continue
                raise ToolError(_http_error(e, f"sending {action} to {name}")) from None
            except (urllib.error.URLError, socket.timeout, OSError) as e:
                raise ToolError(f"Cannot reach the controller at {self.base}: {e}") from None
        raise ToolError(f"The controller does not know an entity called '{name}' ({last}).")


def _http_error(e: urllib.error.HTTPError, doing: str) -> str:
    if e.code == 401:
        return f"The controller refused the login while {doing}. Check username and password in settings.json."
    return f"HTTP {e.code} while {doing}."


# --------------------------------------------------------------------------
# Shaping values


def _num(snap: dict, name: str) -> float | None:
    v = snap.get(name, {}).get("value")
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f          # NaN -> None


def _flag(snap: dict, name: str) -> bool | None:
    e = snap.get(name)
    if e is None:
        return None
    v = e.get("value")
    if isinstance(v, bool):
        return v
    s = str(e.get("state", "")).upper()
    return True if s == "ON" else False if s == "OFF" else None


def _text(snap: dict, name: str) -> str | None:
    e = snap.get(name)
    if e is None:
        return None
    v = e.get("value")
    return str(v) if v is not None else (str(e["state"]) if e.get("state") is not None else None)


def _now() -> str:
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _status(snap: dict) -> dict[str, Any]:
    power = _flag(snap, "Power")
    return {
        "read_at": _now(),
        "state": _text(snap, "State"),
        "heat_pump_link": _flag(snap, "Heat pump link"),
        "power": None if power is None else ("on" if power else "off"),
        "mode": _text(snap, "Mode"),
        "heating_setpoint_c": _num(snap, "Heating setpoint"),
        "compressor": _flag(snap, "Compressor"),
        "fan": _flag(snap, "Fan"),
        "pump_output": _flag(snap, "Pump output"),
        "water_flow": _flag(snap, "Water flow"),
        "defrosting": _flag(snap, "Defrosting"),
        "fault_active": _flag(snap, "Fault active"),
        "temperatures_c": {
            "water_in": _num(snap, "Water in"),
            "water_out": _num(snap, "Water out"),
            "rise": _num(snap, "Water temperature rise"),
            "ambient": _num(snap, "Ambient"),
            "suction": _num(snap, "Suction temperature"),
            "coil": _num(snap, "Coil temperature"),
            "exhaust": _num(snap, "Exhaust temperature"),
            "exhaust_target_e07": _num(snap, "Exhaust target (E07)"),
        },
        "restart_band_c": _num(snap, "Restart band (R04)"),
        "today": {
            "compressor_run_hours": _num(snap, "Compressor run time today"),
            "compressor_starts": _num(snap, "Compressor starts today"),
        },
        "controller": {
            "ip_address": _text(snap, "IP address"),
            "wifi_signal_dbm": _num(snap, "Wifi signal"),
            "uptime_s": _num(snap, "Uptime"),
            "since_last_reply_s": _num(snap, "Since last reply"),
            "reset_reason": _text(snap, "Reset reason"),
            "memory_free_bytes": _num(snap, "Memory free"),
        },
    }


def _require_link(snap: dict, doing: str) -> None:
    if _flag(snap, "Heat pump link") is not True:
        raise ToolError(
            f"Not {doing}: the controller is reachable but the heat pump is not answering it "
            f"(Heat pump link is off, state: {_text(snap, 'State')}). Check the RS485 wiring and power."
        )


def _events(snap: dict) -> list[str]:
    text = _text(snap, "Recent events") or ""
    return [p.strip() for p in text.split(" | ") if p.strip()]


# --------------------------------------------------------------------------
# MCP tools

mcp = _Server("pool-heater")
_ctl: Controller | None = None


def _controller() -> Controller:
    global _ctl
    if _ctl is None:
        _ctl = Controller(_load_settings())
    return _ctl


def _tool(**kw):
    """@mcp.tool() with annotations when the SDK supports them."""
    if ToolAnnotations is not None and "annotations" in kw:
        kw["annotations"] = ToolAnnotations(**kw["annotations"])
    else:
        kw.pop("annotations", None)
    return mcp.tool(**kw)


@_tool(annotations={"readOnlyHint": True, "idempotentHint": True})
def get_status() -> dict[str, Any]:
    """Current state of the pool heat pump: state line, power, mode, heating
    setpoint, compressor/fan/pump outputs, water flow, defrosting, temperatures
    (water in/out, rise, ambient, suction, coil, exhaust, and the expansion
    valve's exhaust target E07), the restart band R04, today's compressor
    run hours and starts, and controller details. Temperatures are degrees
    Celsius. If heat_pump_link is false the heat pump is not answering and the
    other values are the last ones seen."""
    return _status(_controller().snapshot())


@_tool(annotations={"readOnlyHint": True, "idempotentHint": True})
def get_faults() -> dict[str, Any]:
    """Fault information: whether a fault is active, the set fault bits by name,
    the last fault recorded (with date and time), the four raw fault flag
    registers, and the controller's recent events (newest first). Fault names
    come from the manufacturer's register map and have not been confirmed on
    this unit. "No water flow" while on is normal when the pool pump is off;
    the heat pump restarts by itself when flow returns."""
    snap = _controller().snapshot()
    return {
        "read_at": _now(),
        "fault_active": _flag(snap, "Fault active"),
        "active_faults": _text(snap, "Active faults"),
        "last_fault": _text(snap, "Last fault") or None,
        "defrosting": _flag(snap, "Defrosting"),
        "state": _text(snap, "State"),
        "flags": {
            "2074_sensors": _num(snap, "Fault flags 2074 (sensors)"),
            "2075_protection": _num(snap, "Fault flags 2075 (protection)"),
            "2076_driver_board": _num(snap, "Fault flags 2076 (driver board)"),
            "2077_antifreeze_fans": _num(snap, "Fault flags 2077 (antifreeze, fans)"),
        },
        "recent_events": _events(snap),
    }


@_tool(annotations={"readOnlyHint": False, "idempotentHint": True})
def set_power(on: bool) -> dict[str, Any]:
    """Switch the heat pump on or off (the same as the power button on its
    panel). Refused if the heat pump is not answering the controller. Reads
    the switch back after the controller's next poll (about seven seconds) and
    reports before and after; "confirmed" is true only if the heat pump then
    reported the requested state. Switching on does not start heating until
    the pool pump is running; the unit also waits at least three minutes
    after any stop."""
    ctl = _controller()
    snap = ctl.snapshot()
    _require_link(snap, "switching power")
    before = _flag(snap, "Power")
    ctl.post("switch", "Power", "turn_on" if on else "turn_off")
    time.sleep(SETTLE_S)
    snap = ctl.snapshot()
    after = _flag(snap, "Power")
    link = _flag(snap, "Heat pump link") is True
    return {
        "requested": "on" if on else "off",
        "before": None if before is None else ("on" if before else "off"),
        "after": None if after is None else ("on" if after else "off"),
        "confirmed": link and after is on,
        "heat_pump_link": link,
        "state": _text(snap, "State"),
    }


@_tool(annotations={"readOnlyHint": False, "idempotentHint": True})
def set_heating_setpoint(celsius: float) -> dict[str, Any]:
    """Set the heating setpoint in degrees Celsius: 15.0 to 38.0 in steps of
    0.5. Refused if the heat pump is not answering the controller. Reads the
    value back after the controller's next poll (about seven seconds) and
    reports before and after; "confirmed" is true only if the heat pump then
    reported the requested value. The heat pump keeps the setting in permanent
    memory, so only change it when it needs to change."""
    try:
        value = float(celsius)
    except (TypeError, ValueError):
        raise ToolError("celsius must be a number") from None
    if not (SETPOINT_MIN <= value <= SETPOINT_MAX):
        raise ToolError(f"Setpoint must be between {SETPOINT_MIN:.1f} and {SETPOINT_MAX:.1f} °C.")
    if abs(value * 2 - round(value * 2)) > 1e-6:
        raise ToolError("Setpoint must be a multiple of 0.5 °C (for example 30.0 or 30.5).")
    value = round(value * 2) / 2
    ctl = _controller()
    snap = ctl.snapshot()
    _require_link(snap, "changing the setpoint")
    before = _num(snap, "Heating setpoint")
    ctl.post("number", "Heating setpoint", "set", value=f"{value:.1f}")
    time.sleep(SETTLE_S)
    snap = ctl.snapshot()
    after = _num(snap, "Heating setpoint")
    link = _flag(snap, "Heat pump link") is True
    return {
        "requested_c": value,
        "before_c": before,
        "after_c": after,
        "confirmed": link and after is not None and abs(after - value) < 0.01,
        "heat_pump_link": link,
    }


if __name__ == "__main__":
    if "--check" in sys.argv:            # python pool_heater_mcp.py --check : print status and exit
        print(json.dumps(get_status(), indent=2))
        sys.exit(0)
    mcp.run()
