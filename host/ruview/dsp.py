r"""
Signal conditioning — the layer RuView skipped entirely.

Order matters and is not arbitrary:

    1. mask         (done on-device; guard/DC bins are pure noise)
    2. hampel       outliers must go before any least-squares fit
    3. unwrap       phase must be continuous before you fit a line to it
    4. detrend      removes SFO + packet-detection-delay slope and CFO offset
    5. normalise    removes common-mode gain (AGC steps)
    6. select       score subcarriers by in-band SNR, never by raw variance

RuView did none of steps 2-6, which is why its "per-subcarrier phase variance"
statistics measured oscillator drift rather than human motion, and why its
top-K-by-variance selection preferentially locked onto noise bins.
"""

import numpy as np


# ---------------------------------------------------------------------------
# outlier rejection
# ---------------------------------------------------------------------------

def hampel(x: np.ndarray, k: int = 5, n_sigma: float = 3.0) -> np.ndarray:
    """
    Replace impulsive outliers with the local median.

        m_i     = median(x[i-k : i+k+1])
        sigma_i = 1.4826 * median(|x - m_i|)
        if |x_i - m_i| > n_sigma * sigma_i:  x_i <- m_i

    1.4826 makes the MAD a consistent estimator of the standard deviation for
    Gaussian data.

    VECTORISED. The obvious Python loop over samples is ~200x slower, and at
    a few thousand samples per subcarrier per link it will dominate your
    entire host CPU budget — measured, not guessed.
    """
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    if n < 2 * k + 1:
        return x.copy()

    w = 2 * k + 1
    # sliding windows without copying: shape [n-w+1, w]
    win = np.lib.stride_tricks.sliding_window_view(x, w)
    med = np.median(win, axis=1)
    mad = 1.4826 * np.median(np.abs(win - med[:, None]), axis=1)

    out = x.copy()
    core = x[k:n - k]
    bad = (mad > 0) & (np.abs(core - med) > n_sigma * mad)
    out[k:n - k] = np.where(bad, med, core)
    return out


def decimate(x: np.ndarray, factor: int) -> np.ndarray:
    """
    Anti-aliased decimation by an integer factor.

    Respiration lives at 0.1-0.5 Hz. Running a 100 Hz stream straight into a
    spectral estimator is 100x more work than the physics needs, for zero
    accuracy gain: 10 Hz is already 10x Nyquist for a 0.5 Hz signal.

    Box-filter then subsample. Crude as an anti-alias filter, but the band of
    interest is two decades below the new Nyquist so its passband ripple is
    irrelevant here.
    """
    x = np.asarray(x, dtype=np.float64)
    factor = max(1, int(factor))
    if factor == 1 or x.size < factor * 2:
        return x
    n = (x.size // factor) * factor
    return x[:n].reshape(-1, factor).mean(axis=1)


def highpass(x: np.ndarray, fs: float, fc: float) -> np.ndarray:
    """
    2nd-order Butterworth high-pass, applied forward then backward so the
    result has zero phase distortion. numpy only — no scipy dependency.

    WHY IT IS NEEDED
    ----------------
    Respiration lives at 0.1-0.5 Hz, which is uncomfortably close to DC. Any
    slower drift — someone shifting their weight, a thermal transient, an AGC
    step — puts a large peak near zero frequency, and after windowing its
    skirt leaks straight into the bottom of the respiration band.

    A plain argmax then locks onto ~0.10 Hz and reports 6 BPM. Worse, that
    peak is genuinely tall, so a concentration-based confidence metric rates
    it HIGH. Confidently wrong is the worst thing a sensor can be, and this
    estimator did exactly that before this filter and the local-peak rule in
    band_noise_ratio were added.

    Removing the drift at source is better than trying to reason around it
    afterwards.
    """
    x = np.asarray(x, dtype=np.float64)
    if x.size < 12 or fs <= 0:
        return x
    wc = fc / (fs * 0.5)                 # normalised cutoff
    if not (0 < wc < 0.99):
        return x

    # bilinear-transformed 2nd-order Butterworth high-pass
    K = np.tan(np.pi * wc / 2.0)
    n = 1.0 / (1.0 + np.sqrt(2.0) * K + K * K)
    b0, b1, b2 = n, -2.0 * n, n
    a1 = 2.0 * (K * K - 1.0) * n
    a2 = (1.0 - np.sqrt(2.0) * K + K * K) * n

    def _pass(v):
        y = np.empty_like(v)
        x1 = x2 = y1 = y2 = 0.0
        for i in range(v.size):
            xi = v[i]
            yi = b0 * xi + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            x2, x1 = x1, xi
            y2, y1 = y1, yi
            y[i] = yi
        return y

    # forward-backward => zero phase, 4th-order effective rolloff
    return _pass(_pass(x)[::-1])[::-1]


# ---------------------------------------------------------------------------
# phase sanitization
# ---------------------------------------------------------------------------

def sanitize_phase(csi: np.ndarray, k_index: np.ndarray = None) -> np.ndarray:
    r"""
    Remove the per-packet random phase from one CSI snapshot.

    The measured phase is

        phi_hat(k) = phi_true(k) + 2*pi*k*df*(tau_SFO + tau_PDD) + phi_CFO + noise
                                   \_______ linear in k _______/   \_ constant _/

    Both error terms are removed by fitting and subtracting a straight line
    across the subcarrier index. This is the SpotFi / SignFi linear-regression
    transformation.

    What it costs: the absolute time-of-flight slope goes with it. That is
    fine — at 20-40 MHz the ToF resolution is 7.5-3.75 m, so absolute delay
    was never usable at room scale anyway.

    Parameters
    ----------
    csi : complex array, one frame
    k_index : the actual subcarrier numbers (from the firmware's mask).
              If None, assumes 0..n-1, which is WRONG if the mask skipped
              bins — always pass the real indices when you have them.
    """
    csi = np.asarray(csi)
    n = csi.size
    if n < 3:
        return np.angle(csi)

    k = np.arange(n, dtype=np.float64) if k_index is None else np.asarray(k_index, dtype=np.float64)

    phi = np.unwrap(np.angle(csi))

    # least squares line fit
    kbar = k.mean()
    pbar = phi.mean()
    denom = np.sum((k - kbar) ** 2)
    if denom <= 0:
        return phi
    slope = np.sum((phi - pbar) * (k - kbar)) / denom
    intercept = pbar - slope * kbar

    return phi - (slope * k + intercept)


def subcarrier_ratio(csi: np.ndarray, delta: int = 6) -> np.ndarray:
    """
    Divide each subcarrier by one `delta` bins away.

    The per-packet phase offset is common to all subcarriers of the same
    packet, so it cancels exactly in the ratio. This is the single-antenna
    substitute for FarSense's cross-antenna CSI ratio, which the ESP32-S3
    cannot do because it has only one RF chain.

    It also cancels AGC gain by construction, since that is a common scale.
    """
    csi = np.asarray(csi)
    if csi.size <= delta:
        return csi.copy()
    num = csi[:-delta]
    den = csi[delta:]
    den = np.where(np.abs(den) < 1e-9, 1e-9, den)
    return num / den


def normalize_power(csi: np.ndarray) -> np.ndarray:
    """Scale a frame to unit mean power. Removes common-mode gain (AGC)."""
    csi = np.asarray(csi)
    p = np.mean(np.abs(csi) ** 2)
    return csi if p <= 0 else csi / np.sqrt(p)


# ---------------------------------------------------------------------------
# spectral tools
# ---------------------------------------------------------------------------

def welch_psd(x: np.ndarray, fs: float, nperseg: int = None, overlap: float = 0.5,
              nfft: int = None):
    """
    Welch power spectral density. numpy only, ~15 lines, so you can read and
    modify it — which matters more here than a scipy one-liner.

    Returns (freqs, psd).
    """
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    if n < 8:
        return np.zeros(1), np.zeros(1)

    if nperseg is None:
        nperseg = min(n, max(64, n // 2))
    nperseg = int(min(nperseg, n))
    step = max(1, int(nperseg * (1.0 - overlap)))
    if nfft is None:
        nfft = int(2 ** np.ceil(np.log2(max(nperseg * 4, 256))))

    win = np.hanning(nperseg)
    scale = 1.0 / (fs * np.sum(win ** 2))

    segs = []
    for start in range(0, n - nperseg + 1, step):
        seg = x[start:start + nperseg]
        seg = seg - seg.mean()                    # detrend each segment
        spec = np.fft.rfft(seg * win, n=nfft)
        segs.append((np.abs(spec) ** 2) * scale)

    if not segs:
        return np.zeros(1), np.zeros(1)

    psd = np.mean(segs, axis=0)
    freqs = np.fft.rfftfreq(nfft, d=1.0 / fs)
    return freqs, psd


def parabolic_peak(freqs: np.ndarray, psd: np.ndarray, idx: int) -> float:
    """
    Sub-bin peak location by fitting a parabola to the log magnitude.

    This is what takes a Welch estimate from 1/T bin resolution to well under
    0.1 BPM. RuView counted zero crossings instead, which quantizes to
    1/(2T) Hz — exactly 1 BPM at a 30 s window and 3 BPM at 10 s, per
    crossing, and is biased upward by noise.
    """
    if idx <= 0 or idx >= len(psd) - 1:
        return float(freqs[idx])
    y0, y1, y2 = np.log(psd[idx - 1] + 1e-30), np.log(psd[idx] + 1e-30), np.log(psd[idx + 1] + 1e-30)
    denom = (y0 - 2 * y1 + y2)
    if abs(denom) < 1e-20:
        return float(freqs[idx])
    d = 0.5 * (y0 - y2) / denom
    d = float(np.clip(d, -1.0, 1.0))
    df = freqs[1] - freqs[0]
    return float(freqs[idx] + d * df)


def band_noise_ratio(freqs: np.ndarray, psd: np.ndarray, lo: float, hi: float):
    """
    FarSense's subcarrier selection criterion:

        BNR = peak power inside the band / total power

    This is why FarSense abandoned variance-based selection. At range,
    variance is dominated by noise; periodicity is not. Switching selection
    criterion is what took its respiration sensing from failing beyond 4 m to
    0.28 BPM error at 6 m.

    LOCAL MAXIMUM, NOT GLOBAL. Vital-Radio states the reason plainly:

        "we do not simply pick the absolute maximum of the FFT, because this
         absolute maximum is typically the first bin after filtering ... and
         is due to the leakage from the breathing"

    Same mechanism bites here at the LOW edge of the respiration band. Any
    slow drift — a person shifting weight, thermal drift, an AGC step — puts
    huge power near DC, whose skirt leaks into the lowest in-band bins. A
    plain argmax then locks onto 0.10 Hz (6 BPM) and, because that peak is
    genuinely tall, reports it with high confidence. Confidently wrong is the
    worst failure mode a sensor has.

    Requiring a strict local maximum, with the band edges excluded, kills it:
    a leakage skirt is monotonically falling, so it has no interior peak.

    Returns (bnr, peak_freq, peak_idx). bnr is 0 when no interior peak exists.
    """
    if psd.size < 5 or psd.sum() <= 0:
        return 0.0, 0.0, 0

    idx = np.where((freqs >= lo) & (freqs <= hi))[0]
    if idx.size < 3:
        return 0.0, 0.0, 0

    # drop the two outermost bins on each side: a peak sitting on the band
    # edge cannot be distinguished from a skirt entering from outside
    interior = idx[2:-2] if idx.size > 6 else idx[1:-1]
    interior = interior[(interior > 0) & (interior < psd.size - 1)]
    if interior.size == 0:
        return 0.0, 0.0, 0

    is_peak = (psd[interior] > psd[interior - 1]) & (psd[interior] > psd[interior + 1])
    cand = interior[is_peak]
    if cand.size == 0:
        return 0.0, 0.0, 0

    j = int(cand[int(np.argmax(psd[cand]))])
    bnr = float(psd[j] / (psd.sum() + 1e-30))
    return bnr, float(freqs[j]), j
