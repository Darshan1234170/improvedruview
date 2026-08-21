"""S8 — the fs-mismatch trap, made executable.

The autocorrelation lag->Hz conversion and the Welch bin scale are both
linear in the sample rate the estimator BELIEVES it has. Feed 15 Hz data
labelled as 20 Hz and the reported BPM comes out high by exactly 20/15.

This is why run.py threads the MEASURED per-link rate into every estimator
and why quoting a configured rate is banned (docs/TESTPLAN.md global rule).
This test pins the failure mode so nobody 'simplifies' the plumbing away.
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ruview.breathing import BreathingEstimator  # noqa: E402
from test_breathing import csi_frames  # noqa: E402


def test_wrong_fs_scales_bpm():
    true_fs = 15.0
    lied_fs = 20.0
    frames = csi_frames(15.0, true_fs, 60.0, seed=5)   # truth: 15 BPM @ 15 Hz

    honest = BreathingEstimator(fs=true_fs, window_s=30.0)
    for a in frames:
        honest.push(a)
    bpm_honest, conf_h, _ = honest.estimate()

    lied = BreathingEstimator(fs=lied_fs, window_s=30.0)
    for a in frames:
        lied.push(a)
    bpm_lied, conf_l, _ = lied.estimate()

    assert abs(bpm_honest - 15.0) <= 1.0, bpm_honest
    expected_wrong = 15.0 * (lied_fs / true_fs)        # 20 BPM
    assert abs(bpm_lied - expected_wrong) <= 1.5, bpm_lied
    # and the estimator has no way to notice — confidence stays high, which
    # is exactly why the plumbing, not the estimator, must carry measured fs
    assert conf_l > 0.1


if __name__ == "__main__":
    test_wrong_fs_scales_bpm()
    print("test_fs_trap: ALL PASS")
