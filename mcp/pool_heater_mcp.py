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
from dataclasses import dataclass
import json
import math
import os
import re
import socket
import sys
import threading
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
# Control readbacks come only from successful Modbus reads, with a boot id and
# sequence packaged atomically with the value. Writable entities are optimistic.
CONFIRM_S = 15.0
# The controller polls the heat pump every 5 s, so a readback record cannot
# change faster than that. Each check opens a fresh digest-authenticated
# connection to the ESP32, so checking more often only loads the controller.
READBACK_CHECK_S = 2.0
SNAPSHOT_S = 4.0          # how long to wait for the controller's state burst
READBACKS = {"Power readback": (0.0, 1.0), "Heating setpoint readback": (15.0, 38.0)}
_write_lock = threading.Lock()

# Entity names as they appear in esphome/pool-heater.yaml. Initial events name
# each entity; subsequent events can refer to the learned entity id alone.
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
    "Power readback": "text_sensor", "Heating setpoint readback": "text_sensor",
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
        self._entity_names: dict[str, str] = {}

    # ---- reads ----
    def snapshot(self, *, deadline: float | None = None) -> dict[str, dict[str, Any]]:
        """Collect initial states and live updates; deadline optionally bounds the whole call."""
        req = urllib.request.Request(self.base + "/events", headers={"Accept": "text/event-stream"})
        found: dict[str, dict[str, Any]] = {}
        connect_timeout = self.timeout
        if deadline is not None:
            connect_timeout = min(connect_timeout, deadline - time.monotonic())
            if connect_timeout <= 0:
                raise ToolError("Timed out waiting for controller readings.")
        try:
            resp = self.opener.open(req, timeout=connect_timeout)
        except urllib.error.HTTPError as e:
            raise ToolError(_http_error(e, "opening the event stream")) from None
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            raise ToolError(f"Cannot reach the controller at {self.base}: {e}") from None
        # Authentication/connection time does not consume the normal collection budget.
        read_deadline = time.monotonic() + SNAPSHOT_S
        if deadline is not None:
            read_deadline = min(read_deadline, deadline)
        with resp:
            event, data_lines = "", []
            pending = b""
            while not set(ENTITIES).issubset(found):
                remaining = read_deadline - time.monotonic()
                if remaining <= 0:
                    break
                if resp.fp is None:  # a finite/closed response may close its stream after the last chunk
                    break
                try:
                    # urllib exposes no public response timeout setter. Its HTTP/HTTPS
                    # response wraps a SocketIO here; keep each receive inside the budget.
                    resp.fp.raw._sock.settimeout(min(self.timeout, remaining))
                    chunk = resp.read1(4096)
                except (socket.timeout, TimeoutError):
                    break
                except OSError as e:
                    raise ToolError(f"Lost the controller event stream: {e}") from None
                if not chunk:
                    break
                pending += chunk
                if len(pending) > 65536:
                    raise ToolError("Controller sent an oversized event-stream line.")
                while b"\n" in pending:
                    raw, pending = pending.split(b"\n", 1)
                    line = raw.decode("utf-8", "replace").rstrip("\r")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip(" "))
                    elif not line:
                        if event == "state":
                            self._state_event("\n".join(data_lines), found)
                        event, data_lines = "", []
        if not found:
            raise ToolError("The controller sent no state values before the event stream ended or timed out.")
        return found

    def _state_event(self, payload: str, found: dict[str, dict[str, Any]]) -> None:
        try:
            d = json.loads(payload)
        except ValueError:
            return
        if not isinstance(d, dict):
            return
        ident = str(d.get("id", ""))
        domain = re.split(r"[-/]", ident, maxsplit=1)[0]
        name = d.get("name") or self._entity_names.get(ident)
        if not isinstance(name, str) or ENTITIES.get(name) != domain:
            return
        self._entity_names[ident] = name
        found[name] = {"domain": domain, "value": d.get("value"), "state": d.get("state")}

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
    return f if math.isfinite(f) else None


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


@dataclass(frozen=True)
class Readback:
    boot: str
    sequence: int
    value: float


def _readback(snap: dict, name: str) -> Readback:
    try:
        raw = json.loads(_text(snap, name) or "")
        boot, sequence, value = raw["boot"], raw["sequence"], raw["value"]
        low, high = READBACKS[name]
        if (not isinstance(boot, str) or not re.fullmatch(r"[0-9a-f]{16}", boot)
                or type(sequence) is not int or not 1 <= sequence <= 0xFFFFFFFF
                or isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value)):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise ToolError(
            f"No valid {name!r} from the controller. Install the matching firmware "
            "and wait for a successful heater poll before using write tools."
        ) from None
    # A well-formed record with a value this tool does not handle is the heat
    # pump's doing (for example a setpoint set from the panel outside 15-38 °C),
    # not a firmware mismatch, so say so.
    if not low <= value <= high or (name == "Power readback" and value not in (0, 1)):
        raise ToolError(
            f"The heat pump reports {value:g} for {name!r}, outside the range this tool "
            f"handles ({low:g} to {high:g}). Change it from the heat pump's panel."
        )
    return Readback(boot, sequence, float(value))


def _wait_readback(ctl: Controller, name: str, previous: Readback, deadline: float,
                   requested: float | None = None) -> tuple[Readback, dict]:
    while time.monotonic() < deadline:
        time.sleep(min(READBACK_CHECK_S, max(0.0, deadline - time.monotonic())))
        snap = ctl.snapshot(deadline=deadline)
        _require_link(snap, "waiting for a verified heater reading")
        current = _readback(snap, name)
        if current.boot != previous.boot:
            raise ToolError("The controller restarted during verification; read status and try again.")
        # Unsigned subtraction also permits sequence rollover, but rejects older events.
        advance = (current.sequence - previous.sequence) & 0xFFFFFFFF
        if 0 < advance < 0x80000000:
            if requested is None or abs(current.value - requested) < 0.01:
                return current, snap
    raise ToolError(f"Timed out waiting for a fresh matching {name!r} from the heater.")


def _write_control(name: str, requested: float, domain: str, entity: str,
                   action: str, **params: Any) -> dict[str, Any]:
    # Serialize control calls so one tool cannot supersede another while it verifies.
    with _write_lock:
        ctl = _controller()
        snap = ctl.snapshot()
        _require_link(snap, "changing the heater")
        previous = _readback(snap, name)
        before, snap = _wait_readback(ctl, name, previous, time.monotonic() + CONFIRM_S)
        result = {
            "before": before.value, "after": before.value,
            "confirmed": True, "write_sent": False, "heat_pump_link": True,
            "state": _text(snap, "State"),
        }
        if abs(before.value - requested) < 0.01:
            return result
        result.update(after=None, confirmed=False, write_sent=True)
        # A transport error can occur after the POST reached the ESP32. Never retry it.
        try:
            ctl.post(domain, entity, action, **params)
            deadline = time.monotonic() + CONFIRM_S
            snap = ctl.snapshot(deadline=deadline)
            _require_link(snap, "confirming the change")
            barrier = _readback(snap, name)
            if barrier.boot != before.boot:
                raise ToolError("The controller restarted after the command.")
            # Capture the sequence AFTER the POST, then require a later successful
            # read. A read between the preflight snapshot and POST cannot confirm it.
            after, snap = _wait_readback(ctl, name, barrier, deadline, requested)
            result.update(after=after.value, confirmed=True, heat_pump_link=True,
                          state=_text(snap, "State"))
        except ToolError as e:
            result.update(reason=f"Change unconfirmed; command was not retried. {e}",
                          heat_pump_link=_flag(snap, "Heat pump link"),
                          state=_text(snap, "State"))
        return result


@_tool(annotations={"readOnlyHint": False, "idempotentHint": True})
def set_power(on: bool) -> dict[str, Any]:
    """Set heater power. Requires a fresh successful register read before acting.
    Skips an already-satisfied request. Confirms only from a fresh matching read
    after the command, never from the optimistic switch. Requires matching firmware.
    Switching on still needs water flow and the heat pump's normal restart delay."""
    result = _write_control("Power readback", float(on), "switch", "Power",
                            "turn_on" if on else "turn_off")
    result["requested"] = "on" if on else "off"
    for key in ("before", "after"):
        value = result[key]
        result[key] = None if value is None else "on" if value == 1 else "off"
    return result


@_tool(annotations={"readOnlyHint": False, "idempotentHint": True})
def set_heating_setpoint(celsius: float) -> dict[str, Any]:
    """Set 15–38 °C in 0.5 °C steps. Requires fresh heater readbacks and matching
    firmware. Skips unchanged settings to avoid unnecessary permanent-memory writes.
    A sent command is never retried; confirmed needs a new matching register read."""
    try:
        value = float(celsius)
    except (TypeError, ValueError):
        raise ToolError("celsius must be a number") from None
    if not (SETPOINT_MIN <= value <= SETPOINT_MAX):
        raise ToolError(f"Setpoint must be between {SETPOINT_MIN:.1f} and {SETPOINT_MAX:.1f} °C.")
    if abs(value * 2 - round(value * 2)) > 1e-6:
        raise ToolError("Setpoint must be a multiple of 0.5 °C (for example 30.0 or 30.5).")
    value = round(value * 2) / 2
    result = _write_control("Heating setpoint readback", value, "number",
                            "Heating setpoint", "set", value=f"{value:.1f}")
    result["requested_c"] = value
    result["before_c"] = result.pop("before")
    result["after_c"] = result.pop("after")
    return result


if __name__ == "__main__":
    if "--check" in sys.argv:            # python pool_heater_mcp.py --check : print status and exit
        print(json.dumps(get_status(), indent=2))
        sys.exit(0)
    mcp.run()

