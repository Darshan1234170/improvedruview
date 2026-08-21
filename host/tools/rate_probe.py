#!/usr/bin/env python3
"""
Rate probe — run this BEFORE every session (docs/TESTPLAN.md, global rule).

    python tools/rate_probe.py                # 30 s capture on :5566
    python tools/rate_probe.py --seconds 60

Reports, PER LINK, from a live capture (never from a config file):

    * achieved CSI rate (median inter-arrival, Jensen-safe)
    * radio loss    — gaps in the ILLUMINATOR's 802.11 sequence: frames the
                      radio itself never demodulated (RF problem)
    * backhaul loss — gaps in the node's own send counter: frames the radio
                      got but UDP lost on the way here (network/host problem)
    * rx_seq gap histogram, RSSI range, subcarrier count seen

The distinction between the two losses decides which knob to turn. The
numbers this prints are the ONLY rates any analysis may quote — a doc-derived
'74 Hz' once poisoned a whole analysis chain (docs/REDTEAM.md item 17).

NOTE: run.py must NOT be running (both bind :5566). Stop it first.
"""

import argparse
import os
import socket
import sys
import time
from collections import Counter, defaultdict

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ruview import protocol  # noqa: E402
from ruview.align import LinkStats  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5566)
    ap.add_argument("--seconds", type=float, default=30.0)
    args = ap.parse_args()

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    try:
        s.bind(("0.0.0.0", args.port))
    except OSError as e:
        sys.exit(f"cannot bind :{args.port} ({e}) — is run.py still running?")
    s.settimeout(0.5)

    print(f"probing UDP :{args.port} for {args.seconds:.0f} s ...")
    t_end = time.time() + args.seconds

    stats = defaultdict(LinkStats)
    arrivals = defaultdict(list)
    gaps = defaultdict(Counter)
    rssi = defaultdict(list)
    nsub = defaultdict(Counter)
    last_useq = {}
    n_datagrams = 0

    while time.time() < t_end:
        try:
            data, _ = s.recvfrom(2048)
        except socket.timeout:
            continue
        f = protocol.parse(data, t_host=time.time())
        if f is None or f.frame_type != protocol.TYPE_CSI:
            continue
        n_datagrams += 1
        lk = f.link
        useq = stats[lk].update(f.rx_seq, f.seq, f.t_rx_us)
        if lk in last_useq:
            gaps[lk][min(useq - last_useq[lk], 20)] += 1
        last_useq[lk] = useq
        arrivals[lk].append(f.t_host)
        rssi[lk].append(f.rssi)
        nsub[lk][f.n_values] += 1

    s.close()
    if not stats:
        sys.exit("no CSI frames received. Check node power, RV_HOST_IP, "
                 "and that the illuminator is transmitting.")

    print(f"\n{n_datagrams} CSI frames from {len(stats)} link(s)\n")
    for lk in sorted(stats):
        st = stats[lk]
        t = np.array(arrivals[lk])
        dt = np.diff(t)
        dt = dt[(dt > 0.0005) & (dt < 1.0)]
        hz = 1.0 / np.median(dt) if dt.size else 0.0
        r = rssi[lk]
        print(f"link {lk}")
        print(f"   rate          : {hz:6.1f} Hz   (median interval "
              f"{np.median(dt)*1000:.1f} ms, p95 {np.percentile(dt,95)*1000:.1f} ms)"
              if dt.size else "   rate          : n/a")
        print(f"   radio loss    : {st.radio_loss*100:5.2f} %   "
              f"(missed illuminator frames)")
        print(f"   backhaul loss : {st.backhaul_lost} frames   "
              f"(sent by node, lost on UDP)")
        print(f"   rssi          : {min(r)} .. {max(r)} dBm")
        print(f"   subcarriers   : {dict(nsub[lk])}")
        gp = {k: v for k, v in sorted(gaps[lk].items()) if k != 1}
        if gp:
            print(f"   seq gaps >1   : {gp}  (20 = '20 or more')")
        print()

    worst = max(st.radio_loss for st in stats.values())
    bl = sum(st.backhaul_lost for st in stats.values())
    total = sum(st.received for st in stats.values())
    print("verdict:", end=" ")
    if worst > 0.02:
        print(f"RADIO loss {worst*100:.1f}% > 2% — check channel, distance, "
              f"antenna orientation, interference.")
    elif total and bl / total > 0.02:
        print(f"BACKHAUL loss {bl/total*100:.1f}% > 2% — serial-contingency "
              f"trigger territory (docs/ARCHITECTURE.md §2).")
    else:
        print("links healthy. Record these numbers in the session log.")


if __name__ == "__main__":
    main()
