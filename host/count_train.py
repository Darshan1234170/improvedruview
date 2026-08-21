#!/usr/bin/env python3
"""
Train the occupancy-count classifier from labelled recordings.

    python count_train.py data/sessions/*.jsonl
    python count_train.py --out data/count_model.joblib data/sessions/*.jsonl

RECORDING PROTOCOL (docs/TESTPLAN.md section 5, Session C)
----------------------------------------------------------
Each recording is one run of the host with --record, made while the room held
a KNOWN, constant number of people. The truth label and the session identity
live in the FILENAME:

    <room>_<session>_<anything>_p<COUNT>.jsonl

    devroom_s1_mon_p0.jsonl      empty room, session s1
    devroom_s1_mon_p1.jsonl      one person, session s1
    devroom_s2_tue_p2.jsonl      two people, session s2 (a different day!)

>= 3 sessions per class, on different days. Counts above 3 are collapsed to
the "3+" class automatically.

EVALUATION HYGIENE — WHY THIS SCRIPT REFUSES SHUFFLED SPLITS
------------------------------------------------------------
Adjacent 2 s windows from the same recording are nearly identical; scatter
them across train and test and the classifier memorises the session, not the
occupancy. Published measurement: random window splits inflate WiFi-CSI F1 by
~32% (doi 10.3390/s24248201). This script therefore evaluates ONLY with
GroupKFold grouped by session id, and needs >= 2 distinct sessions to run at
all. The printed confusion matrix is the number you may quote.
"""

import argparse
import json
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ruview import features as feat_mod  # noqa: E402
from ruview.features import FeatureExtractor  # noqa: E402

FNAME_RE = re.compile(r"(?P<room>[^_]+)_(?P<session>[^_]+)_.*p(?P<count>\d+)",
                      re.IGNORECASE)


def windows_from_recording(path, node_ids, tick_s=1.0):
    """Replay one .jsonl recording through the FeatureExtractor and yield a
    feature vector every tick_s of recorded time."""
    fx = FeatureExtractor(node_ids)
    link_rate = {}
    last_t = {}
    out = []
    next_tick = None

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("type") != 0 or "re" not in r:
                continue
            t = float(r["t"])
            node = int(r["node"])
            csi = np.array(r["re"], dtype=np.float64) + \
                1j * np.array(r["im"], dtype=np.float64)

            lt = last_t.get(node)
            if lt is not None and 0.0005 < t - lt < 1.0:
                old = link_rate.get(node)
                dt = t - lt
                link_rate[node] = (1.0 / dt if old is None
                                   else old + 0.02 * (1.0 / dt - old))
            last_t[node] = t

            fx.push(node, t, csi, r.get("rssi", -60), micro=0.0)

            if next_tick is None:
                next_tick = t + 4.0            # warm-up
            elif t >= next_tick:
                next_tick = t + tick_s
                v = fx.vector(t, link_rate)
                if v is not None:
                    out.append(v)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("recordings", nargs="+")
    ap.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data",
        "count_model.joblib"))
    ap.add_argument("--config", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "config.json"))
    args = ap.parse_args()

    from sklearn.ensemble import RandomForestClassifier
    from sklearn.model_selection import GroupKFold
    from sklearn.metrics import confusion_matrix, f1_score
    import joblib

    with open(args.config, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    node_ids = [int(k) for k, v in cfg["nodes"].items()
                if isinstance(v, dict) and v.get("type") == "csi"]
    room_id = cfg.get("room_id", "room")

    X, y, groups = [], [], []
    rooms = set()
    for path in args.recordings:
        m = FNAME_RE.search(os.path.basename(path))
        if not m:
            print(f"  ! skipping {path}: name must match "
                  f"<room>_<session>_..._p<count>.jsonl")
            continue
        label = min(int(m.group("count")), 3)
        session = m.group("session")
        rooms.add(m.group("room"))
        vecs = windows_from_recording(path, node_ids)
        print(f"  {os.path.basename(path)}: {len(vecs)} windows, "
              f"label {label}, session {session}")
        X += vecs
        y += [label] * len(vecs)
        groups += [session] * len(vecs)

    if not X:
        sys.exit("no usable recordings")
    X = np.stack(X)
    y = np.array(y)
    groups = np.array(groups)

    n_sessions = len(set(groups))
    if n_sessions < 2:
        sys.exit("REFUSED: need >= 2 distinct sessions for a grouped split. "
                 "A shuffled split would inflate F1 by ~32% and the number "
                 "would be fiction. Record another session (another day).")

    print(f"\n{X.shape[0]} windows, {X.shape[1]} features, "
          f"{n_sessions} sessions, classes {sorted(set(y))}")

    def make_model():
        return RandomForestClassifier(n_estimators=200,
                                      class_weight="balanced",
                                      random_state=7, n_jobs=-1)

    gkf = GroupKFold(n_splits=min(n_sessions, 5))
    y_true, y_pred = [], []
    for tr, te in gkf.split(X, y, groups):
        m = make_model().fit(X[tr], y[tr])
        y_true += list(y[te])
        y_pred += list(m.predict(X[te]))

    labels = sorted(set(y))
    print("\nSession-grouped cross-validation (the quotable number):")
    print(f"  macro F1 : {f1_score(y_true, y_pred, average='macro'):.3f}")
    print("  confusion matrix (rows = truth, cols = predicted):")
    cm = confusion_matrix(y_true, y_pred, labels=labels)
    print("        " + "  ".join(f"{l:>4}" for l in labels))
    for l, row in zip(labels, cm):
        print(f"   {l:>4} " + "  ".join(f"{v:>4}" for v in row))

    final = make_model().fit(X, y)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    joblib.dump({"model": final, "room_id": room_id,
                 "feature_names": feat_mod.FEATURE_NAMES,
                 "classes": labels}, args.out)
    print(f"\nmodel -> {args.out}  (room_id '{room_id}')")
    print("Reminder: this model is valid for THIS room and THIS furniture "
          "layout. Moving the rig means retraining (docs/TESTPLAN.md §6).")


if __name__ == "__main__":
    main()
