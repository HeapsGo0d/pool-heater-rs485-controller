"""Regression tests; no heater, credentials or network connection is needed.

Run: python -m unittest discover -s tests -v
Requires the MCP SDK from mcp/requirements.txt.
"""
import importlib.util
import json
import math
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("heater_server", ROOT / "mcp" / "pool_heater_mcp.py")
heater = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = heater
spec.loader.exec_module(heater)
BOOT = "0123456789abcdef"


def entity(value):
    state = "ON" if value is True else "OFF" if value is False else str(value)
    return {"value": value, "state": state}


def record(value, sequence=1, boot=BOOT):
    return entity(json.dumps({"boot": boot, "sequence": sequence, "value": value}))


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Device:
    """Separates the optimistic page state from successful register readbacks."""
    def __init__(self, power=False, setpoint=30.0):
        self.actual_power, self.actual_setpoint = power, setpoint
        self.display_power, self.display_setpoint = power, setpoint
        self.sequence = 0
        self.boot = BOOT
        self.link = True
        self.posts = []
        self.apply_write = True
        self.read_after_write = True
        self.read_before_write = True
        self.reboot_after_write = False
        self.lose_link_after_write = False
        self.old_firmware = False
        self.fail_post = False
        self.last_power, self.last_setpoint = int(power), setpoint
        self.snapshots_after_write = 0

    def snapshot(self, **kwargs):
        if self.posts:
            self.snapshots_after_write += 1
        if (self.read_after_write if self.posts else self.read_before_write):
            self.sequence += 1
            self.last_power, self.last_setpoint = int(self.actual_power), self.actual_setpoint
        snap = {
            "Heat pump link": entity(self.link),
            "Power": entity(self.display_power),
            "Heating setpoint": entity(self.display_setpoint),
            "State": entity("On, idle" if self.display_power else "Off"),
            "Power readback": record(self.last_power, max(1, self.sequence), self.boot),
            "Heating setpoint readback": record(self.last_setpoint, max(1, self.sequence), self.boot),
        }
        if self.old_firmware:
            snap.pop("Power readback")
            snap.pop("Heating setpoint readback")
        return snap

    def post(self, domain, name, action, **params):
        self.posts.append((domain, name, action, params))
        if self.fail_post:
            raise heater.ToolError("Connection lost after POST")
        if name == "Power":
            self.display_power = action == "turn_on"
            if self.apply_write:
                self.actual_power = self.display_power
        else:
            self.display_setpoint = float(params["value"])
            if self.apply_write:
                self.actual_setpoint = self.display_setpoint
        if self.reboot_after_write:
            self.boot = "fedcba9876543210"
            self.sequence = 0
        if self.lose_link_after_write:
            self.link = False


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.device = Device()
        self.patches = [
            patch.object(heater.time, "monotonic", self.clock.monotonic),
            patch.object(heater.time, "sleep", self.clock.sleep),
            patch.object(heater, "CONFIRM_S", 2.0),
            patch.object(heater, "_ctl", self.device),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_valid_changes_confirm_from_readbacks(self):
        self.assertTrue(heater.set_power(True)["confirmed"])
        result = heater.set_heating_setpoint(31.5)
        self.assertTrue(result["confirmed"])
        self.assertTrue(result["write_sent"])
        self.assertEqual(result["after_c"], 31.5)
        self.assertEqual(len(self.device.posts), 2)

    def test_unchanged_requests_send_nothing(self):
        power = heater.set_power(False)
        heat = heater.set_heating_setpoint(30.0)
        self.assertTrue(power["confirmed"] and heat["confirmed"])
        self.assertFalse(power["write_sent"] or heat["write_sent"])
        self.assertEqual(self.device.posts, [])

    def test_optimistic_value_does_not_skip_needed_write(self):
        self.device.display_power = True  # stale optimistic state, heater is still off
        result = heater.set_power(True)
        self.assertTrue(result["write_sent"])
        self.assertEqual(result["before"], "off")

    def test_no_fresh_preflight_means_no_write(self):
        self.device.read_before_write = False
        with self.assertRaises(heater.ToolError):
            heater.set_power(True)
        self.assertEqual(self.device.posts, [])

    def test_both_tools_refuse_cached_optimistic_confirmation(self):
        for action in (lambda: heater.set_power(True), lambda: heater.set_heating_setpoint(31)):
            with self.subTest(action=action):
                self.device.posts.clear()
                self.device.apply_write = False
                self.device.read_after_write = False
                result = action()
                self.assertFalse(result["confirmed"])
                self.assertIsNone(result.get("after", result.get("after_c")))
                self.assertEqual(len(self.device.posts), 1)

    def test_fresh_but_wrong_value_is_not_confirmed(self):
        self.device.apply_write = False
        result = heater.set_heating_setpoint(31)
        self.assertFalse(result["confirmed"])
        self.assertEqual(len(self.device.posts), 1)

    def test_read_seen_immediately_after_post_is_only_a_barrier(self):
        original = self.device.snapshot
        def snapshot(**kwargs):
            if self.device.posts and self.device.snapshots_after_write >= 1:
                self.device.read_after_write = False
            return original(**kwargs)
        self.device.snapshot = snapshot
        result = heater.set_power(True)
        self.assertFalse(result["confirmed"])
        self.assertEqual(len(self.device.posts), 1)

    def test_controller_reboot_leaves_command_unconfirmed(self):
        self.device.reboot_after_write = True
        result = heater.set_power(True)
        self.assertFalse(result["confirmed"])
        self.assertIn("restarted", result["reason"])

    def test_link_loss_after_post_is_unconfirmed(self):
        self.device.lose_link_after_write = True
        result = heater.set_power(True)
        self.assertFalse(result["confirmed"])
        self.assertFalse(result["heat_pump_link"])

    def test_uncertain_http_delivery_is_never_retried(self):
        self.device.fail_post = True
        result = heater.set_power(True)
        self.assertFalse(result["confirmed"])
        self.assertEqual(len(self.device.posts), 1)

    def test_old_firmware_refuses_writes(self):
        self.device.old_firmware = True
        with self.assertRaisesRegex(heater.ToolError, "matching firmware"):
            heater.set_power(True)
        self.assertEqual(self.device.posts, [])

    def test_offline_and_invalid_setpoints_never_post(self):
        self.device.link = False
        with self.assertRaises(heater.ToolError):
            heater.set_power(True)
        for value in [14.5, 38.5, 30.25, math.nan, math.inf, -math.inf]:
            with self.subTest(value=value), self.assertRaises(heater.ToolError):
                heater.set_heating_setpoint(value)
        self.assertEqual(self.device.posts, [])

    def test_invalid_readback_records_are_rejected(self):
        for value in [None, "bad JSON", '{"boot":1}', json.dumps({"boot": BOOT, "sequence": True, "value": 1}),
                      json.dumps({"boot": BOOT, "sequence": 2, "value": 0.5})]:
            with self.subTest(value=value), self.assertRaises(heater.ToolError):
                heater._readback({"Power readback": entity(value)}, "Power readback")

    def test_out_of_range_record_names_the_heat_pump_not_the_firmware(self):
        snap = {"Heating setpoint readback": record(40.0)}
        with self.assertRaises(heater.ToolError) as ctx:
            heater._readback(snap, "Heating setpoint readback")
        self.assertIn("outside the range", str(ctx.exception))
        self.assertNotIn("firmware", str(ctx.exception))

    def test_status_maps_invalid_temperatures_to_null(self):
        status = heater._status({"Water in": entity(math.nan), "Water out": entity(math.inf)})
        self.assertIsNone(status["temperatures_c"]["water_in"])
        self.assertIsNone(status["temperatures_c"]["water_out"])


def event(ident, value, name=None):
    data = {"id": ident, "value": value, "state": "ON" if value is True else "OFF" if value is False else str(value)}
    if name:
        data["name"] = name
    return ("event: state\ndata: " + json.dumps(data) + "\n\n").encode()


class Response:
    def __init__(self, chunks, clock, delay=0.0):
        self.chunks = iter(chunks)
        self.clock, self.delay = clock, delay
        self.timeouts = []
        self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=self))
        self.closed = False

    def settimeout(self, value):
        self.timeouts.append(value)

    def read1(self, count):
        if self.delay > self.timeouts[-1]:
            self.clock.sleep(self.timeouts[-1])
            raise socket.timeout()
        self.clock.sleep(self.delay)
        return next(self.chunks, b"")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.controller = heater.Controller(
            {"host": "unused.invalid", "username": "unused", "password": "unused", "timeout_s": 5})
        p = patch.object(heater.time, "monotonic", self.clock.monotonic)
        p.start()
        self.addCleanup(p.stop)

    def open_response(self, chunks, delay=0, connect_delay=0):
        response = Response(chunks, self.clock, delay)
        def open_(*args, **kwargs):
            self.clock.sleep(connect_delay)
            return response
        self.controller.opener = SimpleNamespace(open=open_)
        return response

    def test_live_id_only_updates_replace_initial_values(self):
        self.open_response([
            event("binary_sensor/Heat pump link", True, "Heat pump link"),
            event("switch/Power", False, "Power"),
            event("binary_sensor/Heat pump link", False),
            event("switch/Power", True),
        ])
        snap = self.controller.snapshot()
        self.assertFalse(heater._flag(snap, "Heat pump link"))
        self.assertTrue(heater._flag(snap, "Power"))

    def test_id_mapping_survives_reconnections_and_legacy_ids(self):
        self.open_response([event("switch-power", False, "Power")])
        self.controller.snapshot()
        self.open_response([event("switch-power", True)])
        self.assertTrue(heater._flag(self.controller.snapshot(), "Power"))

    def test_fragmented_utf8_events_and_comments(self):
        data = b": ping\n\n" + event("text_sensor/State", "Température", "State")
        self.open_response([data[i:i+1] for i in range(len(data))])
        self.assertEqual(heater._text(self.controller.snapshot(), "State"), "Température")

    def test_slow_successful_connection_gets_full_read_budget(self):
        response = self.open_response([event("switch/Power", True, "Power")], connect_delay=4.1)
        self.assertTrue(heater._flag(self.controller.snapshot(), "Power"))
        self.assertEqual(response.timeouts[0], 4.0)

    def test_silent_read_is_bounded_by_remaining_budget(self):
        response = self.open_response([b""], delay=100)
        with self.assertRaises(heater.ToolError):
            self.controller.snapshot()
        self.assertEqual(self.clock.now, 4.0)
        self.assertTrue(response.closed)

    def test_trickled_incomplete_line_cannot_extend_deadline(self):
        response = self.open_response([b"d"] * 100, delay=1)
        with self.assertRaises(heater.ToolError):
            self.controller.snapshot()
        self.assertEqual(self.clock.now, 4.0)
        self.assertEqual(response.timeouts, [4.0, 3.0, 2.0, 1.0])

    def test_outer_verification_deadline_bounds_connection_and_collection(self):
        response = self.open_response([b""], delay=100, connect_delay=1)
        with self.assertRaises(heater.ToolError):
            self.controller.snapshot(deadline=2.0)
        self.assertEqual(self.clock.now, 2.0)
        self.assertEqual(response.timeouts, [1.0])


if __name__ == "__main__":
    unittest.main()
