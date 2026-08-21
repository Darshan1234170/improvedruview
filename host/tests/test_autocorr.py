"""S5 — the autocorrelation estimator, against the Rust crate's own vectors.

Vectors transcribed from
C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/src/extract.rs
tests (autocorr_finds_breathing_freq, autocorr_finds_heart_freq) plus the
edge-leakage rejection the interior-local-max rule exists for.
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ruview.breathing import autocorr_dominant  # noqa: E402


def sine(freq_hz, fs, n):
    return np.sin(2 * np.pi * freq_hz * np.arange(n) / fs)


def test_finds_breathing_freq():
    # 0.25 Hz (15 BPM) breathing, sampled at 15 Hz for 20 s  (extract.rs)
    fs = 15.0
    s = sine(0.25, fs, int(fs * 20))
    hz, score = autocorr_dominant(s, fs, 0.1, 0.6)
    assert abs(hz - 0.25) < 0.05, hz
    assert score > 0.5, score


def test_finds_heart_freq():
    # 1.45 Hz (~87 BPM), sampled at 15 Hz  (extract.rs)
    fs = 15.0
    s = sine(1.45, fs, int(fs * 20))
    hz, _ = autocorr_dominant(s, fs, 0.8, 3.0)
    assert abs(hz * 60.0 - 87.0) < 12.0, hz * 60.0


def test_edge_leakage_rejected():
    # A rhythm BELOW the band (0.05 Hz drift) produces a monotonic in-band
    # autocorrelation slope: its largest in-band value sits at the lag
    # ceiling, i.e. the LOW-frequency band edge. The interior-local-max rule
    # must refuse to lock there ("heart-band leakage" finding, ADR-152).
    fs = 15.0
    s = sine(0.05, fs, int(fs * 40))
    hz, score = autocorr_dominant(s, fs, 0.1, 0.6)
    # Either no lock at all, or a genuine interior peak — never the band edge.
    if score > 0:
        lag = fs / hz if hz > 0 else 0
        edge_lag = np.ceil(fs / 0.1)
        assert lag < edge_lag - 1, (hz, score)


def test_noise_no_confident_lock():
    rng = np.random.default_rng(1)
    s = rng.standard_normal(600)
    hz, score = autocorr_dominant(s, 15.0, 0.1, 0.6)
    assert score < 0.5, (hz, score)


def test_empty_and_degenerate():
    assert autocorr_dominant([], 15.0, 0.1, 0.6) == (0.0, 0.0)
    assert autocorr_dominant([0.0] * 100, 15.0, 0.1, 0.6) == (0.0, 0.0)
    assert autocorr_dominant([1.0] * 8, 15.0, 0.1, 0.6) == (0.0, 0.0)
    assert autocorr_dominant([1.0] * 100, 15.0, 0.6, 0.1) == (0.0, 0.0)


if __name__ == "__main__":
    test_finds_breathing_freq()
    test_finds_heart_freq()
    test_edge_leakage_rejected()
    test_noise_no_confident_lock()
    test_empty_and_degenerate()
    print("test_autocorr: ALL PASS")
