#!/usr/bin/env python3
"""
evoheat_write.py - guarded Modbus WRITE tool for an EvoHeat DHP-R on port 3 (CN13).

It can change only these registers, and nothing else:
    1011  power           0 = off, 1 = on
    1012  mode            0 = cooling, 1 = heating, 2 = auto
    1135  cooling setpoint
    1136  heating setpoint
    1137  auto setpoint
Setpoints are refused outside 15.0 to 38.0 C, and outside the limits the heat
pump itself reports (registers 1140-1143). Every write shows the current value
and the new value, and waits for you to type  yes.

Requires:  pip install pyserial

Usage:
  python evoheat_write.py --port COM8 test             guided setpoint test (recommended first)
  python evoheat_write.py --port COM8 show             read the five registers, write nothing
  python evoheat_write.py --port COM8 setpoint 34.5    set the heating setpoint
  python evoheat_write.py --port COM8 power on         or: power off
  python evoheat_write.py --port COM8 mode heating     or: cooling, auto

A log file is saved in the folder you run it from.
"""

import argparse
import datetime as dt
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("pyserial is not installed. Run:  python -m pip install pyserial")

REG_POWER, REG_MODE = 1011, 1012
REG_SP_COOL, REG_SP_HEAT, REG_SP_AUTO = 1135, 1136, 1137
WRITABLE = {REG_POWER: "power", REG_MODE: "mode", REG_SP_COOL: "cooling setpoint",
            REG_SP_HEAT: "heating setpoint", REG_SP_AUTO: "auto setpoint"}
SETPOINT_REGS = (REG_SP_COOL, REG_SP_HEAT, REG_SP_AUTO)
HARD_MIN, HARD_MAX = 15.0, 38.0          # absolute setpoint limits, deg C
MODES = {"cooling": 0, "heating": 1, "auto": 2}


class Log:
    def __init__(self, path):
        self.f = open(path, "w", encoding="utf-8")

    def __call__(self, msg=""):
        line = f"{dt.datetime.now().strftime('%H:%M:%S.%f')[:-3]}  {msg}"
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


def with_crc(body: bytes) -> bytes:
    c = crc16(body)
    return body + bytes([c & 0xFF, c >> 8])


def hexs(b: bytes) -> str:
    return " ".join(f"{x:02X}" for x in b)


def exchange(ser, req: bytes, timeout: float) -> bytes:
    ser.reset_input_buffer()
    ser.write(req)
    ser.flush()
    ser.timeout = timeout
    buf = ser.read(1)
    if buf:
        ser.timeout = 0.05
        while True:
            chunk = ser.read(256)
            if not chunk:
                break
            buf += chunk
    if buf.startswith(req) and len(buf) > len(req):   # adapter echo of our own bytes
        buf = buf[len(req):]
    return buf


def frame_ok(f: bytes) -> bool:
    return len(f) >= 5 and crc16(f[:-2]) == (f[-2] | f[-1] << 8)


class Pump:
    def __init__(self, ser, addr, log, timeout, use_fc16):
        self.ser, self.addr, self.log, self.timeout, self.use_fc16 = ser, addr, log, timeout, use_fc16

    def read(self, register, count=1):
        """Returns a list of raw values, or None."""
        req = with_crc(bytes([self.addr, 3, register >> 8, register & 0xFF, 0, count]))
        for _ in range(3):
            r = exchange(self.ser, req, self.timeout)
            if len(r) == 5 + 2 * count and r[0] == self.addr and r[1] == 3 and frame_ok(r):
                return [r[3 + 2 * i] << 8 | r[4 + 2 * i] for i in range(count)]
            time.sleep(0.15)
        self.log(f"   read of {register} failed, last reply: {hexs(r) or '(nothing)'}")
        return None

    def write(self, register, value):
        """One write, never retried automatically. Returns 'ok', 'refused' or 'unclear'."""
        if register not in WRITABLE:
            raise SystemExit(f"Refusing to write register {register}: not on the allowed list.")
        if not 0 <= value <= 0xFFFF:
            raise SystemExit("Value out of range.")
        if self.use_fc16:
            req = with_crc(bytes([self.addr, 16, register >> 8, register & 0xFF, 0, 1, 2,
                                  value >> 8, value & 0xFF]))
            expect = with_crc(bytes([self.addr, 16, register >> 8, register & 0xFF, 0, 1]))
        else:
            req = with_crc(bytes([self.addr, 6, register >> 8, register & 0xFF,
                                  value >> 8, value & 0xFF]))
            expect = req
        self.log(f"   TX {hexs(req)}")
        r = exchange(self.ser, req, max(self.timeout, 0.5))
        self.log(f"   RX {hexs(r) or '(nothing)'}")
        if r == expect:
            return "ok"
        if len(r) == 5 and r[0] == self.addr and r[1] & 0x80 and frame_ok(r):
            self.log(f"   The heat pump refused the write (exception code {r[2]}).")
            return "refused"
        return "unclear"


def temp(raw):
    return (raw - 0x10000 if raw & 0x8000 else raw) / 10


def describe(register, raw):
    if register == REG_POWER:
        return {0: "off", 1: "on"}.get(raw, f"? ({raw})")
    if register == REG_MODE:
        return {v: k for k, v in MODES.items()}.get(raw, f"? ({raw})")
    return f"{temp(raw):.1f} C"


def show(p):
    vals = {}
    a = p.read(REG_POWER, 2)
    b = p.read(REG_SP_COOL, 3)
    if a is None or b is None:
        raise SystemExit("Could not read the heat pump. Check wiring, port and that it has power.")
    vals[REG_POWER], vals[REG_MODE] = a
    vals[REG_SP_COOL], vals[REG_SP_HEAT], vals[REG_SP_AUTO] = b
    for reg in sorted(vals):
        p.log(f"   {reg}  {WRITABLE[reg]:17s} {describe(reg, vals[reg])}   (raw {vals[reg]})")
    return vals


def device_limits(p, register):
    """Setpoint limits as the heat pump reports them: 1140/1141 cooling, 1142/1143 heating."""
    lim = p.read(1140, 4)
    if lim is None:
        raise SystemExit("Could not read the heat pump's own setpoint limits. Stopping.")
    cool_lo, cool_hi, heat_lo, heat_hi = (temp(x) for x in lim)
    if register == REG_SP_COOL:
        return cool_lo, cool_hi
    if register == REG_SP_HEAT:
        return heat_lo, heat_hi
    return cool_lo, heat_hi


def confirm(prompt):
    return input(f"{prompt}  Type yes to proceed: ").strip().lower() == "yes"


def guarded_write(p, register, raw_new, wait_s=12):
    cur = p.read(register)
    if cur is None:
        raise SystemExit("Could not read the current value, so nothing was written.")
    cur = cur[0]
    name = WRITABLE[register]
    if register in SETPOINT_REGS:
        t = temp(raw_new)
        lo, hi = device_limits(p, register)
        lo, hi = max(lo, HARD_MIN), min(hi, HARD_MAX)
        if not lo <= t <= hi:
            raise SystemExit(f"Refusing: {t:.1f} C is outside the allowed range {lo:.1f} to {hi:.1f} C.")
    p.log(f"Register {register} ({name}): now {describe(register, cur)}, "
          f"new value {describe(register, raw_new)}")
    if cur == raw_new:
        p.log("   Already at that value. Nothing to write.")
        return True
    if not confirm("   Write this?"):
        p.log("   Cancelled. Nothing was written.")
        return False
    result = p.write(register, raw_new)
    if result == "refused":
        return False
    if result == "unclear":
        p.log("   No clear acknowledgement. Not re-sending. Reading back to see what happened.")
    end = time.time() + wait_s
    got = None
    while time.time() < end:
        time.sleep(1.0)
        r = p.read(register)
        got = r[0] if r else None
        if got == raw_new:
            p.log(f"   Read back: {describe(register, got)}  -  write CONFIRMED")
            return True
    p.log(f"   Read back after {wait_s} s: {describe(register, got) if got is not None else 'no reply'}"
          f"  -  write NOT confirmed")
    return False


def cmd_test(p):
    p.log("=== Guided setpoint test ===")
    vals = show(p)
    orig = vals[REG_SP_HEAT]
    step = -5 if temp(orig) + 0.5 > HARD_MAX else 5
    target = orig + step
    p.log("")
    p.log(f"Step 1: change the heating setpoint from {temp(orig):.1f} to {temp(target):.1f} C")
    ok = guarded_write(p, REG_SP_HEAT, target)
    if not ok:
        p.log("Test stopped. The setpoint was not changed by this script, or the change is unconfirmed.")
        p.log("Check the panel and run:  python evoheat_write.py --port <port> show")
        return
    p.log("")
    input(f"Step 2: look at the panel. Does it show {temp(target):.1f} C?  Press Enter when you have checked. ")
    seen = input("        What does the panel show? (type the number, or just Enter to skip) ").strip()
    p.log(f"   Panel reported by user: {seen or '(skipped)'}")
    p.log("")
    p.log(f"Step 3: restore the heating setpoint to {temp(orig):.1f} C")
    if guarded_write(p, REG_SP_HEAT, orig):
        p.log("Test complete: write, read-back and restore all worked.")
    else:
        p.log(f"RESTORE NOT CONFIRMED. Set the panel back to {temp(orig):.1f} C by hand.")


def main():
    ap = argparse.ArgumentParser(description="Guarded write tool for EvoHeat DHP-R (port 3)")
    ap.add_argument("--port", required=True, help="serial port, e.g. COM8")
    ap.add_argument("--addr", type=int, default=1, help="Modbus address (default 1)")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--timeout", type=float, default=0.4)
    ap.add_argument("--fc16", action="store_true",
                    help="use Modbus function 16 instead of 06 (only if 06 is refused)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("test")
    sub.add_parser("show")
    s = sub.add_parser("setpoint")
    s.add_argument("temperature", type=float)
    s = sub.add_parser("power")
    s.add_argument("state", choices=["on", "off"])
    s = sub.add_parser("mode")
    s.add_argument("name", choices=sorted(MODES))
    args = ap.parse_args()

    logname = f"evoheat_write_{dt.datetime.now():%Y%m%d_%H%M%S}.log"
    log = Log(logname)
    log(f"evoheat_write.py  command: {args.cmd}  port {args.port}  address {args.addr}  "
        f"function {'16' if args.fc16 else '06'}")
    try:
        ser = serial.Serial(args.port, args.baud, bytesize=8, parity="N", stopbits=1, timeout=0.5)
    except serial.SerialException as e:
        sys.exit(f"Could not open {args.port}: {e}")
    with ser:
        p = Pump(ser, args.addr, log, args.timeout, args.fc16)
        if args.cmd == "test":
            cmd_test(p)
        elif args.cmd == "show":
            show(p)
        elif args.cmd == "setpoint":
            raw = round(args.temperature * 10)
            if raw % 5:
                sys.exit("Use steps of 0.5 C.")
            guarded_write(p, REG_SP_HEAT, raw)
        elif args.cmd == "power":
            log("Note: register 1011 can take a minute or two to follow a change, so the")
            log("read-back waits up to 20 s. Watch the panel as well.")
            guarded_write(p, REG_POWER, 1 if args.state == "on" else 0, wait_s=20)
        elif args.cmd == "mode":
            guarded_write(p, REG_MODE, MODES[args.name])
    log(f"Log saved as {logname}")


if __name__ == "__main__":
    main()
