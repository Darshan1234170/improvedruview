"""
Metric localisation — the capability RuView does not have at all.

What RuView actually shipped (main.rs:1854-1865):

    let angle  = (k / n_sub) * 2*PI;      // k = SUBCARRIER INDEX
    let radius = center * 0.8 * sqrt(weight);

A subcarrier is a frequency bin. It has no bearing. The reported (x,y,z) was
a deterministic function of which bin happened to be fading — set by
frequency-selective fading, not by where anyone stood. A Kalman filter then
smoothed the fabrication into something that looked physical.

WHAT WE DO INSTEAD
------------------
Radio tomography. Each link that passes near a body is attenuated and its
signal fluctuates. Given the geometry of every (transmitter, receiver) pair,
we can ask: which position would produce the pattern of per-link disturbance
we actually observe?

Two estimators are provided, because the right one depends on link count:

  1. likelihood_map()  — a matched filter over the grid. Well conditioned even
                         with only a handful of links, which is the realistic
                         case for one illuminator and N receivers. THIS IS THE
                         DEFAULT.

  2. rti_inverse()     — the classic Wilson & Patwari regularised inversion.
                         Use it once you have 20+ links (e.g. multiple
                         illuminators round-robin, plus BW16 RSSI nodes).
                         RuView had this solver and it was mathematically
                         correct, but it was configured at 256 voxels from 6
                         independent measurements and no real data ever
                         reached it.

HONEST EXPECTATIONS
-------------------
Published calibration points for this class of system:
  Wilson & Patwari, variance-based through-wall RTI : ~0.91 m, 34 nodes
  Nannuru/Coates/Patwari, multi-target RTI          : ~0.45 m, 2 targets
Expect 0.5-1.5 m with 6-8 nodes. Anyone promising centimetres from 2.4 GHz
WiFi at 20-40 MHz bandwidth is selling something.

HEIGHT
------
With all nodes at one height the bistatic Jacobian's z-component is near zero
and the Fisher information matrix is SINGULAR IN Z: height is not inaccurate,
it is unobservable. Computed dilution for a 6x5x2.7 m room: sigma_z/sigma_xy
= 13.99 for 8 coplanar nodes, falling to 2.04 if you stagger the mounting
heights. Even then sigma_z ~ 1 m, which is about 2.7 resolvable cells in a
2.7 m room — a ternary, not a measurement. So we expose a three-class posture
posterior, never a continuous z.
"""

import numpy as np


class Grid:
    """2-D occupancy grid at a fixed target height."""

    def __init__(self, width: float, depth: float, cell: float = 0.4,
                 target_z: float = 1.1):
        self.width, self.depth, self.cell, self.z = width, depth, cell, target_z
        self.nx = max(2, int(round(width / cell)))
        self.ny = max(2, int(round(depth / cell)))

        xs = (np.arange(self.nx) + 0.5) * (width / self.nx)
        ys = (np.arange(self.ny) + 0.5) * (depth / self.ny)
        X, Y = np.meshgrid(xs, ys, indexing="ij")
        self.xs, self.ys = xs, ys
        self.pts = np.stack([X.ravel(), Y.ravel(),
                             np.full(X.size, target_z)], axis=1)   # [P,3]

    @property
    def n(self) -> int:
        return self.pts.shape[0]

    def reshape(self, v: np.ndarray) -> np.ndarray:
        return np.asarray(v).reshape(self.nx, self.ny)


class Tomography:
    """
    Build the link-to-voxel weight matrix once (it depends only on geometry),
    then reuse it every frame.
    """

    def __init__(self, grid: Grid, lambda_rti: float = 0.4):
        self.grid = grid
        self.lambda_rti = float(lambda_rti)
        self.links = []          # list of (name, tx_xyz, rx_xyz)
        self.W = None            # [M, P]
        self._pinv = None

    # -- geometry ----------------------------------------------------------

    def set_links(self, links):
        """
        links : sequence of (name, tx_position, rx_position),
                positions as (x, y, z) in metres.

        The weight matrix depends only on geometry, so this rebuilds it only
        when the link set actually changes. The caller may invoke this every
        frame without cost.
        """
        key = tuple((n, tuple(np.asarray(t).ravel()), tuple(np.asarray(r).ravel()))
                    for n, t, r in links)
        if getattr(self, "_key", None) == key and self.W is not None:
            return self.W
        self._key = key

        self.links = list(links)
        P = self.grid.pts
        rows = []

        for _, tx, rx in self.links:
            tx = np.asarray(tx, dtype=float)
            rx = np.asarray(rx, dtype=float)
            d = np.linalg.norm(rx - tx)
            if d <= 1e-6:
                rows.append(np.zeros(P.shape[0]))
                continue

            # excess path length: how much longer the tx->voxel->rx route is
            # than the direct tx->rx route. Zero on the line of sight, growing
            # outward — the Fresnel ellipse in exactly the sense of Figure 2.
            e = (np.linalg.norm(P - tx, axis=1)
                 + np.linalg.norm(P - rx, axis=1) - d)

            # Soft ellipse. Wilson & Patwari use a hard indicator; the smooth
            # version is better conditioned and behaves far better as a
            # matched filter when the link count is small.
            w = np.exp(-np.maximum(e, 0.0) / self.lambda_rti) / np.sqrt(d)
            rows.append(w)

        self.W = np.stack(rows, axis=0) if rows else None
        self._pinv = None
        return self.W

    # -- estimator 1: matched filter (default) -----------------------------

    def likelihood_map(self, y: np.ndarray) -> np.ndarray:
        """
        y : per-link disturbance energy, one non-negative scalar per link,
            in the same order as set_links().

        Returns a normalised score map over the grid, in [0, 1].

        This is a cosine similarity between the observed disturbance pattern
        and the pattern a target at each candidate cell would produce. It is
        scale-free, so absolute calibration of y does not matter — only its
        shape across links, which is what carries the position information.
        """
        if self.W is None or self.W.size == 0:
            return np.zeros(self.grid.n)

        y = np.asarray(y, dtype=float).ravel()
        if y.size != self.W.shape[0]:
            return np.zeros(self.grid.n)

        y = np.maximum(y, 0.0)
        ny = np.linalg.norm(y)
        if ny <= 1e-12:
            return np.zeros(self.grid.n)
        y = y / ny

        Wn = self.W / (np.linalg.norm(self.W, axis=0, keepdims=True) + 1e-12)
        score = Wn.T @ y                        # [P]
        score = np.maximum(score, 0.0)
        m = score.max()
        return score / m if m > 0 else score

    def estimate(self, y: np.ndarray, temperature: float = 0.08):
        """
        Position estimate with a real covariance.

        Returns dict:
            xy    : (x, y) peak position, metres
            cov   : 2x2 position covariance, metres^2
            map   : the normalised score map, [nx, ny]
            peak  : peak score in [0,1] — how well ANY position explains the data
            sharp : concentration of the posterior (1 = a point, 0 = uniform)

        `peak` and `sharp` are what the UI uses to decide how much to draw.
        When nobody is there, both collapse — which is exactly the behaviour
        RuView's 0.4 confidence floor made impossible.
        """
        s = self.likelihood_map(y)
        if s.max() <= 0:
            return dict(xy=None, cov=None, map=self.grid.reshape(s),
                        peak=0.0, sharp=0.0)

        # Softmax posterior over cells
        p = np.exp((s - s.max()) / max(temperature, 1e-3))
        p /= p.sum()

        pts = self.grid.pts[:, :2]
        mu = (p[:, None] * pts).sum(axis=0)
        d = pts - mu
        cov = (p[:, None, None] * (d[:, :, None] * d[:, None, :])).sum(axis=0)

        # concentration: 1 - normalised entropy
        H = -np.sum(p * np.log(p + 1e-30))
        sharp = float(np.clip(1.0 - H / np.log(len(p)), 0.0, 1.0))

        return dict(xy=(float(mu[0]), float(mu[1])),
                    cov=cov,
                    map=self.grid.reshape(s),
                    peak=float(s.max()),
                    sharp=sharp)

    # -- estimator 2: regularised inversion --------------------------------

    def rti_inverse(self, y: np.ndarray, alpha: float = 1.0,
                    delta: float = 0.4, sigma_x: float = 1.0) -> np.ndarray:
        """
        Classic RTI:  x_hat = (W'W + alpha*C^-1)^-1 W' y

        with C an exponential spatial covariance C_pq = sigma_x^2 * exp(-|p-q|/delta),
        which enforces spatial smoothness and keeps the problem well posed even
        when it is underdetermined.

        The pseudo-inverse depends only on geometry, so it is computed once and
        cached. For a 15x12 grid that is a 180x180 solve — milliseconds.
        """
        if self.W is None:
            return np.zeros(self.grid.n)

        if self._pinv is None:
            P = self.grid.pts[:, :2]
            D = np.linalg.norm(P[:, None, :] - P[None, :, :], axis=2)
            C = (sigma_x ** 2) * np.exp(-D / max(delta, 1e-3))
            Cinv = np.linalg.pinv(C)
            A = self.W.T @ self.W + alpha * Cinv
            self._pinv = np.linalg.solve(A, self.W.T)

        y = np.asarray(y, dtype=float).ravel()
        if y.size != self.W.shape[0]:
            return np.zeros(self.grid.n)
        return np.maximum(self._pinv @ y, 0.0)


def posture_posterior(z_mean: float, z_std: float):
    """
    Three-class posture from a weakly observable height estimate.

    We deliberately do NOT expose continuous z. With coplanar nodes it is
    unobservable; with staggered nodes sigma_z is around 1 m in a 2.7 m room.
    That supports a ternary and nothing finer, so a ternary is what we report.

    Class centres: lying 0.3 m, seated 0.85 m, standing 1.55 m.
    """
    centres = {"lying": 0.30, "seated": 0.85, "standing": 1.55}
    s = max(z_std, 0.35)
    w = {k: float(np.exp(-0.5 * ((z_mean - c) / s) ** 2)) for k, c in centres.items()}
    tot = sum(w.values()) or 1.0
    return {k: v / tot for k, v in w.items()}
