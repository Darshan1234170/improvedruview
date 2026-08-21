"""
Frame alignment and loss accounting across the 3 receivers.

THE TRICK THIS SYSTEM IS BUILT ON: every receiver demodulates the SAME
broadcast frame from the illuminator, so their CSI snapshots are simultaneous
by physics. Alignment is therefore a JOIN on the transmitter's 802.11
sequence number — not clock synchronisation. Zero alignment error, by
construction. (RuView v2 spent a subsystem on ESP-NOW time sync and reached
~104 us; this sidesteps the problem entirely.)

Two practical wrinkles this module owns:

  1. The 802.11 sequence number is 12-bit — it wraps at 4096, every ~41 s at
     100 Hz. `SeqUnwrap` extends it to a monotonic 64-bit count. A node
     dropout longer than ~20 s makes the wrap ambiguous from the sequence
     alone, so the unwrapper cross-checks against the node's own t_rx_us
     interval: elapsed device time tells it how many wraps really passed.

  2. Loss accounting. Gaps in the unwrapped illuminator sequence are frames
     the RADIO missed (over-the-air loss); gaps in the node's own `seq`
     counter are frames the BACKHAUL lost (UDP drops). The distinction
     matters: the first says "RF problem", the second says "network/host
     problem", and the fix is different. tools/rate_probe.py reports both.
"""

from collections import defaultdict, deque

SEQ_MOD = 4096          # 12-bit 802.11 sequence space


class SeqUnwrap:
    """Extend a 12-bit wrapping sequence to a monotonic count, per stream."""

    def __init__(self, mod=SEQ_MOD):
        self.mod = int(mod)
        self._last_raw = None
        self._epoch = 0            # completed wraps
        self._last_t_us = None
        self._ema_dt_us = None     # smoothed inter-frame device time

    def update(self, raw_seq, t_rx_us=None):
        """Feed the raw 12-bit value (+ the node's device timestamp, us).
        Returns the unwrapped sequence."""
        raw_seq = int(raw_seq) % self.mod

        if self._last_raw is None:
            self._last_raw, self._last_t_us = raw_seq, t_rx_us
            return self._epoch * self.mod + raw_seq

        delta = raw_seq - self._last_raw

        if delta > self.mod // 2:
            # Apparent large FORWARD jump: a late/reordered frame from the
            # previous epoch. Attribute it there; do not move the tracker.
            return max(self._epoch - 1, 0) * self.mod + raw_seq

        wraps = 1 if delta < -self.mod // 2 else 0     # normal 4095 -> 0

        # Dropout disambiguation: the sequence alone cannot distinguish a
        # 1-frame step from (1 + k*4096) after a dropout longer than a wrap
        # period (~41 s at 100 Hz). The node's own device clock can: divide
        # the elapsed device time by the smoothed inter-frame interval to
        # recover how many whole wrap periods really passed.
        if (t_rx_us is not None and self._last_t_us is not None
                and self._ema_dt_us and self._ema_dt_us > 0):
            dt_us = t_rx_us - self._last_t_us
            seq_step = wraps * self.mod + delta
            if seq_step > 0 and dt_us > 0:
                implied = dt_us / self._ema_dt_us       # frames of real time
                missing = implied - seq_step
                extra = int(round(missing / self.mod))
                if extra > 0:
                    wraps += extra

        self._epoch += wraps

        # Track the typical inter-frame device time on small forward steps.
        if (t_rx_us is not None and self._last_t_us is not None
                and 0 < (wraps * self.mod + delta) <= 16):
            step = wraps * self.mod + delta
            dt1 = (t_rx_us - self._last_t_us) / step
            if 500 <= dt1 <= 1_000_000:                 # 1 Hz .. 2 kHz sane
                self._ema_dt_us = (dt1 if self._ema_dt_us is None
                                   else self._ema_dt_us + 0.05 * (dt1 - self._ema_dt_us))

        self._last_raw = raw_seq
        if t_rx_us is not None:
            self._last_t_us = t_rx_us
        return self._epoch * self.mod + raw_seq


class LinkStats:
    """Radio-loss and backhaul-loss accounting for one link."""

    def __init__(self):
        self.unwrap = SeqUnwrap()
        self.first_useq = None
        self.last_useq = None
        self.received = 0
        self.node_seq_last = None
        self.backhaul_lost = 0

    def update(self, rx_seq, node_seq, t_rx_us=None):
        useq = self.unwrap.update(rx_seq, t_rx_us)
        if self.first_useq is None:
            self.first_useq = useq
        self.last_useq = max(self.last_useq or useq, useq)
        self.received += 1

        if node_seq is not None:
            if (self.node_seq_last is not None
                    and node_seq > self.node_seq_last + 1):
                self.backhaul_lost += node_seq - self.node_seq_last - 1
            self.node_seq_last = max(self.node_seq_last or node_seq, node_seq)
        return useq

    @property
    def radio_loss(self):
        """Fraction of the illuminator's frames this radio missed."""
        if self.first_useq is None or self.last_useq is None:
            return 0.0
        span = self.last_useq - self.first_useq + 1
        if span <= 0:
            return 0.0
        return max(0.0, 1.0 - self.received / span)


class SnapshotJoiner:
    """
    Group per-node frames by unwrapped illuminator sequence into 3-way
    snapshots. Used by diagnostics and any estimator that needs strictly
    simultaneous cross-node views; the streaming pipeline itself is tolerant
    of arrival order and does not wait on this.

    A snapshot is emitted when all `expect` nodes have contributed, or when
    `timeout_s` has passed since its first frame (stragglers are then
    reported as missing rather than waited on forever).
    """

    def __init__(self, expect, timeout_s=0.05, max_pending=512):
        self.expect = set(expect)
        self.timeout_s = float(timeout_s)
        self.max_pending = int(max_pending)
        self._pend = {}         # useq -> {"t0": host_time, "frames": {node: frame}}
        self._order = deque()
        self.emitted = 0
        self.partial = 0

    def add(self, useq, node_id, frame, t_host):
        p = self._pend.get(useq)
        if p is None:
            p = self._pend[useq] = {"t0": t_host, "frames": {}}
            self._order.append(useq)
            if len(self._order) > self.max_pending:
                old = self._order.popleft()
                self._pend.pop(old, None)
        p["frames"][node_id] = frame

        if set(p["frames"]) >= self.expect:
            del self._pend[useq]
            self.emitted += 1
            return useq, p["frames"], True
        return None

    def flush(self, now):
        """Emit timed-out partial snapshots. Returns a list of
        (useq, frames, complete=False)."""
        out = []
        while self._order:
            useq = self._order[0]
            p = self._pend.get(useq)
            if p is None:
                self._order.popleft()
                continue
            if now - p["t0"] < self.timeout_s:
                break
            self._order.popleft()
            del self._pend[useq]
            self.partial += 1
            out.append((useq, p["frames"], False))
        return out


class AlignHub:
    """Per-link stats keyed the same way the rest of the host keys links."""

    def __init__(self):
        self.links = defaultdict(LinkStats)

    def update(self, frame):
        """frame: ruview.protocol.Frame (CSI type). Returns unwrapped seq."""
        st = self.links[frame.link]
        return st.update(frame.rx_seq, frame.seq, frame.t_rx_us)

    def report(self):
        return {
            link: dict(received=st.received,
                       radio_loss=round(st.radio_loss, 4),
                       backhaul_lost=st.backhaul_lost)
            for link, st in self.links.items()
        }
