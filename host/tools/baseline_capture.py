#!/usr/bin/env python3
"""
Empty-room baseline capture for the static-presence channel.

    python tools/baseline_capture.py            # 5 min on :5566
    python tools/baseline_capture.py --minutes 5 --out ../data/baseline.npz

PROTOCOL (docs/TESTPLAN.md Session A — follow it exactly):
  1. Start this script.
  2. LEAVE THE ROOM and close the door. The countdown gives you 15 s.
  3. Stay out until it prints DONE. Anybody in the room during capture
     poisons the baseline in the exact way that later reads as 'presence'.

Re-run after ANY furniture, antenna, router or door-state change, and
always after moving to the Faraday room. Baselines age silently.

The capture self-checks: if the WiDetect statistic says the room was NOT
quiet during the run, the file is not written.

NOTE: run.py must not be running (both bind :5566).
"""

import argparse
import os
import socket
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ruview import protocol, detect  # noqa: E402
from ruview.staticpresence import LinkBaseline, StaticPresence  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5566)
    ap.add_argument("--minutes", type=float, default=5.0)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(HERE),
                                                  "data", "baseline.npz"))
    ap.add_argument("--grace", type=float, default=15.0,
                    help="seconds to leave the room before capture starts")
    args = ap.parse_args()

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    try:
        s.bind(("0.0.0.0", args.port))
    except OSError as e:
        sys.exit(f"cannot bind :{args.port} ({e}) — is run.py still running?")
    s.settimeout(0.5)

    print(f"LEAVE THE ROOM NOW — capture starts in {args.grace:.0f} s "
          f"and runs {args.minutes:.0f} min.")
    time.sleep(args.grace)
    print("capturing ...")

    t_end = time.time() + args.minutes * 60.0
    baselines = {}
    detectors = {}
    frames = 0
    quiet_frames = 0

    while time.time() < t_end:
        try:
            data, _ = s.recvfrom(2048)
        except socket.timeout:
            continue
        f = protocol.parse(data, t_host=time.time())
        if f is None or f.frame_type != protocol.TYPE_CSI or f.csi is None:
            continue
        frames += 1
        key = StaticPresence.link_key(f.link)
        if key not in baselines:
            baselines[key] = LinkBaseline()
            detectors[key] = detect.WiDetect(window=256, pfa=1e-3)
        det = detectors[key]
        det.update(f.csi)
        if det.warmed_up and not det.present:
            baselines[key].add(f.csi)
            quiet_frames += 1
        elif not det.warmed_up:
            baselines[key].add(f.csi)      # warm-up frames still usable

    s.close()
    if frames < 1000:
        sys.exit(f"only {frames} CSI frames — too few for a baseline. "
                 f"Check the links with tools/rate_probe.py first.")

    moving = any(d.present for d in detectors.values())
    quiet_frac = quiet_frames / max(frames, 1)
    if moving or quiet_frac < 0.9:
        sys.exit(f"REFUSED: the room was not quiet "
                 f"({quiet_frac*100:.0f}% quiet frames, motion at end: "
                 f"{moving}). A poisoned baseline reads as presence later. "
                 f"Re-run with the room genuinely empty.")

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    links = StaticPresence.save(args.out, baselines)
    print(f"DONE. {frames} frames, {quiet_frac*100:.0f}% quiet.")
    print(f"baseline -> {args.out}   links: {links}")
    print("run.py will pick it up on next start (static_presence.baseline "
          "in config.json).")


if __name__ == "__main__":
    main()
