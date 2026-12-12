#!/usr/bin/env python3
"""
evoheat_scan.py - READ-ONLY Modbus RTU probe for an EvoHeat DHP-R pool heat pump.

What it does, in order:
  1. Listens passively on the RS485 bus and logs anything it hears.
  2. Scans Modbus slave addresses 1-247 with a harmless read request.
  3. If a device answers, reads the documented PC1002 registers and decodes them.

It never writes to the heat pump. The only Modbus function it sends is
0x03 (read holding registers).

Requires:  pip install pyserial
Usage:     python evoheat_scan.py                 (auto-picks the port if only one)
           python evoheat_scan.py --port COM5
           python evoheat_scan.py --port COM5 --addr 50     (skip the scan)
           python evoheat_scan.py --port COM5 --listen 120  (longer passive listen)

Everything shown on screen is also written to a log file next to this script.
"""

import argparse
import datetime as dt
import sys
import time

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    sys.exit("pyserial is not installed. Run:  pip install pyserial")

# ---------------------------------------------------------------------------
# Register map, from "PC1002 with Centralized" (302020_00000028 communication
# protocol.xls). Each block is contiguous in that document, so one read each.
# kind: "raw" = plain number, "temp" = signed, divide by 10, "d5" = divide by 10
# ---------------------------------------------------------------------------
BLOCKS = [
    (1011, [("Power (0 off, 1 on)", "raw"),
            ("Mode (0 cooling, 1 heating, 2 auto)", "raw"),
            ("Current setting temperature", "temp")]),
    (1016, [("Inlet water temperature", "temp")]),
    (1135, [("R01 cooling setpoint", "temp"),
            ("R02 heating setpoint", "temp"),
            ("R03 auto setpoint", "temp")]),
    (1148, [("H37 central control address", "raw")]),
    (2011, [("Status on/off", "raw"),
            ("Status running mode", "raw")]),
    (2019, [("Outputs O01-O05 (bit flags)", "bits"),
            ("O06 EEV output", "raw"),
            ("O07 compressor frequency Hz", "raw"),
            ("O08 compressor current A", "d5"),
            ("O09 IPM temperature", "raw")]),
    (2045, [("T01 suction temperature", "temp"),
            ("T02 inlet water temperature", "temp"),
            ("T03 outlet water temperature", "temp"),
            ("T04 coil temperature", "temp"),
            ("T05 ambient temperature", "temp"),
            ("T06 exhaust temperature", "temp"),
            ("T07 compressor current A", "d5")]),
    (2074, [("Fault flags 2074 (sensors)", "bits"),
            ("Fault flags 2075 (protection)", "bits"),
            ("Fault flags 2076 (inverter)", "bits"),
            ("Fault flags 2077 (antifreeze/fans)", "bits")]),
    (2083, [("Main board version", "d5"),
            ("Software code", "raw")]),
]

PROBE_REGISTER = 1011      # first register in the map
PRIORITY_ADDRESSES = [1, 50, 99, 2, 55, 11, 247]   # tried first, then the rest


class Log:
    def __init__(self, path):
        self.f = open(path, "w", encoding="utf-8")
        self.path = path

    def __call__(self, msg=""):
        stamp = dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f"{stamp}  {msg}"
        print(line)
        self.f.write(line + "\n")
        self.f.flush()


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def hexs(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def build_read(addr: int, register: int, count: int) -> bytes:
    body = bytes([addr, 0x03, register >> 8, register & 0xFF, count >> 8, count & 0xFF])
    c = crc16(body)
    return body + bytes([c & 0xFF, c >> 8])


def read_frame(ser, first_timeout: float, gap: float = 0.05) -> bytes:
    """Wait up to first_timeout for a first byte, then read until the line is quiet."""
    ser.timeout = first_timeout
    buf = ser.read(1)
    if not buf:
        return b""
    ser.timeout = gap
    while True:
        chunk = ser.read(256)
        if not chunk:
            return buf
        buf += chunk


def transact(ser, addr, register, count, timeout):
    """Send one read request. Returns (status, payload, raw_bytes).
    status: 'ok' | 'exception' | 'silent' | 'garbage'"""
    req = build_read(addr, register, count)
    ser.reset_input_buffer()
    ser.write(req)
    ser.flush()
    raw = read_frame(ser, timeout)
    resp = raw
    # Some RS485 adapters echo what we transmit. Strip it if present.
    if resp.startswith(req):
        resp = resp[len(req):]
    if not resp:
        return "silent", None, raw
    # Look for a valid frame from this address anywhere in what came back.
    for i in range(len(resp)):
        if resp[i] != addr or i + 5 > len(resp):
            continue
        fn = resp[i + 1]
        if fn == 0x83:
            frame = resp[i:i + 5]
            if len(frame) == 5 and crc16(frame[:3]) == frame[3] | frame[4] << 8:
                return "exception", frame[2], raw
        if fn == 0x03:
            n = resp[i + 2]
            frame = resp[i:i + 5 + n]
            if len(frame) == 5 + n and n == count * 2 and \
                    crc16(frame[:-2]) == frame[-2] | frame[-1] << 8:
                vals = [frame[3 + 2 * k] << 8 | frame[4 + 2 * k] for k in range(count)]
                return "ok", vals, raw
    return "garbage", None, raw


def decode(value: int, kind: str) -> str:
    if kind == "temp":
        if value == 0xFFFF:
            return "sensor failure (65535)"
        signed = value - 0x10000 if value & 0x8000 else value
        return f"{signed / 10:.1f} C"
    if kind == "d5":
        return f"{value / 10:.1f}"
    if kind == "bits":
        on = [str(b) for b in range(16) if value >> b & 1]
        return f"0b{value:016b}  bits set: {', '.join(on) if on else 'none'}"
    return str(value)


def pick_port(requested, log):
    ports = list(list_ports.comports())
    log("Serial ports found:")
    for p in ports:
        log(f"   {p.device}  -  {p.description}")
    if not ports:
        log("   (none)")
    if requested:
        return requested
    if len(ports) == 1:
        log(f"Only one port, using {ports[0].device}")
        return ports[0].device
    sys.exit("\nMore than one port (or none). Re-run with  --port COMx")


def phase_listen(ser, seconds, log):
    log("")
    log(f"=== PHASE 1: passive listen for {seconds} s (sending nothing) ===")
    end = time.time() + seconds
    total = 0
    while time.time() < end:
        frame = read_frame(ser, first_timeout=0.5)
        if frame:
            total += len(frame)
            log(f"RX {len(frame):3d} bytes: {hexs(frame)}")
    if total:
        log(f"Heard {total} bytes. Something else is talking on this bus.")
    else:
        log("Heard nothing. The bus is idle, so the heat pump is waiting to be polled.")
    return total


def phase_scan(ser, log, timeout):
    log("")
    log("=== PHASE 2: address scan (read-only, register 1011) ===")
    order = PRIORITY_ADDRESSES + [a for a in range(1, 248) if a not in PRIORITY_ADDRESSES]
    found = []
    garbage = 0
    for n, addr in enumerate(order, 1):
        status, payload, raw = transact(ser, addr, PROBE_REGISTER, 3, timeout)
        if status == "ok":
            log(f"Address {addr:3d}: ANSWERED  values={payload}  raw={hexs(raw)}")
            found.append(addr)
        elif status == "exception":
            log(f"Address {addr:3d}: device present, refused register "
                f"(exception code {payload})  raw={hexs(raw)}")
            found.append(addr)
        elif status == "garbage":
            garbage += 1
            log(f"Address {addr:3d}: unreadable reply  raw={hexs(raw)}")
        if n % 50 == 0:
            log(f"   ... {n} of {len(order)} addresses tried")
        time.sleep(0.02)
    if not found:
        log("No address answered.")
        if garbage:
            log(f"{garbage} unreadable replies: swap the A and B wires and run again.")
    return found


def phase_dump(ser, addr, log, timeout):
    log("")
    log(f"=== PHASE 3: register read from address {addr} (read-only) ===")
    for start, fields in BLOCKS:
        status, payload, raw = None, None, b""
        for _ in range(3):
            status, payload, raw = transact(ser, addr, start, len(fields), timeout)
            if status in ("ok", "exception"):
                break
            time.sleep(0.1)
        if status == "ok":
            for i, (name, kind) in enumerate(fields):
                log(f"   {start + i}  {name:40s} raw={payload[i]:<6d} {decode(payload[i], kind)}")
        elif status == "exception":
            log(f"   {start}-{start + len(fields) - 1}  refused (exception code {payload})")
        else:
            log(f"   {start}-{start + len(fields) - 1}  no valid reply ({status})  raw={hexs(raw)}")
        time.sleep(0.05)


def main():
    ap = argparse.ArgumentParser(description="Read-only Modbus probe for EvoHeat DHP-R")
    ap.add_argument("--port", help="serial port, e.g. COM5")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--listen", type=int, default=30, help="passive listen seconds (0 to skip)")
    ap.add_argument("--addr", type=int, help="skip the scan and read from this address")
    ap.add_argument("--timeout", type=float, default=0.25, help="reply wait per request, seconds")
    args = ap.parse_args()

    logname = f"evoheat_scan_{dt.datetime.now():%Y%m%d_%H%M%S}.log"
    log = Log(logname)
    log("evoheat_scan.py  -  READ-ONLY probe, sends Modbus function 03 only")
    port = pick_port(args.port, log)
    log(f"Opening {port} at {args.baud} baud, 8 data bits, no parity, 1 stop bit")

    try:
        ser = serial.Serial(port, args.baud, bytesize=8, parity="N", stopbits=1, timeout=0.5)
    except serial.SerialException as e:
        sys.exit(f"Could not open {port}: {e}")

    with ser:
        if args.listen > 0:
            phase_listen(ser, args.listen, log)
        addrs = [args.addr] if args.addr else phase_scan(ser, log, args.timeout)
        for a in addrs:
            phase_dump(ser, a, log, args.timeout)

    log("")
    log(f"Done. Log saved as {logname}")


if __name__ == "__main__":
    main()
