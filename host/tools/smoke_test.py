#!/usr/bin/env python3
"""
End-to-end smoke test, no hardware: run.py + simulate.py over live UDP.

    python tools/smoke_test.py                 # ~2 min, two phases
    python tools/smoke_test.py --seconds 90

Phase 1  'still' scenario  : presence must fire, breathing must approach the
                             simulated 15 BPM (30-60 s latency is expected —
                             docs/REDTEAM.md item 18).
Phase 2  'empty' scenario  : presence must clear and confidence decay; zero
                             breathing locks (ghost-lock regression).

This drives the REAL pipeline through the REAL UDP socket path — it is the
S2 gate from docs/TESTPLAN.md as a single command. Exit code 0 = pass.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HOST_DIR = os.path.dirname(HERE)


def snapshot(port):
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/state", timeout=2) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def run_phase(scenario, seconds, port, checks, bpm=15.0):
    print(f"\n--- phase '{scenario}' ({seconds:.0f} s) ---")
    sim = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "simulate.py"),
         "--scenario", scenario, "--bpm", str(bpm)],
        cwd=HOST_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    seen = []
    try:
        t_end = time.time() + seconds
        while time.time() < t_end:
            time.sleep(2.0)
            s = snapshot(port)
            if s:
                seen.append(s)
                br = s.get("breathing", {})
                print(f"  t-{t_end - time.time():5.0f}s  presence="
                      f"{'YES' if s.get('presence') else ' no'} "
                      f"conf={s.get('confidence', 0):.2f}  "
                      f"count={s.get('count_label')}  "
                      f"bpm={br.get('bpm', 0):5.1f} ({br.get('status', '')})  "
                      f"pos={s.get('position')}  zone={s.get('zone')}")
    finally:
        sim.terminate()
    return checks(seen)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=110.0)
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()

    # Host stdout goes to a FILE, never a pipe we don't drain: an undrained
    # pipe fills after ~50-100 s of status prints and print() then BLOCKS the
    # host's main loop mid-run — found the hard way (frozen state for 50 s).
    log_path = os.path.join(HOST_DIR, "data", "smoke_host.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log_f = open(log_path, "w", encoding="utf-8")
    host = subprocess.Popen(
        [sys.executable, os.path.join(HOST_DIR, "run.py")],
        cwd=HOST_DIR, stdout=log_f, stderr=subprocess.STDOUT, text=True)
    time.sleep(3.0)
    if host.poll() is not None:
        log_f.close()
        with open(log_path, encoding="utf-8") as fh:
            print(fh.read())
        sys.exit("run.py died on startup")

    failures = []
    try:
        # ---- phase 1: person enters, then sits still at 15 BPM ----------
        # Cold-starting on an ALREADY-still person is the documented hard
        # case (still-person fade, arXiv 2002.05770): without an empty-room
        # baseline the static channel is dark and motion never happened.
        # People enter rooms; the entry trips presence and the latch +
        # breathing lock hold it. That is the case acceptance tests use.
        def check_enterstill(seen):
            errs = []
            if not seen:
                return ["no state snapshots at all — is :8080 free?"]
            if not any(s.get("presence") for s in seen):
                errs.append("presence never fired on entry")
            n_hold = sum(1 for s in seen[3:] if s.get("presence"))
            if n_hold < 0.7 * max(len(seen) - 3, 1):
                errs.append(f"presence held only {n_hold}/{len(seen) - 3} "
                            f"snapshots through the still period")
            tail = seen[len(seen) // 2:]
            bpms = [s.get("breathing", {}).get("bpm", 0) for s in tail
                    if s.get("breathing", {}).get("confidence", 0) > 0.1]
            if not bpms:
                errs.append("no breathing estimate with confidence > 0.1 "
                            "(30-60 s latency is normal — try --seconds 120)")
            elif not any(abs(b - 15.0) <= 2.0 for b in bpms):
                errs.append(f"breathing estimates {sorted(set(bpms))} never "
                            f"near 15 BPM")
            if not any(s.get("position") for s in seen):
                errs.append("no position fix from 3 links")
            return errs

        failures += run_phase("enterstill", args.seconds, args.port,
                              check_enterstill)

        # ---- phase 2: empty room ----------------------------------------
        # The simulator handover itself is a motion event, and the latch
        # legitimately holds up to exit_hold_s after it — so judge the END
        # of the phase, and ghost locks only after the latch window.
        def check_empty(seen):
            errs = []
            if not seen:
                return ["no snapshots in empty phase"]
            last = seen[-5:]
            if any(s.get("presence") for s in last):
                errs.append("presence stuck ON at the end of the empty phase")
            if min(s.get("confidence", 1) for s in last) > 0.05:
                errs.append("confidence never decayed")
            locks = [s for s in seen[len(seen) // 2:]
                     if s.get("breathing", {}).get("confidence", 0) > 0.1
                     and s.get("breathing", {}).get("bpm", 0) > 0]
            if locks:
                errs.append(f"GHOST LOCK: {len(locks)} breathing locks in an "
                            f"empty room")
            return errs

        failures += run_phase("empty", max(args.seconds * 0.6, 60),
                              args.port, check_empty)
    finally:
        host.terminate()
        log_f.close()

    print("\n" + "=" * 50)
    if failures:
        for f in failures:
            print(f"  FAIL: {f}")
        print(f"\n  host log tail ({log_path}):")
        with open(log_path, encoding="utf-8") as fh:
            for line in fh.readlines()[-25:]:
                print("   |", line.rstrip())
        sys.exit(1)
    print("  SMOKE TEST PASS")


if __name__ == "__main__":
    main()
