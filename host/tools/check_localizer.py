#!/usr/bin/env python3
"""
Localizer accuracy check — ground truth, no hardware.

Sweeps a person across a grid of known positions, computes what each link
would observe from the Fresnel geometry, runs the tomographic estimator, and
reports the position error.

    python tools/check_localizer.py
    python tools/check_localizer.py --sweep-lambda
    python tools/check_localizer.py --nodes 8

Use it as a REGRESSION TEST: change anything in tomography.py and run this
before believing the change helped. It is also how you choose lambda_rti for
your own node layout, rather than copying a number out of a paper written for
a different geometry.

WHAT IT DOES NOT PROVE
----------------------
That the system works on real hardware. This uses the same forward model the
estimator inverts, so it validates the INVERSION and the GEOMETRY, not the
physics. Real CSI brings multipath, AGC steps, packet loss and non-human
motion. Never tune a threshold here and assume it transfers.
"""

import argparse
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ruview import tomography  # noqa: E402


def link_energies(person, illum, nodes, falloff=0.9, noise=0.05, rng=None):
    """
    Forward model: what each link sees when a body is at `person`.

    Sensitivity falls off with excess path length — the Fresnel geometry from
    docs/WHATS-DIFFERENT.md. A link only sees a body near its line of sight,
    and that is precisely why the PATTERN across links carries position.
    """
    rng = rng or np.random.default_rng(0)
    out = []
    for rx in nodes:
        d_tx = np.linalg.norm(person - illum)
        d_rx = np.linalg.norm(person - rx)
        d_dir = np.linalg.norm(rx - illum)
        excess = max(d_tx + d_rx - d_dir, 0.0)
        e = np.exp(-excess / falloff)
        out.append(max(0.0, e + noise * rng.standard_normal()))
    return np.array(out)


def evaluate(cfg, lam, falloff=0.9, noise=0.05, step=0.5, margin=0.6, seed=1):
    room = cfg["room"]
    illum = np.array(cfg["illuminator"]["pos"], float)
    nodes = [np.array(v["pos"], float) for k, v in cfg["nodes"].items()
             if not k.startswith("_") and isinstance(v, dict)]

    grid = tomography.Grid(room["width"], room["depth"],
                           cell=cfg.get("tomography", {}).get("cell", 0.4),
                           target_z=1.1)
    tomo = tomography.Tomography(grid, lambda_rti=lam)
    tomo.set_links([(f"L{i}", illum, rx) for i, rx in enumerate(nodes)])

    rng = np.random.default_rng(seed)
    errs, sharps = [], []

    xs = np.arange(margin, room["width"] - margin + 1e-9, step)
    ys = np.arange(margin, room["depth"] - margin + 1e-9, step)

    for x in xs:
        for y in ys:
            truth = np.array([x, y, 1.15])
            y_obs = link_energies(truth, illum, nodes, falloff, noise, rng)
            r = tomo.estimate(y_obs)
            if r["xy"] is None:
                errs.append(np.nan); continue
            errs.append(float(np.hypot(r["xy"][0] - x, r["xy"][1] - y)))
            sharps.append(r["sharp"])

    errs = np.array(errs, dtype=float)
    ok = ~np.isnan(errs)
    if not ok.any():
        return None
    e = errs[ok]
    return dict(n=int(ok.sum()), mean=float(e.mean()), median=float(np.median(e)),
                cep50=float(np.percentile(e, 50)), cep95=float(np.percentile(e, 95)),
                worst=float(e.max()), sharp=float(np.mean(sharps)) if sharps else 0.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(HERE), "config.json"))
    ap.add_argument("--sweep-lambda", action="store_true")
    ap.add_argument("--lam", type=float, default=None)
    ap.add_argument("--noise", type=float, default=0.05)
    ap.add_argument("--nodes", type=int, default=0,
                    help="synthesise N evenly spaced perimeter nodes instead of config")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)

    if args.nodes:
        w, d = cfg["room"]["width"], cfg["room"]["depth"]
        per = []
        heights = [0.8, 1.1, 1.6, 1.9]          # STAGGERED — see docs/SETUP.md
        for i in range(args.nodes):
            t = i / args.nodes
            # walk the perimeter
            if t < 0.25:   p = [w * (t / 0.25), 0.2]
            elif t < 0.5:  p = [w - 0.2, d * ((t - 0.25) / 0.25)]
            elif t < 0.75: p = [w * (1 - (t - 0.5) / 0.25), d - 0.2]
            else:          p = [0.2, d * (1 - (t - 0.75) / 0.25)]
            per.append({"name": f"S{i+1}", "pos": [round(max(0.2, min(w - 0.2, p[0])), 2),
                                                   round(max(0.2, min(d - 0.2, p[1])), 2),
                                                   heights[i % len(heights)]],
                        "type": "csi"})
        cfg["nodes"] = {str(i + 1): n for i, n in enumerate(per)}

    n_nodes = len([k for k in cfg["nodes"] if not k.startswith("_")])

    print()
    print("=" * 66)
    print("  Localizer accuracy check")
    print("=" * 66)
    print(f"  room     : {cfg['room']['width']} x {cfg['room']['depth']} m")
    print(f"  nodes    : {n_nodes}   (1 illuminator -> {n_nodes} links)")
    print(f"  noise    : {args.noise}")
    print("=" * 66)

    if args.sweep_lambda:
        print(f"\n  {'lambda':>8}  {'median':>8}  {'CEP95':>8}  {'worst':>8}  {'sharp':>7}")
        print("  " + "-" * 50)
        best, best_lam = None, None
        for lam in [0.15, 0.25, 0.4, 0.6, 0.8, 1.0, 1.3, 1.6, 2.0, 2.5]:
            r = evaluate(cfg, lam, noise=args.noise)
            if r is None:
                print(f"  {lam:8.2f}  {'-- no estimate --':>34}")
                continue
            mark = ""
            if best is None or r["median"] < best:
                best, best_lam, mark = r["median"], lam, "  <-- best"
            print(f"  {lam:8.2f}  {r['median']:8.2f}  {r['cep95']:8.2f}  "
                  f"{r['worst']:8.2f}  {r['sharp']:7.3f}{mark}")
        print("  " + "-" * 50)
        print(f"\n  Recommended  \"lambda_rti\": {best_lam}   (median error {best:.2f} m)")
        print("\n  NOTE: Wilson & Patwari's 0.2-0.3 m applies to their HARD ellipse")
        print("  indicator with a dense node mesh. This estimator uses a SOFT")
        print("  exponential weight with few links, where too tight a lambda makes")
        print("  every weight vanish and the matched filter has nothing to match.")
        print()
        return

    lam = args.lam if args.lam is not None else cfg.get("tomography", {}).get("lambda_rti", 0.9)
    r = evaluate(cfg, lam, noise=args.noise)
    if r is None:
        print("\n  no estimate produced — check node positions in config.json\n")
        return

    print(f"\n  lambda_rti     : {lam}")
    print(f"  test positions : {r['n']}")
    print()
    print(f"  mean error     : {r['mean']:.2f} m")
    print(f"  median (CEP50) : {r['median']:.2f} m")
    print(f"  CEP95          : {r['cep95']:.2f} m")
    print(f"  worst case     : {r['worst']:.2f} m")
    print(f"  mean sharpness : {r['sharp']:.3f}")
    print()

    if r["median"] < 0.6:
        print("  GOOD for this class of system.")
    elif r["median"] < 1.2:
        print("  ACCEPTABLE — in line with published RTI (0.45-0.91 m).")
    else:
        print("  POOR. Add nodes, or run --sweep-lambda to retune.")
    print("""
  Reference points from the literature:
    Wilson & Patwari, through-wall RTI    ~0.91 m   (34 nodes)
    Nannuru/Coates/Patwari, multi-target  ~0.45 m   (2 targets)
""")


if __name__ == "__main__":
    main()
