"""
Static-presence channel — the mean-shift detector WiDetect cannot be.

WiDetect measures MOTION (lag-1 autocorrelation of power). A perfectly still
person eventually fades from it: once they stop moving, psi decays toward the
empty-room distribution and only breathing micro-motion keeps it up — which
per-position Fresnel blind spots can null out.

A motionless body still changes the STATIC channel: it absorbs and scatters,
shifting the per-subcarrier amplitude profile away from the empty-room
baseline. That shift persists as long as the body does, motion or not.

This is a Python port of the dual-channel idea in
C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/src/specialist.rs
(PresenceSpecialist: variance channel + mean channel; its unit test
`presence_detects_motionless_person_via_mean_shift` is the executable spec):
a window matching the empty baseline on BOTH channels reads absent; a
motionless person trips the mean channel alone.

    z(k) = |mean_now(k) - mean_empty(k)| / std_empty(k)
    Z    = mean over subcarriers of z(k)

Fusion with WiDetect is OR (multistatic.rs presence rule): either channel
asserting is presence.

The baseline comes from tools/baseline_capture.py — a 5-minute empty-room
recording, saved per link to data/baseline_<name>.npz. Without a baseline
this channel is DISABLED and says so; it never guesses. Baselines age:
recapture after ANY furniture/antenna/door change (ADR-151 STALE-by-design).
"""

import os
import time

import numpy as np

DEFAULT_Z = 1.5        # ADR-151 quality gate: min_presence_z


class LinkBaseline:
    """Empty-room amplitude statistics for one link (Welford, per subcarrier)."""

    def __init__(self):
        self.n = 0
        self.mean = None
        self._m2 = None

    def add(self, csi):
        a = np.abs(np.asarray(csi)).astype(np.float64)
        if a.size == 0:
            return
        m = a.mean()
        if m <= 0:
            return
        a = a / m                                # AGC-invariant profile shape
        if self.mean is None or self.mean.shape != a.shape:
            self.n, self.mean, self._m2 = 1, a.copy(), np.zeros_like(a)
            return
        self.n += 1
        d = a - self.mean
        self.mean += d / self.n
        self._m2 += d * (a - self.mean)

    @property
    def std(self):
        if self.mean is None or self.n < 2:
            return None
        return np.sqrt(np.maximum(self._m2 / (self.n - 1), 1e-12))


class StaticPresence:
    """
    Per-link mean-shift z against a stored empty-room baseline.

    update() ingests frames continuously into a short rolling profile;
    z(link) compares that profile to the baseline. zmax() is the fused
    statistic the caller compares against `z_gate`.
    """

    def __init__(self, baseline_path=None, z_gate=DEFAULT_Z, window=64):
        self.z_gate = float(z_gate)
        self.window = int(window)
        self._base = {}          # link -> (mean, std)
        self._prof = {}          # link -> rolling profile accumulator
        self._nprof = {}
        self.enabled = False
        self.baseline_path = baseline_path
        self.baseline_age_s = None
        if baseline_path:
            self.load(baseline_path)

    # -- baseline persistence ----------------------------------------------

    def load(self, path):
        if not os.path.isfile(path):
            self.enabled = False
            return False
        d = np.load(path, allow_pickle=False)
        links = [k[5:] for k in d.files if k.startswith("mean_")]
        self._base = {}
        for lk in links:
            self._base[lk] = (d["mean_" + lk], d["std_" + lk])
        self.enabled = bool(self._base)
        try:
            self.baseline_age_s = time.time() - float(d["captured_at"])
        except KeyError:
            self.baseline_age_s = None
        return self.enabled

    @staticmethod
    def save(path, baselines, captured_at=None):
        """baselines: dict link -> LinkBaseline (from tools/baseline_capture)."""
        out = {"captured_at": np.float64(captured_at or time.time())}
        for lk, b in baselines.items():
            if b.mean is None or b.std is None:
                continue
            safe = lk.replace(":", "").replace(">", "_")
            out["mean_" + safe] = b.mean
            out["std_" + safe] = np.maximum(b.std, 1e-4)
        np.savez(path, **out)
        return [k[5:] for k in out if k.startswith("mean_")]

    @staticmethod
    def link_key(link):
        return link.replace(":", "").replace(">", "_")

    # -- live ----------------------------------------------------------------

    def update(self, link, csi):
        if not self.enabled:
            return
        a = np.abs(np.asarray(csi)).astype(np.float64)
        if a.size == 0:
            return
        m = a.mean()
        if m <= 0:
            return
        a = a / m
        key = self.link_key(link)
        acc = self._prof.get(key)
        if acc is None or acc.shape != a.shape:
            self._prof[key] = a.copy()
            self._nprof[key] = 1
        else:
            # EMA over ~window frames: cheap, and the channel is slow anyway
            alpha = 1.0 / self.window
            self._prof[key] = (1 - alpha) * acc + alpha * a
            self._nprof[key] = min(self._nprof[key] + 1, self.window)

    def z(self, link):
        """Mean-shift z for one link, or None if not computable."""
        key = self.link_key(link)
        base = self._base.get(key)
        prof = self._prof.get(key)
        if base is None or prof is None or self._nprof.get(key, 0) < 16:
            return None
        mean, std = base
        if prof.shape != mean.shape:
            return None
        return float(np.mean(np.abs(prof - mean) / std))

    def zmax(self):
        """Largest per-link z (None when the channel has nothing to say)."""
        zs = [z for z in (self.z(self._unkey(k)) for k in self._prof)
              if z is not None]
        return max(zs) if zs else None

    def _unkey(self, key):
        # z() re-keys anyway; pass the key through unchanged.
        return key

    def present(self):
        """OR-channel verdict: True / False / None (disabled or warming)."""
        z = self.zmax()
        if z is None:
            return None
        return z >= self.z_gate
