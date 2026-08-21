"""
Constant-velocity Kalman tracker — with the bug RuView had, fixed.

WHAT WAS WRONG IN RuView (pose_tracker.rs:124-190)
--------------------------------------------------
Its predict() computed the position-velocity cross-covariance term

    let _cross_q = q * dt3 / 2.0;

and then threw it away with the comment "Simplified: only update diagonal".
covariance[3], [9] and [14] — the pos/vel cross terms — were initialised to
zero and never written again.

The consequence is not subtle. In a Kalman filter, velocity is only ever
corrected through the position-velocity cross-covariance: that block is what
tells the filter "this position innovation implies the velocity was wrong".
With it pinned at zero, the Kalman gain rows for velocity are identically
zero, so the velocity states can never update. The filter degenerates
mathematically into three independent 1-D exponential moving averages on
position. Prediction during a dropout is a frozen point, not an extrapolation.

THE CORRECT DISCRETE PROCESS NOISE
----------------------------------
For nearly-constant velocity with white acceleration noise of intensity q:

    Q = q * [ dt^4/4 * I3    dt^3/2 * I3 ]
            [ dt^3/2 * I3    dt^2   * I3 ]

The dt^3/2 off-diagonal blocks are the whole point. Drop them and you have
the RuView bug.
"""

import numpy as np


class KalmanCV:
    """
    State: [x, y, vx, vy].  Measurement: [x, y] from tomography, with the
    covariance the tomographic estimator actually reported — not a constant.
    """

    def __init__(self, q: float = 1.0, initial_pos=(0.0, 0.0)):
        self.q = float(q)              # accel noise, (m/s^2)^2. 0.5-1.5 for walking.
        self.x = np.array([initial_pos[0], initial_pos[1], 0.0, 0.0], dtype=float)
        self.P = np.diag([4.0, 4.0, 1.0, 1.0])
        self.initialised = False
        self.age = 0.0                 # seconds since last accepted update

    # ------------------------------------------------------------------

    def predict(self, dt: float):
        if dt <= 0:
            return
        dt = min(dt, 2.0)              # never extrapolate wildly after a gap

        F = np.array([
            [1, 0, dt, 0],
            [0, 1, 0, dt],
            [0, 0, 1,  0],
            [0, 0, 0,  1],
        ], dtype=float)

        dt2, dt3, dt4 = dt * dt, dt ** 3, dt ** 4
        # FULL Q — including the dt^3/2 cross terms RuView discarded.
        Q = self.q * np.array([
            [dt4 / 4, 0,       dt3 / 2, 0      ],
            [0,       dt4 / 4, 0,       dt3 / 2],
            [dt3 / 2, 0,       dt2,     0      ],
            [0,       dt3 / 2, 0,       dt2    ],
        ], dtype=float)

        self.x = F @ self.x
        self.P = F @ self.P @ F.T + Q
        self.age += dt

    def update(self, z, R):
        """
        z : (x, y) measurement
        R : 2x2 measurement covariance — pass the tomographic covariance, so
            a vague measurement is correctly trusted less. RuView used a
            hardcoded 0.08 m regardless of evidence.
        """
        z = np.asarray(z, dtype=float).ravel()[:2]
        R = np.asarray(R, dtype=float).reshape(2, 2)

        if not self.initialised:
            self.x[:2] = z
            self.P[:2, :2] = R
            self.initialised = True
            self.age = 0.0
            return

        H = np.array([[1, 0, 0, 0],
                      [0, 1, 0, 0]], dtype=float)

        y = z - H @ self.x
        S = H @ self.P @ H.T + R
        try:
            K = self.P @ H.T @ np.linalg.inv(S)
        except np.linalg.LinAlgError:
            return

        self.x = self.x + K @ y
        I = np.eye(4)
        # Joseph form: stays symmetric positive-definite under finite precision
        self.P = (I - K @ H) @ self.P @ (I - K @ H).T + K @ R @ K.T
        self.age = 0.0

    # ------------------------------------------------------------------

    @property
    def pos(self):
        return float(self.x[0]), float(self.x[1])

    @property
    def vel(self):
        return float(self.x[2]), float(self.x[3])

    @property
    def speed(self) -> float:
        return float(np.hypot(self.x[2], self.x[3]))

    @property
    def pos_cov(self) -> np.ndarray:
        return self.P[:2, :2].copy()

    @property
    def vel_sigma(self) -> float:
        """1-sigma uncertainty on the speed estimate, m/s."""
        return float(np.sqrt(max(self.P[2, 2] + self.P[3, 3], 1e-12) / 2.0))

    def is_moving(self, floor: float = 0.15, k: float = 2.0) -> bool:
        """
        Is the subject moving, in a way we can actually distinguish from zero?

        Comparing speed against a fixed threshold is wrong here, and it
        matters. A stationary person barely perturbs the links, so the
        tomographic fix is noisy, so the tracker's velocity estimate is noisy
        — measured jitter of a couple of metres over a few seconds, i.e. an
        apparent 0.5 m/s for someone standing perfectly still. A fixed
        threshold then declares "moving" forever and anything gated on it
        (respiration) never reports at all.

        So test for SIGNIFICANCE instead: the speed has to exceed both a
        physical floor and k sigma of its own uncertainty. When the fix is
        vague, sigma is large and we correctly refuse to claim motion.
        """
        if not self.initialised:
            return False
        return self.speed > max(floor, k * self.vel_sigma)

    def ellipse(self, k2: float = 5.991):
        """
        Confidence ellipse from the position covariance.

        k2 = 5.991 is the chi-square 95% quantile for 2 degrees of freedom.
        (For a 3-D ellipsoid you would use 7.815, 3 d.o.f.)

        Returns (semi_major, semi_minor, angle_rad).

        This is what the UI draws instead of a crisp dot. Rendering
        uncertainty honestly is the difference between a sensor and a prop.
        """
        C = self.pos_cov
        vals, vecs = np.linalg.eigh(C)
        vals = np.maximum(vals, 1e-9)
        order = np.argsort(vals)[::-1]
        vals, vecs = vals[order], vecs[:, order]
        a = float(np.sqrt(k2 * vals[0]))
        b = float(np.sqrt(k2 * vals[1]))
        ang = float(np.arctan2(vecs[1, 0], vecs[0, 0]))
        return a, b, ang
