"""
Respiration estimation over 3 CSI links.

This is the resurrection of host/_removed/vitals.py from the 2-node rig,
which was removed for being "confidently wrong on 2 links" — a leakage
shoulder on ONE link could pass every single-spectrum quality check. The
third receiver is precisely the upgrade it was waiting for: a spectral
artefact cannot appear at the SAME frequency on two physically separate
links, but a real chest does.

What is new relative to the removed estimator:

  1. THREE-LINK CORROBORATION (was two). Two of three links must agree
     within AGREE_BPM for a full-confidence report; a lone insisting link is
     capped hard.

  2. AUTOCORRELATION CROSS-CHECK — a port of `autocorr_dominant` from
     C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/src/extract.rs
     (interior-local-max rule, ADR-152 "heart-band leakage" finding). The
     Welch estimate and the autocorrelation estimate are computed from the
     same window by two unrelated methods; "locked" status requires they
     agree. A leakage skirt fools one, rarely both.

  3. MOTION GATE with a quiet-time requirement. Breathing output is
     SUSPENDED (not merely down-weighted) while anyone moves, and stays
     suspended until the room has been quiet for `quiet_s`. A second person
     walking through degrades respiration sensing beyond recovery on
     single-antenna hardware (IEEE 10379134) — suspending is the only honest
     behaviour. On every gate closure the analysis buffers are dropped, so a
     gait harmonic can never linger in the window (RuView issue #1422).

  4. GHOST-LOCK GUARD: an abrupt implausible jump of the fused estimate
     resets history instead of being reported (breathing.rs STALE_RESET).

  5. MEASURED fs. The estimator is constructed with the measured per-link
     rate, never a configured one — the autocorrelation lag→Hz conversion
     and the Welch bin scale are both linear in fs, so a wrong fs scales
     every BPM by exactly the same factor (calibration-crate gotcha; there
     is a regression test for this in tests/test_fs_trap.py).
"""

import time
from collections import deque

import numpy as np

from . import dsp

# Respiration band. 0.1-0.5 Hz = 6-30 breaths/min.
BR_LO, BR_HI = 0.10, 0.50

# Motion band used by the gate: gross body motion, walking, fidgeting.
MOTION_LO, MOTION_HI = 0.30, 2.00


# ---------------------------------------------------------------------------
# autocorrelation estimator — port of extract.rs::autocorr_dominant
# ---------------------------------------------------------------------------

def autocorr_dominant(sig, fs, lo_hz, hi_hz):
    """
    Dominant frequency in [lo_hz, hi_hz] via autocorrelation, with a
    normalised peak score in [0, 1]. Returns (0.0, 0.0) if no confident peak.

    The winning lag must be an INTERIOR LOCAL MAXIMUM of the in-band
    autocorrelation, not a band-edge value: a strong out-of-band rhythm
    produces a monotonic slope whose largest in-band value sits at the lag
    floor, pinning the estimate at the band's top frequency with a high
    score. A genuine in-band periodicity peaks *inside* the band; an edge
    maximum is leakage and is rejected.

    Faithful port of the Rust original (extract.rs lines 173-216), verified
    against its unit-test vectors in tests/test_autocorr.py.
    """
    sig = np.asarray(sig, dtype=np.float64)
    n = sig.size
    if n < 16 or fs <= 0.0 or hi_hz <= lo_hz:
        return 0.0, 0.0

    lag_min = max(int(np.floor(fs / hi_hz)), 1)
    lag_max = min(int(np.ceil(fs / lo_hz)), n - 1)
    if lag_max <= lag_min + 1:
        return 0.0, 0.0

    r0 = float(np.dot(sig, sig))
    if r0 <= 1e-6:
        return 0.0, 0.0

    # Autocorrelation over the band, extended one lag each side so the band
    # edges have real neighbours for the local-max test.
    ext_min = max(lag_min - 1, 1)
    ext_max = min(lag_max + 1, n - 1)
    acc = np.array([float(np.dot(sig[:n - lag], sig[lag:]))
                    for lag in range(ext_min, ext_max + 1)])

    best, best_lag = 0.0, 0
    for lag in range(lag_min, lag_max + 1):
        idx = lag - ext_min
        if idx == 0 or idx + 1 >= acc.size:
            continue                     # no neighbour on one side
        v = acc[idx]
        # interior local maximum (ties to the left tolerated for plateaus)
        if v >= acc[idx - 1] and v > acc[idx + 1] and v > best:
            best, best_lag = v, lag

    if best_lag == 0:
        return 0.0, 0.0
    score = float(np.clip(best / r0, 0.0, 1.0))
    return fs / best_lag, score


# ---------------------------------------------------------------------------
# per-link estimator (Welch + BNR local-max + parabolic peak)
# ---------------------------------------------------------------------------

class BreathingEstimator:
    """
    One instance per link. Feed CSI frames; ask for a rate.

    Confidence derives from spectral concentration (peak-to-median) times
    cross-subcarrier agreement — both collapse to zero when nothing periodic
    is there. It is never floored.
    """

    def __init__(self, fs=100.0, window_s=30.0, min_s=12.0,
                 max_subcarriers=32, target_fs=10.0):
        # Decimate on the way in: respiration is 0.1-0.5 Hz, and 10 Hz is
        # already 10x Nyquist for the top of the band. Box-average `decim`
        # consecutive frames and keep one sample.
        self.decim = max(1, int(round(fs / target_fs)))
        self.fs = float(fs) / self.decim
        self.fs_in = float(fs)          # what the caller told us — see retune()
        self.window = int(self.fs * window_s)
        self.min_samples = int(self.fs * min_s)
        self.max_sub = int(max_subcarriers)
        self._acc = None
        self._acc_n = 0
        self._buf = deque(maxlen=self.window)

        self.bpm = 0.0
        self.confidence = 0.0
        self.acf_bpm = 0.0              # autocorrelation cross-check
        self.acf_score = 0.0
        self.n_subcarriers_used = 0
        self.waveform = np.zeros(0)

    def reset(self):
        """Drop history. Called when the motion gate closes."""
        self._buf.clear()
        self._acc, self._acc_n = None, 0
        self.bpm = 0.0
        self.confidence = 0.0
        self.acf_bpm = 0.0
        self.acf_score = 0.0
        self.waveform = np.zeros(0)

    def push(self, csi):
        a = np.abs(np.asarray(csi)).astype(np.float32)
        if a.size == 0:
            return
        if a.size > self.max_sub:
            a = a[:self.max_sub]

        if self._acc is None or self._acc.shape != a.shape:
            self._acc, self._acc_n = a.astype(np.float64), 1
        else:
            self._acc += a
            self._acc_n += 1

        if self._acc_n >= self.decim:
            self._buf.append((self._acc / self._acc_n).astype(np.float32))
            self._acc, self._acc_n = None, 0

    def estimate(self):
        """Returns (bpm, confidence, n_subcarriers_used)."""
        if len(self._buf) < self.min_samples:
            self.bpm, self.confidence = 0.0, 0.0
            self.acf_bpm, self.acf_score = 0.0, 0.0
            return self.bpm, self.confidence, 0

        n = min(len(b) for b in self._buf)
        X = np.stack([b[:n] for b in self._buf], axis=0).astype(np.float64)

        # Per-frame power normalisation removes AGC steps, which otherwise
        # look like a low-frequency signal right in the breathing band.
        rowp = np.sqrt(np.mean(X ** 2, axis=1, keepdims=True))
        rowp[rowp <= 0] = 1.0
        X = X / rowp

        est, wts, peaks = [], [], []

        for k in range(n):
            s = X[:, k]
            # LINEAR detrend, not just mean removal: a slow drift left in the
            # series leaks into the low edge of the respiration band.
            tt = np.arange(s.size, dtype=np.float64)
            A = np.polyfit(tt, s, 1)
            s = s - (A[0] * tt + A[1])
            if np.std(s) < 1e-9:
                continue
            s = dsp.hampel(s, k=5, n_sigma=3.0)
            s = dsp.highpass(s, self.fs, BR_LO * 0.7)

            freqs, psd = dsp.welch_psd(s, self.fs,
                                       nperseg=min(len(s), int(self.fs * 20)),
                                       nfft=4096)
            if freqs.size < 4:
                continue

            bnr, _, idx = dsp.band_noise_ratio(freqs, psd, BR_LO, BR_HI)
            if bnr <= 0:
                continue

            f_hat = dsp.parabolic_peak(freqs, psd, idx)
            if not (BR_LO <= f_hat <= BR_HI):
                continue

            est.append(f_hat)
            wts.append(bnr)
            peaks.append(psd[idx] / (np.median(psd) + 1e-30))

        if not est:
            self.bpm, self.confidence, self.n_subcarriers_used = 0.0, 0.0, 0
            self.acf_bpm, self.acf_score = 0.0, 0.0
            return self.bpm, self.confidence, 0

        est = np.array(est)
        wts = np.array(wts)

        # FarSense keeps only subcarriers within 70% of the best BNR.
        keep = wts >= 0.7 * wts.max()
        est, wts = est[keep], wts[keep]

        f_fused = float(np.sum(est * wts) / np.sum(wts))
        self.bpm = f_fused * 60.0
        self.n_subcarriers_used = int(keep.sum())

        # Confidence = cross-subcarrier agreement x spectral concentration
        # (peak-to-median — scale-free "is there a line in this spectrum").
        spread = float(np.std(est)) if est.size > 1 else 0.0
        agree = float(np.exp(-spread / 0.05))            # 0.05 Hz = 3 BPM scale
        pk = np.array(peaks, dtype=float)
        pk = pk[keep] if pk.size == keep.size else pk
        ptm = float(np.median(pk)) if pk.size else 1.0
        conc = float(np.clip(np.log10(max(ptm, 1.0)) / 1.3, 0.0, 1.0))
        self.confidence = float(np.clip(agree * conc, 0.0, 1.0))

        # ---- AUTOCORRELATION CROSS-CHECK (second, unrelated method) -------
        # Mean across the kept subcarriers, detrended: one clean series for
        # the lag-domain estimator. Interior-local-max rule rejects the
        # leakage failure mode Welch is prone to at the low band edge.
        m = X.mean(axis=1)
        tt = np.arange(m.size, dtype=np.float64)
        A = np.polyfit(tt, m, 1)
        m = m - (A[0] * tt + A[1])
        acf_hz, self.acf_score = autocorr_dominant(m, self.fs, BR_LO, 0.6)
        self.acf_bpm = acf_hz * 60.0

        # A representative waveform for the UI: the strongest subcarrier.
        best = int(np.argmax(np.abs(X - X.mean(axis=0)).std(axis=0)))
        w = X[:, best] - X[:, best].mean()
        self.waveform = w[-int(self.fs * 20):] if w.size else w

        return self.bpm, self.confidence, self.n_subcarriers_used


# ---------------------------------------------------------------------------
# motion gate
# ---------------------------------------------------------------------------

class MotionGate:
    """
    Suspends breathing analysis during gross motion, and for `quiet_s`
    afterwards.

    The discriminant is micro-motion (psi in units of its own analytic
    threshold, from the WiDetect fast path), OR-ed with the Kalman tracker's
    significance-tested `is_moving`. Walking pushes psi/eta to 10-50x;
    breathing near a link line sits at 1-5x — `micro_gate` = 6.0 splits them.

    ASYMMETRIC HYSTERESIS, and both directions matter:

      * CLOSING requires the motion condition to hold for `close_s` of
        CONTINUOUS updates. Every closure wipes the 30 s analysis window
        (the caller resets the bank), so a single breathing-driven psi spike
        must not be allowed to do that — with spike-triggered closing the
        window never fills and breathing never locks (found in the
        end-to-end smoke test, not hypothesised).
      * OPENING requires `quiet_s` of continuous quiet, because a stale
        window mixing gait and stillness reports gait harmonics confidently.

    Returns True while breathing output must be SUSPENDED.
    """

    def __init__(self, quiet_s=10.0, micro_gate=6.0, close_s=0.5):
        self.quiet_s = float(quiet_s)
        self.micro_gate = float(micro_gate)
        self.close_s = float(close_s)
        self._quiet_since = None
        self._moving_since = None
        self.suspended = True
        self.closed_events = 0          # times the gate newly closed

    def update(self, micro, tracker_moving, now=None):
        now = time.time() if now is None else now
        moving = (micro >= self.micro_gate) or bool(tracker_moving)

        if moving:
            self._quiet_since = None
            if self._moving_since is None:
                self._moving_since = now
            sustained = now - self._moving_since >= self.close_s
            if self.suspended:
                return True
            if sustained:
                self.closed_events += 1
                self.suspended = True
            return self.suspended

        self._moving_since = None
        if self._quiet_since is None:
            self._quiet_since = now
        if now - self._quiet_since >= self.quiet_s:
            self.suspended = False
        return self.suspended


# ---------------------------------------------------------------------------
# multi-link bank
# ---------------------------------------------------------------------------

class VitalsBank:
    """
    One estimator per link; reports the corroborated best estimate.

    Status values (the UI shows these verbatim):
      'no-lock'       not enough evidence anywhere
      'uncorroborated' one link only — confidence capped at SOLO_CONF_CAP
      'disputed'      links disagree by more than AGREE_BPM — conf collapsed
      'locked'        >=2 links agree AND the autocorrelation cross-check
                      agrees with the Welch estimate on the winning link
      'spectral-only' links agree but the cross-check does not — reported at
                      reduced confidence, flagged
    """

    AGREE_BPM = 3.0            # ~ the resolution a 30 s window supports
    SOLO_CONF_CAP = 0.45
    XCHECK_BPM = 3.0           # Welch vs autocorrelation tolerance
    XCHECK_MIN_SCORE = 0.25    # extract.rs EMBED_MIN_SCORE
    JUMP_RESET_BPM = 8.0       # ghost-lock guard (breathing.rs STALE_RESET)

    def __init__(self, window_s=30.0, refresh_s=1.0):
        self.window_s = float(window_s)
        self._est = {}                 # link -> BreathingEstimator
        self._fs = {}                  # link -> fs it was built with
        self._refresh_s = float(refresh_s)
        self._last = 0.0
        self._cached = self._empty()
        self._prev_bpm = 0.0
        self._prev_conf = 0.0
        self.resets = 0

    @staticmethod
    def _empty():
        return dict(bpm=0.0, confidence=0.0, link="", status="no-lock",
                    waveform=np.zeros(0), acf_bpm=0.0, per_link={})

    def push(self, link, csi, fs):
        """
        Feed one CSI frame for `link`, whose MEASURED sample rate is `fs`.

        The estimator is (re)built if the measured rate drifts more than 10%
        from what it was constructed with — a stale fs silently scales every
        BPM, so rebuilding (and losing the window) is the lesser evil.
        """
        if fs <= 0:
            return
        est = self._est.get(link)
        if est is None or abs(fs - self._fs[link]) > 0.1 * self._fs[link]:
            self._est[link] = est = BreathingEstimator(fs=fs,
                                                       window_s=self.window_s)
            self._fs[link] = fs
        est.push(csi)

    def reset(self, count_it=True):
        """Drop every buffer. Called on every motion-gate closure."""
        for e in self._est.values():
            e.reset()
        self._cached = self._empty()
        self._prev_bpm = 0.0
        self._prev_conf = 0.0
        self._last = 0.0
        if count_it:
            self.resets += 1

    def best(self):
        """Corroborated estimate, refreshed at most every refresh_s."""
        now = time.time()
        if now - self._last < self._refresh_s:
            return self._cached
        self._last = now

        results = []   # (bpm, conf, link, waveform, acf_bpm, acf_score)
        per_link = {}
        for link, e in self._est.items():
            bpm, conf, _ = e.estimate()
            per_link[link] = dict(bpm=round(bpm, 1), conf=round(conf, 2),
                                  acf_bpm=round(e.acf_bpm, 1))
            if bpm > 0 and conf > 0:
                results.append((bpm, conf, link, e.waveform,
                                e.acf_bpm, e.acf_score))

        if not results:
            self._cached = self._empty()
            self._cached["per_link"] = per_link
            self._prev_bpm, self._prev_conf = 0.0, 0.0
            return self._cached

        results.sort(key=lambda r: -r[1])
        best = results[0]

        # ---- ghost-lock guard --------------------------------------------
        # An abrupt large jump while the previous estimate was confident is
        # the signature of a stale window mixing two regimes. Reset instead
        # of reporting it (breathing.rs STALE_RESET_REJECTIONS=1 semantics).
        if (self._prev_conf > 0.5
                and abs(best[0] - self._prev_bpm) > self.JUMP_RESET_BPM):
            self.reset()
            self._cached["per_link"] = per_link
            self._cached["status"] = "reset-jump"
            return self._cached

        def finish(bpm, conf, link, wave, acf_bpm, status):
            self._prev_bpm, self._prev_conf = bpm, conf
            self._cached = dict(bpm=bpm, confidence=conf, link=link,
                                status=status, waveform=wave,
                                acf_bpm=acf_bpm, per_link=per_link)
            return self._cached

        # ---- corroboration ------------------------------------------------
        if len(results) < 2:
            bpm, conf, link, wave, acf_bpm, acf_score = best
            conf = min(conf, self.SOLO_CONF_CAP)
            status = "uncorroborated"
            if (acf_score >= self.XCHECK_MIN_SCORE
                    and abs(acf_bpm - bpm) > self.XCHECK_BPM):
                conf = min(conf, 0.10)
            return finish(bpm, conf, link, wave, acf_bpm, status)

        second = results[1]
        if abs(best[0] - second[0]) > self.AGREE_BPM:
            # No corroboration: report the value, collapse the confidence —
            # the UI then refuses to display it.
            return finish(best[0], min(best[1], 0.10), best[2], best[3],
                          best[4], "disputed")

        # Links agree: fuse confidence-weighted.
        w1, w2 = best[1], second[1]
        fused = (best[0] * w1 + second[0] * w2) / max(w1 + w2, 1e-9)

        # ---- autocorrelation cross-check on the winning link -------------
        acf_bpm, acf_score = best[4], best[5]
        if (acf_score >= self.XCHECK_MIN_SCORE
                and abs(acf_bpm - fused) <= self.XCHECK_BPM):
            return finish(fused, best[1], best[2], best[3], acf_bpm, "locked")
        return finish(fused, min(best[1], 0.5 * best[1] + 0.2), best[2],
                      best[3], acf_bpm, "spectral-only")
