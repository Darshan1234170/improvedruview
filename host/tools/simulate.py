#!/usr/bin/env python3
"""
Hardware-free simulator.

Run this and the host, and the whole stack works with no boards at all. It is
the fastest way to see what "correct" looks like before you own the hardware,
and it is how you regression-test changes to the DSP.

    Terminal 1:   python run.py
    Terminal 2:   python tools/simulate.py
    Browser:      http://localhost:8080

    python tools/simulate.py --scenario empty     # nobody there
    python tools/simulate.py --scenario still     # standing, breathing
    python tools/simulate.py --scenario walk      # walking a loop
    python tools/simulate.py --scenario mixed     # walks in, stands, leaves
    python tools/simulate.py --scenario two       # P1 still + P2 walking
    python tools/simulate.py --scenario choreo    # the 8-step 2-person
                                                  # choreography from
                                                  # docs/TESTPLAN.md §3.4,
                                                  # 30 s per step

WHAT IT MODELS
--------------
The physics from docs/WHATS-DIFFERENT.md, honestly:

    H(f,t) = H_static + a(t) * exp(-j * 2*pi * d(t) / lambda)

The dynamic path length d(t) is the true tx -> person -> rx distance, so a
link's sensitivity falls off with excess path length exactly as the Fresnel
geometry says it should. Breathing modulates d(t) by +/-5 mm; walking moves
the person metres.

ACHIEVABLE RATE
---------------
Pure-Python UDP send plus per-frame numpy will not always sustain the full
configured rate on every machine — 300-400 frames/s aggregate is typical. The
host reports the rate it actually ingests, so believe the dashboard rather
than the `--rate` flag. Lower `--rate` or `--nsub` if you want headroom.

WHAT IT DOES NOT MODEL
----------------------
Multipath beyond a single static vector, real AGC behaviour, packet loss,
antenna patterns, or wall attenuation. It is a pipeline test, not a channel
emulator. Do not tune thresholds against it and then expect them to hold on
real hardware.
"""

import argparse
import json
import math
import os
import socket
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

MAGIC = 0x32465652
VERSION = 2
TYPE_CSI = 0
TYPE_RSSI = 1
FLAG_MASK_APPLIED = 1 << 2
FLAG_RAW_IQ = 1 << 3

_HDR = struct.Struct("<IBBBBQ6sHHbbBBBBIf")

C = 3e8
F_CARRIER = 2.437e9          # channel 6
LAMBDA = C / F_CARRIER       # 0.1231 m


def build(node_id, t_us, mac, rx_seq, seq, csi, rssi=-55):
    n = len(csi)
    hdr = _HDR.pack(
        MAGIC, VERSION, node_id, TYPE_CSI,
        FLAG_MASK_APPLIED | FLAG_RAW_IQ,
        t_us, mac, rx_seq, n,
        rssi, -92, 6, 0, 0b0101, 0, seq, 0.0,
    )
    iq = np.empty(2 * n, dtype=np.int8)
    iq[0::2] = np.clip(np.real(csi), -127, 127).astype(np.int8)
    iq[1::2] = np.clip(np.imag(csi), -127, 127).astype(np.int8)
    return hdr + iq.tobytes()


def person_path(scenario, t, room):
    """Return (x, y, present) at time t seconds."""
    w, d = room["width"], room["depth"]

    if scenario == "empty":
        return 0.0, 0.0, False

    if scenario == "still":
        return w * 0.5, d * 0.45, True

    if scenario == "walk":
        # slow loop around the middle of the room
        r = min(w, d) * 0.26
        a = 2 * math.pi * (t / 40.0)
        return w / 2 + r * math.cos(a), d / 2 + r * math.sin(a), True

    if scenario == "mixed":
        c = t % 60.0
        if c < 12:
            return 0.0, 0.0, False                       # empty
        if c < 26:
            f = (c - 12) / 14.0                          # walks in
            return 0.4 + f * (w / 2 - 0.4), 0.4 + f * (d / 2 - 0.4), True
        if c < 46:
            return w / 2, d / 2, True                    # stands, breathing
        f = (c - 46) / 14.0                              # walks out
        return w / 2 - f * (w / 2 - 0.4), d / 2 - f * (d / 2 - 0.4), True

    return 0.0, 0.0, False


def _perimeter(t, room, period=36.0, margin=0.8):
    """Position walking the room perimeter, one lap per `period` seconds."""
    w, d = room["width"] - 2 * margin, room["depth"] - 2 * margin
    per = 2 * (w + d)
    s = (t / period % 1.0) * per
    if s < w:
        x, y = s, 0.0
    elif s < w + d:
        x, y = w, s - w
    elif s < 2 * w + d:
        x, y = w - (s - w - d), d
    else:
        x, y = 0.0, d - (s - 2 * w - d)
    return margin + x, margin + y


def persons_at(scenario, t, room, bpm):
    """
    Everyone in the room at time t: a list of dicts {x, y, bpm, still}.
    Multi-person scenarios exist to exercise the count classifier and the
    motion gate — including the documented hard case '1 active person vs
    2 calm people' (choreo steps 3 vs 2).
    """
    w, d = room["width"], room["depth"]

    if scenario in ("empty", "still", "walk", "mixed"):
        x, y, present = person_path(scenario, t, room)
        still = scenario == "still" or (scenario == "mixed" and 26 <= t % 60 < 46)
        return [dict(x=x, y=y, bpm=bpm, still=still)] if present else []

    if scenario == "enterstill":
        # The realistic acceptance case: walk in for 8 s, then sit still on
        # the corner-A -> RX2 diagonal and just breathe. Presence fires on
        # entry, the hub latch + breathing lock hold it through stillness.
        tx, ty = w * 0.52, d * 0.48
        if t < 8.0:
            f = t / 8.0
            return [dict(x=0.4 + f * (tx - 0.4), y=0.4 + f * (ty - 0.4),
                         bpm=bpm, still=False)]
        return [dict(x=tx, y=ty, bpm=bpm, still=True)]

    if scenario == "two":
        # P1 seated still near the corner-A -> RX2 diagonal; P2 walking.
        p1 = dict(x=w * 0.5, y=d * 0.45, bpm=bpm, still=True)
        x2, y2 = _perimeter(t, room)
        p2 = dict(x=x2, y=y2, bpm=bpm + 4, still=False)
        return [p1, p2]

    if scenario == "choreo":
        # docs/TESTPLAN.md §3.4, compressed to 30 s per step, looping.
        step = int(t // 30.0) % 8
        p1_still = dict(x=w * 0.5, y=d * 0.5, bpm=bpm, still=True)
        p1_q = dict(x=w * 0.25, y=d * 0.30, bpm=bpm, still=True)
        p2_q = dict(x=w * 0.75, y=d * 0.70, bpm=bpm + 4, still=True)
        walk1 = dict(zip("xy", _perimeter(t, room)), bpm=bpm, still=False)
        walk2 = dict(zip("xy", _perimeter(t + 13.0, room)), bpm=bpm + 4,
                     still=False)
        return [
            [],                       # 0 empty
            [p1_still],               # 1 P1 centre, still
            [walk1],                  # 2 P1 walks perimeter
            [p1_q, p2_q],             # 3 both still, opposite quadrants
            [p1_q, walk2],            # 4 P1 still + P2 walking
            [walk1, walk2],           # 5 both walking
            [p1_still],               # 6 P2 exited
            [],                       # 7 P1 exited
        ][step]

    return []


class _Args:
    """Plain holder so run_simulator() can call the same body as main()."""
    scenario = "mixed"
    host = "127.0.0.1"
    rate = 100.0
    bpm = 15.0
    nsub = 52
    snr = 22.0


def run_simulator(cfg, scenario="mixed", host="127.0.0.1", rate=100.0,
                  bpm=15.0, nsub=52, snr=22.0, stop=None, quiet=True):
    """
    Library entry point.

    `cfg` is the parsed config.json dict; `stop` an optional threading.Event.
    The launcher uses this so demo mode needs no subprocess and behaves
    identically inside a frozen executable.
    """
    a = _Args()
    a.scenario, a.host, a.rate = scenario, host, rate
    a.bpm, a.nsub, a.snr = bpm, nsub, snr
    return _run(cfg, a, stop=stop, quiet=quiet)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(HERE), "config.json"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--scenario", default="mixed",
                    choices=["empty", "still", "walk", "mixed",
                             "enterstill", "two", "choreo"])
    ap.add_argument("--rate", type=float, default=100.0)
    ap.add_argument("--bpm", type=float, default=15.0, help="breathing rate")
    ap.add_argument("--nsub", type=int, default=52)
    ap.add_argument("--snr", type=float, default=22.0, help="dB")
    args = ap.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return _run(cfg, args, stop=None, quiet=False)


def _run(cfg, args, stop=None, quiet=False):
    room = cfg["room"]
    illum = np.array(cfg["illuminator"]["pos"], dtype=float)
    mac = bytes(int(x, 16) for x in cfg["illuminator"]["mac"].split(":"))

    nodes = {int(k): v for k, v in cfg["nodes"].items()
             if isinstance(v, dict) and v.get("type") == "csi"}
    # RSSI-only nodes (BW16). They contribute real links to the tomography, so
    # the simulator must produce them too - otherwise you cannot test the
    # layout you are actually going to build.
    rssi_nodes = {int(k): v for k, v in cfg["nodes"].items()
                  if isinstance(v, dict) and v.get("type") == "rssi"}
    if not nodes:
        print("no CSI nodes in config.json"); return

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    port = int(cfg.get("udp_port", 5566))

    rng = np.random.default_rng(42)
    K = args.nsub

    # static channel: one dominant component plus small frequency-selective
    # structure, different per node
    static = {nid: (40 + 8 * rng.standard_normal(K)) *
                   np.exp(1j * rng.uniform(0, 2 * np.pi, K))
              for nid in nodes}

    noise_amp = 40.0 / (10 ** (args.snr / 20.0))

    if not quiet:
        print(f"simulator -> {args.host}:{port}")
        print(f"  scenario {args.scenario}   rate {args.rate} Hz   "
              f"{len(nodes)} nodes   {K} subcarriers   breathing {args.bpm} bpm")
        print("  Ctrl-C to stop\n")

    t0 = time.time()
    seq = 0
    dt = 1.0 / args.rate
    next_t = t0
    last_log = t0

    try:
        while not (stop is not None and stop.is_set()):
            # Hybrid sleep. Windows' default timer granularity is ~15.6 ms, so
            # a plain time.sleep(0.01) returns either immediately or 15 ms
            # late — which turns a 100 Hz stream into an erratic burst. Sleep
            # most of the interval, then spin the last 2 ms.
            now = time.time()
            if now < next_t:
                coarse = next_t - now - 0.002
                if coarse > 0:
                    time.sleep(coarse)
                while time.time() < next_t:
                    pass
            next_t += dt
            # Never accumulate timing debt. Without this, a slow loop falls
            # behind and then fires a burst to "catch up", which is exactly
            # the irregular sampling this project exists to avoid.
            if next_t < time.time() - dt:
                next_t = time.time() + dt
            t = time.time() - t0
            seq += 1

            people = persons_at(args.scenario, t, room, args.bpm)
            present = bool(people)
            px, py = (people[0]["x"], people[0]["y"]) if people else (0.0, 0.0)

            # Scatterers this frame. A WALKING person is one whole-body
            # scatterer whose position sweeps wavelengths per second — the
            # entire channel churns. A STILL person is a STATIC body
            # reflector (constant phasor — no observable motion) plus a
            # small CHEST scatterer oscillating HORIZONTALLY by +/-5 mm.
            # Horizontal matters: with near-coplanar links a vertical 5 mm
            # barely changes any path length (measured in this simulator:
            # ~0.1 mm path change — invisible), while a horizontal 5 mm
            # toward a link changes the path by up to 10 mm round trip
            # = 0.5 rad at 2.4 GHz. This is also why the acceptance test
            # seats the subject CHEST FACING the LOS line (TESTPLAN §3.2).
            scatterers = []           # (xyz, amp_scale, moving)
            for p in people:
                base = np.array([p["x"], p["y"], 1.15])
                if p.get("still"):
                    # chest faces corner A (the illuminator)
                    u = illum[:2] - base[:2]
                    n = np.linalg.norm(u)
                    u = u / n if n > 1e-6 else np.array([1.0, 0.0])
                    b = 0.005 * math.sin(2 * math.pi * (p["bpm"] / 60.0) * t)
                    chest = base + np.array([u[0], u[1], 0.0]) * (0.10 + b)
                    scatterers.append((base, 1.0, False))    # static body
                    scatterers.append((chest, 0.30, True))   # breathing chest
                else:
                    scatterers.append((base, 1.0, True))

            for nid, meta in nodes.items():
                rx = np.array(meta["pos"], dtype=float)

                H = static[nid].copy()

                # Every scatterer contributes its own component — they
                # SUPERPOSE, which is exactly why separating people again
                # from a single-antenna measurement is the hard problem the
                # feasibility report descopes.
                for person, ascale, _moving in scatterers:
                    d_tx = np.linalg.norm(person - illum)
                    d_rx = np.linalg.norm(person - rx)
                    d_direct = np.linalg.norm(rx - illum)
                    excess = d_tx + d_rx - d_direct

                    # Fresnel-style falloff: a link only sees a body near its
                    # line of sight. This is what makes the link pattern carry
                    # position information at all.
                    w = math.exp(-max(excess, 0.0) / 0.9)
                    amp = 14.0 * w * ascale

                    if amp > 0.05:
                        # dynamic path rotates one full turn per wavelength of
                        # path change — the mechanism in Figure 1 of the docs
                        phase = -2 * np.pi * (d_tx + d_rx) / LAMBDA
                        # mild frequency dependence across the band
                        kfac = 1.0 + 0.0006 * (np.arange(K) - K / 2)
                        H = H + amp * np.exp(1j * phase * kfac)

                H = H + noise_amp * (rng.standard_normal(K) +
                                     1j * rng.standard_normal(K)) / math.sqrt(2)

                # int8 quantisation, like the real hardware
                H = H / max(1.0, np.abs(H).max() / 110.0)

                pkt = build(nid, int(t * 1e6), mac, seq & 0xFFFF, seq, H,
                            rssi=int(-45 - 12 * np.random.rand()))
                sock.sendto(pkt, (args.host, port))

            # ---- RSSI-only nodes (BW16) ------------------------------------
            # No CSI, one scalar per frame. The body shadows the link, so RSSI
            # dips and fluctuates when someone is near the line of sight —
            # which is exactly the observable radio tomography needs. Coarser
            # than CSI, but a real extra link, and link count is what makes
            # position solvable at all.
            for nid, meta in rssi_nodes.items():
                rx = np.array(meta["pos"], dtype=float)
                base = -48.0
                for person, ascale, _moving in scatterers:
                    d_rx = np.linalg.norm(person - rx)
                    excess = max(np.linalg.norm(person - illum)
                                 + d_rx - np.linalg.norm(rx - illum), 0.0)
                    w = math.exp(-excess / 0.9) * ascale
                    # shadowing dip plus multipath fluctuation
                    base += -6.0 * w + 3.0 * w * math.sin(
                        2 * math.pi * (args.bpm / 60.0) * t)
                base += 0.6 * rng.standard_normal()

                hdr = _HDR.pack(MAGIC, VERSION, nid, TYPE_RSSI, 0,
                                int(t * 1e6), mac, seq & 0xFFFF, 0,
                                int(np.clip(base, -100, -20)), -92,
                                6, 0, 0, 0, seq, 0.0)
                sock.sendto(hdr, (args.host, port))

            if not quiet and time.time() - last_log > 5.0:
                print(f"  t={t:6.1f}s  people={len(people)}  "
                      f"p1=({px:4.2f},{py:4.2f})  frames={seq * len(nodes)}")
                last_log = time.time()

    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
