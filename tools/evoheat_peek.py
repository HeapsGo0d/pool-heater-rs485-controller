#!/usr/bin/env python3
"""
evoheat_peek.py - read any register(s) from the heat pump. READ-ONLY.
Needs evoheat_scan.py in the same folder.

Usage:  python evoheat_peek.py COM8 2034        one register
        python evoheat_peek.py COM8 2034 3      three registers starting at 2034
"""
import sys
import time
import serial
from evoheat_scan import transact

if len(sys.argv) < 3:
    sys.exit(__doc__)
port, start = sys.argv[1], int(sys.argv[2])
count = int(sys.argv[3]) if len(sys.argv) > 3 else 1
with serial.Serial(port, 9600, bytesize=8, parity="N", stopbits=1, timeout=0.5) as ser:
    for attempt in range(3):
        status, vals, raw = transact(ser, 1, start, count, 0.4)
        if status in ("ok", "exception"):
            break
        time.sleep(0.2)
    stamp = time.strftime("%H:%M:%S")
    if status == "ok":
        for i, v in enumerate(vals):
            signed = v - 0x10000 if v & 0x8000 else v
            bits = ", ".join(str(b) for b in range(16) if v >> b & 1) or "none"
            print(f"{stamp}  {start + i}: raw={v}  signed={signed}  tenths={signed / 10:.1f}  bits set: {bits}")
    elif status == "exception":
        print(f"{stamp}  {start}: the heat pump refused this register (exception code {vals})")
    else:
        print(f"{stamp}  {start}: no valid reply ({status})")
