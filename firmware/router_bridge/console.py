#!/usr/bin/env python3
"""
Drive the DIR-825 serial console THROUGH the ESP32 bridge on a COM port.

The ESP32 (running router_bridge.ino) is a transparent wire: bytes we write
to the COM port go to the router's RX, bytes the router sends come back. So
this script IS a router console, just with an ESP32 in the middle.

    python console.py probe                       # what state is the console in?
    python console.py send  --text "cat /proc/cpuinfo" --wait 2
    python console.py login --user root --password admin
    python console.py listen --seconds 40 --out bootlog.txt   # capture a boot log

Opening the port briefly resets the ESP32 (auto-reset circuit) — harmless,
it just re-runs the bridge; the ROUTER's console session is unaffected.
"""

import argparse
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("pyserial not installed:  pip install pyserial")

BRIDGE_MARK = b"[router-bridge ready"


def open_port(port, baud=115200):
    try:
        s = serial.Serial(port, baud, timeout=0.1)
    except serial.SerialException as e:
        sys.exit(f"cannot open {port}: {e}\n"
                 f"  - is another program (pio monitor / Arduino IDE) holding it?\n"
                 f"  - is the ESP32 really on {port}?")
    time.sleep(0.4)     # let the open-induced ESP32 reset settle
    return s


def read_for(s, seconds):
    end = time.time() + seconds
    buf = bytearray()
    while time.time() < end:
        chunk = s.read(4096)
        if chunk:
            buf += chunk
        else:
            time.sleep(0.02)
    return bytes(buf)


def printable_ratio(data):
    if not data:
        return 1.0
    ok = sum(1 for b in data if 9 <= b <= 13 or 32 <= b <= 126)
    return ok / len(data)


def show(data, label=None):
    if label:
        print(f"\n----- {label} ({len(data)} bytes) -----")
    if not data:
        print("(nothing)")
        return
    ratio = printable_ratio(data)
    if ratio < 0.6 and len(data) > 20:
        print(f"!! {(1-ratio)*100:.0f}% non-printable — likely WRONG BAUD on "
              f"the router side. Try reflashing router_bridge.ino with "
              f"ROUTER_BAUD 57600 or 38400.")
        print(data[:200].hex(" "))
        return
    sys.stdout.write(data.decode("utf-8", "replace"))
    sys.stdout.write("\n")
    sys.stdout.flush()


def expect(s, patterns, timeout):
    """Read until one of `patterns` (list of bytes) appears or timeout.
    Returns (index_or_-1, accumulated_bytes)."""
    end = time.time() + timeout
    buf = bytearray()
    while time.time() < end:
        chunk = s.read(4096)
        if chunk:
            buf += chunk
            for i, p in enumerate(patterns):
                if p in buf:
                    return i, bytes(buf)
        else:
            time.sleep(0.02)
    return -1, bytes(buf)


def cmd_probe(a):
    s = open_port(a.port)
    read_for(s, 1.2)                      # drain the bridge banner + idle
    print("[console] sending <Enter> x2 to reveal a prompt...")
    s.write(b"\r\n")
    time.sleep(0.6)
    s.write(b"\r\n")
    data = read_for(s, 2.0)
    show(data, "console response")
    tail = data[-80:].decode("utf-8", "replace").strip()
    print("\n[console] verdict:")
    low = data.lower()
    if b"login:" in low or b"username" in low:
        print("  -> LOGIN PROMPT. Run: console.py login --user <u> --password <p>")
    elif b"password" in low:
        print("  -> PASSWORD PROMPT (username maybe skipped).")
    elif any(p in data[-6:] for p in (b"# ", b"#", b"$ ", b"$", b"> ")):
        print(f"  -> looks like a SHELL PROMPT already: ...{tail!r}")
    elif not data:
        print("  -> SILENT. Console may be idle, disabled, or wrong baud. "
              "Try a power-cycle capture: console.py listen --seconds 40")
    else:
        print(f"  -> unclear. Last bytes: ...{tail!r}")
    s.close()


def cmd_send(a):
    s = open_port(a.port)
    read_for(s, 0.4)
    payload = a.text.encode() + (b"\r\n" if not a.no_enter else b"")
    s.write(payload)
    data = read_for(s, a.wait)
    show(data, f"after sending {a.text!r}")
    s.close()


def cmd_login(a):
    s = open_port(a.port)
    read_for(s, 0.5)
    s.write(b"\r\n")
    idx, _ = expect(s, [b"login:", b"ogin:", b"assword", b"# ", b"$ "], 4.0)
    if idx in (0, 1):
        s.write(a.user.encode() + b"\r\n")
        expect(s, [b"assword"], 3.0)
        s.write(a.password.encode() + b"\r\n")
    elif idx == 2:
        s.write(a.password.encode() + b"\r\n")
    elif idx in (3, 4):
        print("[console] already at a shell — no login needed.")
        s.close()
        return
    data = read_for(s, 2.5)
    show(data, "after login")
    low = data.lower()
    if b"incorrect" in low or b"fail" in low or b"login:" in low:
        print("[console] LOGIN FAILED with those credentials.")
    elif any(p in data[-6:] for p in (b"#", b"$", b">")):
        print("[console] LOGIN OK — shell reached.")
    else:
        print("[console] unclear; inspect the output above.")
    s.close()


def cmd_run(a):
    """Run several shell commands in ONE console session."""
    s = open_port(a.port)
    read_for(s, 0.5)
    s.write(b"\r\n")
    read_for(s, 0.4)
    for c in a.cmds:
        print(f"\n===== $ {c} =====")
        s.write(c.encode() + b"\r\n")
        show(read_for(s, a.wait))
    s.close()


def cmd_listen(a):
    s = open_port(a.port)
    print(f"[console] listening on {a.port} for {a.seconds}s. "
          f"POWER-CYCLE THE ROUTER NOW to capture its boot log.")
    data = read_for(s, a.seconds)
    show(data, "captured")
    if a.out:
        with open(a.out, "wb") as f:
            f.write(data)
        print(f"[console] saved {len(data)} bytes -> {a.out}")
    s.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="COM58")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe").set_defaults(func=cmd_probe)

    p = sub.add_parser("send")
    p.add_argument("--text", required=True)
    p.add_argument("--wait", type=float, default=2.0)
    p.add_argument("--no-enter", action="store_true")
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("login")
    p.add_argument("--user", required=True)
    p.add_argument("--password", default="")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("run")
    p.add_argument("--cmds", nargs="+", required=True)
    p.add_argument("--wait", type=float, default=2.0)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("listen")
    p.add_argument("--seconds", type=float, default=40.0)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_listen)

    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
