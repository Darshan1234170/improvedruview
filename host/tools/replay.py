#!/usr/bin/env python3
"""
Replay a recording through the live pipeline.

    python tools/replay.py session.jsonl              # real-time, to :5566
    python tools/replay.py session.jsonl --speed 4    # 4x fast-forward
    python tools/replay.py session.jsonl --speed 0    # as fast as possible

Recordings come from `python run.py --record session.jsonl`. Replay rebuilds
each RVF2 datagram from the logged fields and paces it by the ORIGINAL host
arrival timestamps, so the host under test sees the same stream the live
session saw — same rates, same gaps, same everything the recorder kept.

This is how a bug seen once in the room becomes a repeatable test case on
the desk. Offline tuning loop:

    terminal 1:  python run.py
    terminal 2:  python tools/replay.py captures/walk_test.jsonl
"""

import argparse
import json
import os
import socket
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ruview import protocol  # noqa: E402

_HDR = struct.Struct("<IBBBBQ6sHHbbBBBBIf")


def rebuild(rec):
    """One logged json record -> RVF2 datagram bytes."""
    mac = bytes(int(x, 16) for x in rec["mac"].split(":"))
    ftype = int(rec.get("type", 0))
    flags = protocol.FLAG_MASK_APPLIED
    payload = b""
    n = 0
    if ftype == protocol.TYPE_CSI and "re" in rec:
        flags |= protocol.FLAG_RAW_IQ
        re_ = np.asarray(rec["re"], dtype=np.int64)
        im_ = np.asarray(rec["im"], dtype=np.int64)
        n = re_.size
        iq = np.empty(2 * n, dtype=np.int8)
        iq[0::2] = np.clip(re_, -127, 127).astype(np.int8)
        iq[1::2] = np.clip(im_, -127, 127).astype(np.int8)
        payload = iq.tobytes()
    hdr = _HDR.pack(protocol.MAGIC, protocol.VERSION, int(rec["node"]),
                    ftype, flags, int(rec.get("t_rx_us", 0)), mac,
                    int(rec.get("rx_seq", 0)) & 0xFFFF, n,
                    int(rec.get("rssi", -60)), -92, 6, 0, 0, 0,
                    int(rec.get("seq", 0)) & 0xFFFFFFFF,
                    float(rec.get("psi", 0.0)))
    return hdr + payload


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("recording")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5566)
    ap.add_argument("--speed", type=float, default=1.0,
                    help="1 = real time, 0 = no pacing")
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sent = 0
    t_first = None
    wall_start = time.perf_counter()

    with open(args.recording, "r", encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "node" not in rec:
                continue
            t = float(rec["t"])
            if t_first is None:
                t_first = t
            if args.speed > 0:
                due = wall_start + (t - t_first) / args.speed
                lag = due - time.perf_counter()
                if lag > 0.002:
                    time.sleep(lag - 0.001)
                while time.perf_counter() < due:
                    pass
            sock.sendto(rebuild(rec), (args.host, args.port))
            sent += 1
            if sent % 5000 == 0:
                print(f"  {sent} frames, t={t - t_first:7.1f} s")

    print(f"done: {sent} frames replayed to {args.host}:{args.port}")


if __name__ == "__main__":
    main()
