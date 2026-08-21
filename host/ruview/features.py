"""
Windowed per-link features for the occupancy-count classifier.

Design rules, each load-bearing:

  * PER-LINK, NEVER AVERAGED ACROSS LINKS. The count signal lives in the
    DIVERSITY of the link responses (1 link ~44% -> 6 links ~99% on the
    published counting curve); averaging links destroys exactly that.
    Cross-link envelope correlations are separate, explicit features.

  * Windows are 2 s with 50% overlap, cut on the HOST clock. The count
    classifier does not need frame-exact alignment — a 2 s window tolerates
    milliseconds of skew — so features are computed from each link's own
    rolling buffer at its own measured rate.

  * Feature order is FROZEN (see FEATURE_NAMES). The classifier is trained
    offline against this exact vector; reordering silently scrambles it.
    Both count_train.py and count.py import the list from here.

Per link (x3):        var, mad, iqr, acf1, motion band power (0.3-2 Hz),
                      breathing band power (0.1-0.5 Hz), rssi std, psi/eta
Cross-link (x3):      envelope correlation of each link pair
Global (x2):          number of live links, median link rate
"""

from collections import deque
from itertools import combinations

import numpy as np

from . import dsp

WINDOW_S = 2.0
ENVELOPE_HZ = 20.0            # envelope series rate all links resample to

PER_LINK = ["var", "mad", "iqr", "acf1", "pow_motion", "pow_breath",
            "rssi_std", "micro"]


def feature_names(n_links=3):
    names = []
    for i in range(1, n_links + 1):
        names += [f"L{i}_{f}" for f in PER_LINK]
    for a, b in combinations(range(1, n_links + 1), 2):
        names.append(f"corr_L{a}L{b}")
    names += ["n_live", "fs_median"]
    return names


FEATURE_NAMES = feature_names(3)


class LinkWindow:
    """Rolling per-link buffers sufficient for one feature vector."""

    def __init__(self, seconds=6.0, env_hz=ENVELOPE_HZ):
        self.env_hz = float(env_hz)
        self.seconds = float(seconds)
        n = int(seconds * 200) + 8            # generous: fs measured later
        self.amp_mean = deque(maxlen=n)       # per-frame mean |H|, normalised
        self.t = deque(maxlen=n)              # host time per frame
        self.rssi = deque(maxlen=n)
        self.micro = 0.0                      # psi/eta from the detector

    def push(self, t_host, csi, rssi):
        a = np.abs(np.asarray(csi)).astype(np.float64)
        if a.size == 0:
            return
        m = a.mean()
        if m <= 0:
            return
        # AGC-invariant envelope sample: mean amplitude of the frame after
        # unit-mean-power normalisation
        self.amp_mean.append(float(np.mean(a / np.sqrt(np.mean(a ** 2)))))
        self.t.append(float(t_host))
        self.rssi.append(float(rssi))

    def series(self, now, span_s):
        """(t, x, rssi) arrays covering the last span_s seconds."""
        if len(self.t) < 8:
            return None
        t = np.array(self.t, dtype=np.float64)
        keep = t >= now - span_s
        if keep.sum() < 8:
            return None
        return (t[keep], np.array(self.amp_mean, dtype=np.float64)[keep],
                np.array(self.rssi, dtype=np.float64)[keep])

    def envelope(self, now, span_s):
        """Uniformly resampled envelope at env_hz over the last span_s."""
        s = self.series(now, span_s)
        if s is None:
            return None
        t, x, _ = s
        if t[-1] - t[0] < span_s * 0.5:
            return None
        grid = np.arange(now - span_s, now, 1.0 / self.env_hz)
        grid = grid[grid >= t[0]]
        if grid.size < 8:
            return None
        return np.interp(grid, t, x)


class FeatureExtractor:
    """
    Owns one LinkWindow per node and emits the frozen feature vector.

    Node ids are sorted so link slot L1/L2/L3 assignment is deterministic
    across runs — the classifier depends on that.
    """

    def __init__(self, node_ids, window_s=WINDOW_S):
        self.node_ids = sorted(int(n) for n in node_ids)
        self.window_s = float(window_s)
        self.win = {nid: LinkWindow() for nid in self.node_ids}

    def push(self, node_id, t_host, csi, rssi, micro=0.0):
        w = self.win.get(int(node_id))
        if w is None:
            return
        w.push(t_host, csi, rssi)
        w.micro = float(micro)

    def vector(self, now, link_rates=None):
        """
        The frozen feature vector, or None while warming up.
        link_rates: dict node_id -> measured Hz (for fs_median).
        """
        feats = []
        envs = {}
        n_live = 0

        for nid in self.node_ids:
            w = self.win[nid]
            s = w.series(now, self.window_s)
            if s is None:
                feats += [0.0] * len(PER_LINK)
                continue
            t, x, rssi = s
            n_live += 1

            fs = (len(t) - 1) / max(t[-1] - t[0], 1e-6)
            xd = x - x.mean()

            var = float(np.var(xd))
            mad = float(np.median(np.abs(xd - np.median(xd))))
            q75, q25 = np.percentile(xd, [75, 25])
            iqr = float(q75 - q25)
            if xd.size > 2 and var > 1e-15:
                acf1 = float(np.dot(xd[1:], xd[:-1]) / (xd.size * var))
            else:
                acf1 = 0.0

            freqs, psd = dsp.welch_psd(xd, fs,
                                       nperseg=min(xd.size, int(fs * 2)))
            def band(lo, hi):
                if freqs.size < 2:
                    return 0.0
                m = (freqs >= lo) & (freqs <= hi)
                return float(psd[m].sum()) if m.any() else 0.0

            feats += [var, mad, iqr, acf1,
                      band(0.3, 2.0), band(0.1, 0.5),
                      float(np.std(rssi)), float(w.micro)]

            env = w.envelope(now, self.window_s)
            if env is not None:
                envs[nid] = env - env.mean()

        # cross-link envelope correlations, fixed pair order
        for a, b in combinations(self.node_ids, 2):
            ea, eb = envs.get(a), envs.get(b)
            if ea is None or eb is None:
                feats.append(0.0)
                continue
            n = min(ea.size, eb.size)
            ea, eb = ea[-n:], eb[-n:]
            den = np.std(ea) * np.std(eb)
            feats.append(float(np.mean(ea * eb) / den) if den > 1e-12 else 0.0)

        rates = [r for r in (link_rates or {}).values() if r and r > 0]
        feats += [float(n_live), float(np.median(rates)) if rates else 0.0]
        return np.array(feats, dtype=np.float64)
