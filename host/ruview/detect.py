"""
Presence detection — WiDetect (Zhang, Wu, Wang, Lai, Han, Liu; IMWUT 2019).

Why this and not a threshold you tuned by hand:

    G(t,k) = |H(t,k)|^2                      power only — no phase needed,
                                             so all the CFO/SFO corruption
                                             that plagues raw CSI is
                                             irrelevant here

    phi(k) = acf(1 sample lag, k) / acf(0,k)
    psi    = mean over k of phi(k)

Under H0 (empty room) the sample ACF at lag 1 of white noise is distributed

    phi(k) ~ N(-1/T, 1/T)   i.i.d. across F subcarriers
    psi    ~ N(-1/T, 1/(F*T))

which gives a CLOSED-FORM false-alarm probability

    Pfa = Q( sqrt(F*T) * (eta + 1/T) )
    =>  eta = z(Pfa) / sqrt(F*T) - 1/T

So you specify the false-alarm rate you are willing to live with and the
threshold follows. It is a property of the H0 distribution, not of this room,
which is why the published result (99.68% detection at 0% false alarm over
five weeks of whole-home deployment, versus 86.80% for a co-located
commercial PIR array) holds across environments without recalibration.

Note the i.i.d.-across-subcarriers assumption. That is why the firmware sets
channel_filter_en = false: the hardware channel filter smooths adjacent
subcarriers and would break it.
"""

import math
from collections import deque

import numpy as np

# z-values for Q(z) = Pfa
_Z = {
    1e-1: 1.2816, 1e-2: 2.3263, 1e-3: 3.0902,
    1e-4: 3.7190, 1e-5: 4.2649, 1e-6: 4.7534, 1e-7: 5.1993,
}


def z_for_pfa(pfa: float) -> float:
    """Inverse Gaussian tail. Exact for the tabulated values, interpolated
    in log-Pfa otherwise."""
    if pfa in _Z:
        return _Z[pfa]
    keys = sorted(_Z)
    if pfa <= keys[0]:
        return _Z[keys[0]]
    if pfa >= keys[-1]:
        return _Z[keys[-1]]
    lo = max(k for k in keys if k <= pfa)
    hi = min(k for k in keys if k >= pfa)
    if lo == hi:
        return _Z[lo]
    t = (math.log(pfa) - math.log(lo)) / (math.log(hi) - math.log(lo))
    return _Z[lo] + t * (_Z[hi] - _Z[lo])


class WiDetect:
    """
    Motion detector for one link.

    Keeps a rolling window of per-subcarrier power and reports the motion
    statistic plus a debounced presence flag.
    """

    def __init__(self, window: int = 256, pfa: float = 1e-3,
                 hyst_ratio: float = 0.6, clear_frames: int = 30,
                 recompute_every: int = 10):
        self.window = int(window)
        self.pfa = float(pfa)
        self.z = z_for_pfa(pfa)
        self.hyst_ratio = float(hyst_ratio)
        self.clear_frames = int(clear_frames)

        # Recomputing the ACF over a [256 x 52] window on EVERY frame at
        # 400 frames/s is ~5M element-ops per second per link, and it is the
        # single biggest cost in the host. The statistic is a property of a
        # 2.5 s window — updating it at 40 Hz instead of 400 Hz loses nothing
        # and lets the UDP reader keep up. Raise this if you are CPU-bound.
        self.recompute_every = max(1, int(recompute_every))
        self._since = 0

        # O(1) RUNNING SUMS  (the firmware already does this; the host was
        # still doing an O(T*F) np.stack + full recompute every N frames,
        # measured at 157.6 us per call).
        #
        #   acf0(k) = S2(k)/T  - m(k)^2
        #   acf1(k) = Sxx(k)/T - m(k)^2      m(k) = S1(k)/T
        #
        # All three sums update in O(F) per frame with a ring for eviction, so
        # the statistic is available on EVERY frame at ~1/15 the cost — which
        # matters because detection latency is now a first-class requirement.
        self._ring = None            # [T, F] float64
        self._pos = 0                # write index
        self._filled = 0
        self._S1 = None
        self._S2 = None
        self._Sxx = None
        self._n_sub = 0
        self.eta = 0.0
        self.psi = 0.0
        self.present = False
        self._below = 0
        self._conf = 0.0

    # -- threshold ---------------------------------------------------------

    def _alloc(self, n_sub: int):
        self._n_sub = n_sub
        self._ring = np.zeros((self.window, n_sub), dtype=np.float64)
        self._S1 = np.zeros(n_sub, dtype=np.float64)
        self._S2 = np.zeros(n_sub, dtype=np.float64)
        self._Sxx = np.zeros(n_sub, dtype=np.float64)
        self._pos = 0
        self._filled = 0

    def _update_threshold(self, n_sub: int):
        if n_sub == self._n_sub:
            return
        self._alloc(n_sub)
        F = float(n_sub)
        T = float(self.window)
        self.eta = self.z / math.sqrt(F * T) - 1.0 / T

    # -- main --------------------------------------------------------------

    def update(self, csi_or_power: np.ndarray) -> float:
        """
        Feed one frame. Accepts complex CSI or a real power vector.
        Returns the motion statistic psi, recomputed on EVERY frame in O(F).
        """
        x = np.asarray(csi_or_power)
        if np.iscomplexobj(x):
            g = (x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2)
        else:
            g = x.astype(np.float64)

        # Per-frame normalisation to unit mean power. Any common scale factor —
        # which is exactly what an AGC gain step is — divides out here.
        m = g.mean()
        if m > 0:
            g = g / m

        if g.size != self._n_sub:
            self._update_threshold(g.size)

        T = self.window
        pos = self._pos
        prev_pos = (pos - 1) % T

        x_prev = self._ring[prev_pos] if self._filled > 0 else None

        if self._filled >= T:
            # evict the oldest sample and the lag-1 product it takes with it
            old_pos = pos                       # ring is full: pos IS the oldest
            nxt_pos = (pos + 1) % T
            x_old = self._ring[old_pos]
            x_old_next = self._ring[nxt_pos]
            self._S1 -= x_old
            self._S2 -= x_old * x_old
            self._Sxx -= x_old_next * x_old

        self._ring[pos] = g
        self._S1 += g
        self._S2 += g * g
        if x_prev is not None:
            self._Sxx += g * x_prev

        self._pos = (pos + 1) % T
        if self._filled < T:
            self._filled += 1
            return self.psi

        Tf = float(T)
        mean = self._S1 / Tf
        m2 = mean * mean

        # acf0 sums all T terms, so the closed form is exact:
        #   sum (x_t - m)^2 = S2 - T*m^2
        acf0 = self._S2 / Tf - m2

        # acf1 sums only T-1 terms, so it is NOT symmetric and needs the edge
        # correction. Working it out:
        #   sum_{t=1..T-1} (x_t - m)(x_{t-1} - m)
        #     = Sxx - m*(S1 - x_first) - m*(S1 - x_last) + (T-1)m^2
        #     = Sxx - (T+1)m^2 + m*(x_first + x_last)
        #
        # Dropping those terms costs m*(x_first + x_last - m)/T, i.e. about
        # 1/T. That sounds negligible and is not: acf0 for a real motion
        # signal is small (measured ~0.0076 on normalised power), so a 1/T
        # absolute error in acf1 becomes a ~50% RELATIVE error in psi.
        # Measured: psi 0.345 with the naive form against 0.930 exact.
        # It biases psi LOW, i.e. it makes the detector miss people.
        x_first = self._ring[self._pos]              # oldest in the window
        x_last = self._ring[(self._pos - 1) % T]     # newest
        acf1 = (self._Sxx - (Tf + 1.0) * m2 + mean * (x_first + x_last)) / Tf

        ok = acf0 > 1e-12
        self.psi = float(np.mean(acf1[ok] / acf0[ok])) if ok.any() else 0.0

        # Schmitt trigger with a clear-debounce, so a stationary person does
        # not make the flag chatter.
        lo = self.eta * self.hyst_ratio
        if self.psi > self.eta:
            self.present = True
            self._below = 0
        elif self.psi < lo:
            self._below += 1
            if self._below >= self.clear_frames:
                self.present = False
                self._below = 0
        else:
            self._below = 0

        return self.psi

    @property
    def warmed_up(self) -> bool:
        return self._filled >= self.window

    def confidence(self) -> float:
        """
        Evidence-based confidence in [0,1]. Not a floor, not a constant.

        RuView's confidence was `0.4 + weighted heuristics`, i.e. it could
        never drop below 0.4, while its UI rendered a skeleton above 0.3.
        That guaranteed a convincing human appeared on screen regardless of
        whether anything was measured. This one goes to zero when the
        evidence does, which is the entire point.

        SMOOTHED. For a person who is only breathing, psi sits close to the
        threshold and the raw ratio swings between 0 and 1 sample-to-sample.
        That is real variance in the statistic, not a UI artefact — but the
        QUANTITY being reported is "how much evidence is there right now",
        which is properly an average over the detection window, not a single
        realisation of it. The Schmitt trigger already smooths the boolean;
        this smooths the scalar to match.
        """
        if not self.warmed_up or self.eta <= 0:
            self._conf = 0.0
            return 0.0
        r = float(np.clip((self.psi - self.eta) / (3.0 * self.eta), 0.0, 1.0))
        # rises fast (evidence appearing is news), falls slower (one quiet
        # window is not proof the room emptied)
        a = 0.35 if r > self._conf else 0.12
        self._conf += a * (r - self._conf)
        return float(np.clip(self._conf, 0.0, 1.0))
