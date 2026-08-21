"""S4 — breathing detector behaviour, semantics from breathing.rs's 17 tests:
synthetic rate recovered, empty room never locks, ghost jumps reset history,
corroboration works across links.
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ruview.breathing import BreathingEstimator, MotionGate, VitalsBank  # noqa: E402


def csi_frames(bpm, fs, seconds, n_sub=52, mod_amp=3.0, noise=0.5, seed=0,
               mod_subs=12):
    """Synthetic CSI amplitude frames: baseline profile + breathing
    modulation on a subset of subcarriers + noise."""
    rng = np.random.default_rng(seed)
    base = 40 + 6 * rng.standard_normal(n_sub)
    idx = rng.choice(n_sub, mod_subs, replace=False)
    n = int(fs * seconds)
    out = []
    for i in range(n):
        t = i / fs
        a = base + noise * rng.standard_normal(n_sub)
        a[idx] += mod_amp * np.sin(2 * np.pi * (bpm / 60.0) * t)
        out.append(a.astype(np.float64))
    return out


def test_recovers_15_bpm():
    fs = 20.0
    est = BreathingEstimator(fs=fs, window_s=30.0)
    for a in csi_frames(15.0, fs, 45.0):
        est.push(a)
    bpm, conf, used = est.estimate()
    assert abs(bpm - 15.0) <= 1.0, bpm
    assert conf > 0.2, conf
    assert used > 0
    # the autocorrelation cross-check should agree
    assert abs(est.acf_bpm - 15.0) <= 3.0, est.acf_bpm


def test_recovers_unseen_rate_10bpm():
    fs = 20.0
    est = BreathingEstimator(fs=fs, window_s=30.0)
    for a in csi_frames(10.0, fs, 45.0, seed=3):
        est.push(a)
    bpm, conf, _ = est.estimate()
    assert abs(bpm - 10.0) <= 1.0, bpm


def test_empty_room_never_locks():
    fs = 20.0
    est = BreathingEstimator(fs=fs, window_s=30.0)
    rng = np.random.default_rng(7)
    for _ in range(int(fs * 45)):
        est.push(40 + 0.8 * rng.standard_normal(52))
    bpm, conf, _ = est.estimate()
    # no periodicity -> no confident lock (ghost-lock regression, issue #1422)
    assert conf < 0.15, (bpm, conf)


def test_reset_clears_history():
    fs = 20.0
    est = BreathingEstimator(fs=fs, window_s=30.0)
    for a in csi_frames(15.0, fs, 40.0):
        est.push(a)
    est.estimate()
    est.reset()
    bpm, conf, _ = est.estimate()
    assert bpm == 0.0 and conf == 0.0


class _Fake:
    """Stand-in estimator for bank-level logic tests."""
    def __init__(self, bpm, conf, acf_bpm=None, acf_score=0.6):
        self.bpm, self.confidence = bpm, conf
        self.acf_bpm = bpm if acf_bpm is None else acf_bpm
        self.acf_score = acf_score
        self.waveform = np.zeros(4)
        self.did_reset = False

    def estimate(self):
        return self.bpm, self.confidence, 5

    def reset(self):
        self.did_reset = True
        self.bpm, self.confidence = 0.0, 0.0


def bank(**est):
    b = VitalsBank(refresh_s=0.0)
    b._est = dict(est)
    return b


def test_two_links_agree_locked():
    b = bank(l1=_Fake(15.2, 0.8), l2=_Fake(14.6, 0.6))
    r = b.best()
    assert r["status"] == "locked", r
    assert abs(r["bpm"] - 15.0) < 0.5
    assert r["confidence"] >= 0.6


def test_solo_link_capped():
    b = bank(l1=_Fake(15.0, 0.95))
    r = b.best()
    assert r["status"] == "uncorroborated"
    assert r["confidence"] <= VitalsBank.SOLO_CONF_CAP


def test_disputed_links_collapse_confidence():
    b = bank(l1=_Fake(15.0, 0.9), l2=_Fake(24.0, 0.8))
    r = b.best()
    assert r["status"] == "disputed"
    assert r["confidence"] <= 0.10


def test_xcheck_disagreement_downgrades():
    # links agree with each other, but the lag-domain estimator disagrees
    b = bank(l1=_Fake(15.0, 0.9, acf_bpm=25.0), l2=_Fake(15.3, 0.8))
    r = b.best()
    assert r["status"] == "spectral-only"
    assert r["confidence"] < 0.9


def test_ghost_jump_resets():
    b = bank(l1=_Fake(15.0, 0.9), l2=_Fake(15.2, 0.8))
    r1 = b.best()
    assert r1["status"] == "locked"
    # the window suddenly claims 28 BPM at high confidence: reset, not report
    b._est = dict(l1=_Fake(28.0, 0.9), l2=_Fake(28.2, 0.8))
    r2 = b.best()
    assert r2["status"] == "reset-jump"
    assert r2["bpm"] == 0.0
    assert b.resets == 1


def test_motion_gate_quiet_time():
    g = MotionGate(quiet_s=10.0, micro_gate=6.0, close_s=0.5)
    t = 1000.0
    assert g.update(0.5, False, now=t) is True          # starts suspended
    assert g.update(0.5, False, now=t + 5) is True      # still in quiet wait
    assert g.update(0.5, False, now=t + 10.5) is False  # quiet long enough
    # a single spike does NOT close the gate (closure wipes the window)
    assert g.update(8.0, False, now=t + 11.0) is False
    assert g.update(0.5, False, now=t + 11.1) is False
    assert g.closed_events == 0
    # sustained motion DOES close it
    assert g.update(8.0, False, now=t + 12.0) is False  # clock starts
    assert g.update(8.0, False, now=t + 12.6) is True   # >= close_s -> closed
    assert g.closed_events == 1
    # reopens only after quiet_s of continuous quiet
    assert g.update(0.5, False, now=t + 13.0) is True
    assert g.update(0.5, False, now=t + 22.0) is True
    assert g.update(0.5, False, now=t + 23.5) is False
    # sustained tracker motion closes it too
    assert g.update(0.5, True, now=t + 24.0) is False
    assert g.update(0.5, True, now=t + 24.6) is True
    assert g.closed_events == 2


if __name__ == "__main__":
    test_recovers_15_bpm()
    test_recovers_unseen_rate_10bpm()
    test_empty_room_never_locks()
    test_reset_clears_history()
    test_two_links_agree_locked()
    test_solo_link_capped()
    test_disputed_links_collapse_confidence()
    test_xcheck_disagreement_downgrades()
    test_ghost_jump_resets()
    test_motion_gate_quiet_time()
    print("test_breathing: ALL PASS")
