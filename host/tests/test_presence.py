"""S2-class synthetic gate for both presence channels.

WiDetect (motion channel): iid noise must sit below the analytic threshold;
correlated fluctuation must trip it; confidence must reach exactly 0.0 in an
empty room.

Static channel: a mean-shifted amplitude profile against a stored empty-room
baseline must read present even with EMPTY-level variance (the motionless-
person case, specialist.rs `presence_detects_motionless_person_via_mean_shift`).
"""

import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ruview import detect  # noqa: E402
from ruview.staticpresence import LinkBaseline, StaticPresence  # noqa: E402


def test_widetect_empty_below_threshold():
    rng = np.random.default_rng(2)
    det = detect.WiDetect(window=128, pfa=1e-3)
    for _ in range(400):
        csi = 40 * (1 + 0.03 * rng.standard_normal(52))    # iid noise
        det.update(csi.astype(np.complex128))
    assert det.warmed_up
    assert det.psi < det.eta, (det.psi, det.eta)
    assert det.present is False


def test_widetect_motion_trips():
    # NOTE: a fluctuation COMMON to all subcarriers is cancelled by the
    # detector's unit-mean-power normalisation — that is its AGC immunity
    # working as designed (first version of this test fell into exactly that
    # trap). Real motion is frequency-selective: different subcarriers fade
    # differently as the body moves, so the SHAPE of the profile changes.
    rng = np.random.default_rng(3)
    det = detect.WiDetect(window=128, pfa=1e-3)
    phases = rng.uniform(0, 2 * np.pi, 52)
    depth = np.zeros(52)
    depth[rng.choice(52, 20, replace=False)] = 0.35
    for i in range(400):
        t = i / 100.0
        shape = 1 + depth * np.sin(2 * np.pi * 1.0 * t + phases)
        csi = 40 * shape * (1 + 0.03 * rng.standard_normal(52))
        det.update(csi.astype(np.complex128))
    assert det.psi > det.eta, (det.psi, det.eta)
    assert det.present is True


def test_confidence_reaches_zero_when_empty():
    rng = np.random.default_rng(4)
    det = detect.WiDetect(window=128, pfa=1e-3)
    for _ in range(600):
        det.update(40 * (1 + 0.03 * rng.standard_normal(52)))
        det.confidence()
    assert det.confidence() == 0.0


def _profile(rng, n=52):
    return 40 + 6 * rng.standard_normal(n)


def test_static_presence_mean_shift():
    rng = np.random.default_rng(5)
    base_profile = _profile(rng)

    # build + save a baseline from 'empty room' frames
    lb = LinkBaseline()
    for _ in range(400):
        lb.add(base_profile + 0.5 * rng.standard_normal(52))
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "baseline.npz")
        StaticPresence.save(path, {"aabbcc_1": lb})

        sp = StaticPresence(baseline_path=path, z_gate=1.5)
        assert sp.enabled

        # same profile again -> absent
        for _ in range(80):
            sp.update("aa:bb:cc>1", base_profile + 0.5 * rng.standard_normal(52))
        z_empty = sp.zmax()
        assert z_empty is not None and z_empty < 1.5, z_empty
        assert sp.present() is False

        # motionless person: EMPTY-level variance, mean profile shifted on a
        # subset of subcarriers (body absorbs/scatters some tones)
        shifted = base_profile.copy()
        shifted[10:26] *= 0.75
        for _ in range(120):
            sp.update("aa:bb:cc>1", shifted + 0.5 * rng.standard_normal(52))
        z_person = sp.zmax()
        assert z_person is not None and z_person >= 1.5, z_person
        assert sp.present() is True


def test_static_presence_disabled_without_baseline():
    sp = StaticPresence(baseline_path="does_not_exist.npz")
    assert sp.enabled is False
    assert sp.present() is None            # it says 'no opinion', never guesses


if __name__ == "__main__":
    test_widetect_empty_below_threshold()
    test_widetect_motion_trips()
    test_confidence_reaches_zero_when_empty()
    test_static_presence_mean_shift()
    test_static_presence_disabled_without_baseline()
    print("test_presence: ALL PASS")
