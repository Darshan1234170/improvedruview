#!/usr/bin/env python3
"""
RuView-NextLevel — host application.

    python run.py                     # uses config.json next to this file
    python run.py --config my.json
    python run.py --record out.jsonl  # also log every frame for later

Then open http://localhost:8080

Pipeline
--------
    UDP :5566 ──► parse ──► per-link ring buffers
                    │
                    ├─► WiDetect (motion)  ─┐
                    ├─► static mean-shift  ─┴► presence (OR) + confidence
                    ├─► link z-energy ─► tomography ─► Kalman ─► position+zone
                    ├─► VitalsBank    ─► breathing BPM   (motion-gated)
                    └─► FeatureExtractor ─► count 0/1/2/3+

Derived from the Plug-and-Play RuView host (proven on the 2-node rig), with:
  * breathing resurrected for 3 links (ruview/breathing.py — corroboration,
    autocorr cross-check, motion gate, ghost-lock guard)
  * static-presence mean-shift channel (ruview/staticpresence.py)
  * occupancy count with an honest untrained fallback (ruview/count.py)
  * seq-join loss accounting (ruview/align.py)
  * zone output — the resolution 3 links honestly support
  * the illuminator-MAC bug fixed: frames from a foreign transmitter are
    DROPPED from the tomography rather than silently assigned the
    illuminator's position (the old line-519 `tx = a if cond else a` bug)

Everything the UI shows is derived from a measurement. When there is no
evidence, confidence goes to zero and the UI visibly degrades. On multi-
occupancy the single-person tracker SUSPENDS instead of averaging two people
into one phantom.
"""

import argparse
import json
import os
import socket
import sys
import threading
import time
from collections import defaultdict, deque

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ruview import (protocol, detect, tomography, tracker, server, timing,  # noqa: E402
                    breathing, staticpresence, align, features, count)

HERE = os.path.dirname(os.path.abspath(__file__))

_SWITCH_INTERVAL = float(os.environ.get("RV_SWITCH_INTERVAL", "0") or 0)
if _SWITCH_INTERVAL > 0:
    sys.setswitchinterval(_SWITCH_INTERVAL)

STEP_HZ = 200.0        # fast path ceiling (presence, micro-motion)
FULL_HZ = 50.0         # tomography / tracking / heatmap
TICK_HZ = 10.0         # features + count
VITALS_HZ = 1.0        # breathing estimate refresh


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


class LinkDisturbance:
    """RMS deviation of the normalised amplitude vector from a slow baseline.
    Unbounded — the tomography needs amplitude, not the saturating psi."""

    def __init__(self, alpha=0.002):
        self.alpha = float(alpha)
        self.mean = None

    def update(self, csi, adapt=True):
        a = np.abs(np.asarray(csi)).astype(np.float64)
        if a.size == 0:
            return 0.0
        m = a.mean()
        if m <= 0:
            return 0.0
        a = a / m
        if self.mean is None or self.mean.shape != a.shape:
            self.mean = a.copy()
            return 0.0
        dev = float(np.sqrt(np.mean((a - self.mean) ** 2)))
        if adapt:
            self.mean = (1.0 - self.alpha) * self.mean + self.alpha * a
        return dev


class LinkScale:
    """z-score each link against its own quiet variability so links fuse in
    common units."""

    def __init__(self, alpha=0.01):
        self.alpha = float(alpha)
        self.mean = None
        self.var = None

    def update(self, e, adapt=True):
        e = float(e)
        if self.mean is None:
            self.mean, self.var = e, max(e * e, 1e-12)
            return 0.0
        sd = max(np.sqrt(self.var), 1e-9)
        z = (e - self.mean) / sd
        if adapt:
            d = e - self.mean
            self.mean += self.alpha * d
            self.var = (1.0 - self.alpha) * self.var + self.alpha * d * d
        return max(0.0, float(z))


class Hub:
    def __init__(self, cfg, record_path=None):
        self.cfg = cfg
        self.state = server.State()
        self.lock = threading.Lock()

        room = cfg["room"]
        self.room_id = cfg.get("room_id", "room")
        self.state.update(room={"w": room["width"], "d": room["depth"],
                                "h": room["height"]},
                          status="waiting for nodes")

        # -- geometry ------------------------------------------------------
        self.nodes = {int(k): v for k, v in cfg["nodes"].items()
                      if not k.startswith("_") and isinstance(v, dict)}
        self.illum = cfg["illuminator"]
        self.illum_mac = self.illum["mac"].lower()
        self._mac_auto = self.illum_mac in ("", "00:00:00:00:00:00")
        self.foreign_frames = 0

        g = cfg.get("tomography", {})
        self.grid = tomography.Grid(room["width"], room["depth"],
                                    cell=g.get("cell", 0.3),
                                    target_z=g.get("target_z", 1.1))
        self.tomo = tomography.Tomography(self.grid,
                                          lambda_rti=g.get("lambda_rti", 0.6))

        # -- zones ---------------------------------------------------------
        z = cfg.get("zones", {})
        self.zone_nx = int(z.get("nx", 3))
        self.zone_ny = int(z.get("ny", 2))
        self.zone_trail = deque(maxlen=40)

        # -- estimators ----------------------------------------------------
        d = cfg.get("detect", {})
        self.det_window = int(d.get("window", 256))
        self.det_pfa = float(d.get("pfa", 1e-3))
        self.detectors = {}
        # Exit hysteresis (docs/ARCHITECTURE.md §7: enter 1 window, exit 30 s
        # below threshold AND no breathing lock). A still person fades from
        # the motion statistic — arXiv 2002.05770 — so raw presence is
        # LATCHED: it clears only after exit_hold_s with no motion, no
        # static-channel shift and no breathing lock. An active breathing
        # lock refreshes the latch outright: a locked chest IS presence.
        self.exit_hold_s = float(d.get("exit_hold_s", 8.0))
        self._presence_last_raw = 0.0
        # The DRAWN human is gated on recent RAW evidence within this window,
        # NOT the presence latch — so it fades out ~1.5 s after you actually
        # leave, instead of lingering/blinking on a stale tomography peak.
        self.marker_hold_s = float(d.get("marker_hold_s", 1.5))
        self._raw_last = 0.0

        v = cfg.get("vitals", {})
        self.vitals = breathing.VitalsBank(window_s=v.get("window_s", 30.0),
                                           refresh_s=1.0 / VITALS_HZ)
        self.gate = breathing.MotionGate(
            quiet_s=v.get("quiet_s", 10.0),
            micro_gate=v.get("micro_gate", 6.0),
            close_s=v.get("close_s", 0.5))
        self.breath = dict(bpm=0.0, confidence=0.0, status="no-lock",
                           link="", acf_bpm=0.0, per_link={})

        sp = cfg.get("static_presence", {})
        base_path = sp.get("baseline",
                           os.path.join(HERE, "data", "baseline.npz"))
        self.static = staticpresence.StaticPresence(
            baseline_path=base_path, z_gate=sp.get("z_gate", 1.5))

        csi_nodes = [nid for nid, m in self.nodes.items()
                     if m.get("type", "csi") == "csi"]
        self.features = features.FeatureExtractor(csi_nodes)
        c = cfg.get("count", {})
        self.counter = count.CountEstimator(
            model_path=c.get("model", os.path.join(HERE, "data",
                                                   "count_model.joblib")),
            room_id=self.room_id)

        self.kf = tracker.KalmanCV(q=cfg.get("tracker", {}).get("q", 1.0))
        self.last_track_t = None

        self.align = align.AlignHub()

        # -- buffers -------------------------------------------------------
        self.link_energy = defaultdict(lambda: deque(maxlen=200))
        self.link_dist = {}
        self.link_scale = {}
        self.link_dt = {}
        self.link_rate = {}
        self.link_count = {}
        self.link_last = {}
        self.node_seen = {}
        self.node_health = {}
        self.frames_total = 0
        self._rate_t = None
        self._rate_frames = 0
        self._rate_ema = 0.0

        self._inbox = []
        self._max_batch = 3000
        self.dropped_backlog = 0
        self.data_ready = timing.Signal()

        self.lat_ms = deque(maxlen=512)
        self.step_ms = deque(maxlen=512)
        self.full_ms = deque(maxlen=256)
        self.micro = 0.0
        self.micro_trace = deque(maxlen=240)

        self.sim_source = False       # frames arriving from localhost
        self._sim_seen = 0.0

        self.record = open(record_path, "w", encoding="utf-8") if record_path else None

    # -- helpers -----------------------------------------------------------

    def node_pos(self, node_id):
        n = self.nodes.get(node_id)
        return None if n is None else np.array(n["pos"], dtype=float)

    def _detector(self, link):
        if link not in self.detectors:
            self.detectors[link] = detect.WiDetect(window=self.det_window,
                                                   pfa=self.det_pfa)
        return self.detectors[link]

    def zone_of(self, x, y):
        room = self.cfg["room"]
        ix = int(np.clip(x / room["width"] * self.zone_nx, 0, self.zone_nx - 1))
        iy = int(np.clip(y / room["depth"] * self.zone_ny, 0, self.zone_ny - 1))
        return f"{chr(ord('A') + ix)}{iy + 1}"

    # -- ingest ------------------------------------------------------------

    def on_frame(self, f, from_localhost=False):
        """UDP thread. Hand over only; all DSP happens in _drain()."""
        if from_localhost:
            self._sim_seen = f.t_host
        with self.lock:
            was_empty = not self._inbox
            self._inbox.append(f)
        if was_empty:
            self.data_ready.notify()

    def _drain(self):
        with self.lock:
            batch = self._inbox
            self._inbox = []
        if len(batch) > self._max_batch:
            self.dropped_backlog += len(batch) - self._max_batch
            batch = batch[-self._max_batch:]
        if batch:
            self.lat_ms.append((time.time() - batch[0].t_host) * 1000.0)
        for f in batch:
            self._process(f)

    def _process(self, f):
        self.frames_total += 1
        self.node_seen[f.node_id] = f.t_host

        if f.frame_type == protocol.TYPE_HEALTH:
            self.node_health[f.node_id] = f.health
            return

        if self.record:
            rec = {"t": f.t_host, "node": f.node_id, "type": f.frame_type,
                   "t_rx_us": f.t_rx_us, "mac": f.tx_mac, "rx_seq": f.rx_seq,
                   "rssi": f.rssi, "psi": f.motion_stat}
            if f.csi is not None:
                rec["re"] = np.real(f.csi).astype(int).tolist()
                rec["im"] = np.imag(f.csi).astype(int).tolist()
            self.record.write(json.dumps(rec) + "\n")

        # ---- illuminator MAC discipline (the old line-519 bug, fixed) ----
        # Adopt the first-seen transmitter when configured all-zero (router
        # mode fills the BSSID in on-device the same way). After that, a
        # frame from any OTHER transmitter must NOT be fused as if it came
        # from the illuminator's position — count it and drop it.
        if f.frame_type == protocol.TYPE_CSI:
            if self._mac_auto:
                self.illum_mac = f.tx_mac
                self._mac_auto = False
                print(f"[host] illuminator MAC adopted from first frame: "
                      f"{self.illum_mac}")
            elif f.tx_mac != self.illum_mac:
                self.foreign_frames += 1
                return

        link = f.link

        # Measure the per-link rate from the DEVICE timestamp (t_rx_us,
        # esp_timer on the node), never host arrival time. The UDP reader
        # drains the socket in bursts under GIL contention, so host arrival
        # intervals jitter by milliseconds — rv_protocol.h's header comment
        # warns about exactly this, and the first version of this file made
        # the mistake anyway: the warm-up EMA started ~15% off and every BPM
        # inherited the bias (17.3 reported against a 15.0 truth in the
        # smoke test). Average the INTERVAL, then invert (Jensen).
        prev = self.link_last.get(link)
        if prev is not None:
            dt = (f.t_rx_us - prev.t_rx_us) / 1e6
            if 0.0005 < dt < 1.0:
                old = self.link_dt.get(link)
                self.link_dt[link] = dt if old is None else old + 0.02 * (dt - old)
                self.link_rate[link] = 1.0 / self.link_dt[link]
        self.link_count[link] = self.link_count.get(link, 0) + 1
        self.link_last[link] = f

        if f.frame_type == protocol.TYPE_CSI and f.csi is not None:
            self.align.update(f)

            det = self._detector(link)
            det.update(f.csi)

            if link not in self.link_dist:
                self.link_dist[link] = LinkDisturbance()
                self.link_scale[link] = LinkScale()
            raw_e = self.link_dist[link].update(f.csi, adapt=not det.present)
            self.link_energy[link].append(
                self.link_scale[link].update(raw_e, adapt=not det.present))

            # static-presence profile (cheap EMA; adapts nothing by itself)
            self.static.update(link, f.csi)

            # breathing: push always (cheap); the gate suspends ESTIMATES,
            # and gate closure resets the buffers. Wait for the rate
            # measurement to SETTLE before the first push — the estimator is
            # constructed with fs, and an estimator built on a warm-up EMA
            # carries the error for its whole life (see rate comment above).
            fs = self.link_rate.get(link, 0.0)
            if fs > 0 and self.link_count.get(link, 0) >= 50:
                self.vitals.push(link, f.csi, fs)

            # count features
            micro = (det.psi / det.eta) if (det.eta > 0 and det.warmed_up) else 0.0
            self.features.push(f.node_id, f.t_host, f.csi, f.rssi, micro)

        elif f.frame_type == protocol.TYPE_RSSI:
            buf = self.link_energy[link]
            hist = getattr(self, "_rssi_hist", None)
            if hist is None:
                hist = self._rssi_hist = defaultdict(lambda: deque(maxlen=64))
            hist[link].append(float(f.rssi))
            if len(hist[link]) >= 16:
                if link not in self.link_scale:
                    self.link_scale[link] = LinkScale()
                quiet = not any(d.present for d in self.detectors.values())
                buf.append(self.link_scale[link].update(
                    float(np.std(hist[link])), adapt=quiet))

    # -- processing --------------------------------------------------------

    def step(self, full=True, tick=False):
        """
        full=False -> drain, detect, publish presence (every fast tick)
        full=True  -> + tomography, tracking, heatmap, warnings
        tick=True  -> + features/count and breathing refresh (10 Hz / 1 Hz)
        """
        self._drain()
        now = time.time()

        # ---- FAST PATH: presence (motion channel) + micro-motion ---------
        presence_motion = False
        conf = 0.0
        micro = 0.0
        for link, det in self.detectors.items():
            last = self.link_last.get(link)
            if last is None or now - last.t_host > 3.0:
                continue
            if det.present:
                presence_motion = True
            conf = max(conf, det.confidence())
            if det.eta > 0 and det.warmed_up:
                micro = max(micro, det.psi / det.eta)
        self.micro = micro
        self.micro_trace.append(round(micro, 4))

        # ---- static-presence channel, OR-fused ---------------------------
        static_z = self.static.zmax()
        static_on = self.static.enabled and static_z is not None \
            and static_z >= self.static.z_gate
        raw_presence = presence_motion or static_on
        if static_on:
            conf = max(conf, min(1.0, static_z / (3.0 * self.static.z_gate)))

        # ---- exit-hysteresis latch ---------------------------------------
        breathing_lock = (self.breath.get("confidence", 0.0) > 0.25
                          and self.breath.get("bpm", 0.0) > 0)
        if raw_presence:
            self._raw_last = now
        if raw_presence or breathing_lock:
            self._presence_last_raw = now
        presence = (raw_presence
                    or (self._presence_last_raw > 0
                        and now - self._presence_last_raw < self.exit_hold_s))
        if presence and not raw_presence:
            # held by the latch: confidence decays but is not slammed to 0 —
            # a still person near the Fresnel null is the expected cause
            conf = max(conf, 0.15 if breathing_lock else 0.08)

        # Smooth 0..1 the UI uses to FADE the human in/out (no hard blink).
        # Driven by recent RAW evidence, so it reaches 0 shortly after you
        # leave even while the presence flag is still latched.
        presence_level = (1.0 if raw_presence
                          else max(0.0, 1.0 - (now - self._raw_last)
                                   / self.marker_hold_s))

        if not full:
            self.state.update(
                presence=bool(presence),
                presence_level=round(float(presence_level), 3),
                confidence=float(conf),
                micro_motion=float(micro),
                micro_trace=list(self.micro_trace),
                frames=int(self.frames_total),
            )
            return

        links, energies, warns = [], [], []
        illum_pos = np.array(self.illum["pos"], dtype=float)

        for link, buf in self.link_energy.items():
            if not buf:
                continue
            last = self.link_last.get(link)
            if last is None or now - last.t_host > 3.0:
                continue
            rx = self.node_pos(last.node_id)
            if rx is None:
                warns.append(f"node {last.node_id} not in config.json")
                continue
            # Only illuminator-sourced links reach here (_process drops
            # foreign MACs), so the TX endpoint is the illuminator.
            links.append((link, illum_pos, rx))
            k = min(4, len(buf))
            energies.append(sum(buf[-1 - i] for i in range(k)) / k)

        n_csi = sum(1 for l, _, _ in links if l in self.detectors)

        MIN_LINKS_FOR_POSITION = 3
        result = dict(xy=None, cov=None, peak=0.0, sharp=0.0,
                      map=np.zeros((self.grid.nx, self.grid.ny)))
        pos_mode = "none"
        if len(links) >= 2:
            self.tomo.set_links(links)
            result = self.tomo.estimate(np.array(energies))
            if len(links) >= MIN_LINKS_FOR_POSITION:
                pos_mode = "full"
            else:
                pos_mode = "ridge"
                result["xy"] = None
                result["cov"] = None

        # ---- 10 Hz tick: count + breathing -------------------------------
        if tick:
            vec = self.features.vector(now, self.link_rate)
            self.counter.update(vec, presence, conf)

            # Gate on the micro statistic ONLY. The Kalman's is_moving was
            # tried here and removed: during a still period the tomography
            # fix wanders metres (a faded person gives it nothing to lock
            # onto), the apparent speed spikes, and the gate slams shut in a
            # feedback loop — found in the smoke test. Walking always drives
            # micro to 10-50x threshold, so micro alone catches real motion.
            gated = self.gate.update(micro, False, now)
            # On every NEW gate closure drop the analysis windows, so a gait
            # harmonic can never linger in them (issue #1422 semantics).
            if self.gate.closed_events > getattr(self, "_gate_acked", 0):
                self.vitals.reset()
                self._gate_acked = self.gate.closed_events

            if gated or not presence or self.counter.count >= 2:
                # suspended: motion, empty room, or multiple people
                reason = ("motion" if gated else
                          "multi-person" if self.counter.count >= 2 else "empty")
                self.breath = dict(bpm=0.0, confidence=0.0,
                                   status=f"suspended ({reason})",
                                   link="", acf_bpm=0.0, waveform=[],
                                   per_link=self.breath.get("per_link", {}))
            else:
                b = self.vitals.best()
                self.breath = dict(bpm=round(b["bpm"], 1),
                                   confidence=round(b["confidence"], 2),
                                   status=b["status"], link=b["link"],
                                   acf_bpm=round(b["acf_bpm"], 1),
                                   waveform=b["waveform"],
                                   per_link=b["per_link"])

        # ---- tracking (suspends on multi-occupancy) ----------------------
        multi = self.counter.count >= 2
        dt = 0.0 if self.last_track_t is None else (now - self.last_track_t)
        self.last_track_t = now

        # Reset the filter after sustained absence: left to itself it
        # freewheels its last velocity and the (hidden) coordinate drifts
        # out of the room — seen at (11.8, -3.6) in a 5x4 m room during the
        # smoke test. A fresh track on the next entry beats a stale one.
        if presence:
            self._presence_gone_since = None
        else:
            if getattr(self, "_presence_gone_since", None) is None:
                self._presence_gone_since = now
            elif (now - self._presence_gone_since > 5.0
                  and self.kf.initialised):
                self.kf = tracker.KalmanCV(
                    q=self.cfg.get("tracker", {}).get("q", 1.0))

        if dt > 0:
            self.kf.predict(dt)

        if (pos_mode == "full" and presence and not multi
                and result["xy"] is not None and result["sharp"] > 0.05):
            # Outlier gate: a real walk moves <~0.3 m per 10 Hz step; a
            # metre-plus jump is a noise peak in the sparse 3-link tomography,
            # not a person. Rejecting it kills the "marker leaping around the
            # room" jitter the live view showed. First fix after a reset is
            # ungated (nothing to jump from).
            z = result["xy"]
            jump = (float(np.hypot(z[0] - self.kf.x[0], z[1] - self.kf.x[1]))
                    if self.kf.initialised else 0.0)
            if jump < 2.0:
                C = result["cov"] + np.eye(2) * (0.20 ** 2)
                self.kf.update(result["xy"], C)

        zone = None
        if multi:
            pos_mode = "multi"
            pos, ell = None, None
        elif (pos_mode == "full" and self.kf.initialised
              and (now - self._raw_last) < self.marker_hold_s):
            # Draw the human ONLY while there is RECENT raw evidence (motion
            # or empty-room mean-shift), never during the long presence
            # latch. This is the "ghost after I leave" fix: the marker fades
            # out ~1.5 s after real evidence stops, instead of lingering and
            # blinking on a stale, wandering tomography peak.
            pos, ell = self.kf.pos, self.kf.ellipse()
            zone = self.zone_of(pos[0], pos[1])
            if not self.zone_trail or self.zone_trail[-1][1] != zone:
                self.zone_trail.append((round(now, 1), zone))
        else:
            pos, ell = None, None

        posture = tomography.posture_posterior(1.1, 1.0)

        # ---- rate --------------------------------------------------------
        rate = self._rate_ema
        if self._rate_t is not None:
            dtr = now - self._rate_t
            if dtr >= 0.5:
                inst = (self.frames_total - self._rate_frames) / dtr
                self._rate_ema = (0.7 * self._rate_ema + 0.3 * inst
                                  if self._rate_ema > 0 else inst)
                rate = self._rate_ema
                self._rate_t, self._rate_frames = now, self.frames_total
        else:
            self._rate_t, self._rate_frames = now, self.frames_total

        # ---- warnings ----------------------------------------------------
        active = [nid for nid, t in self.node_seen.items() if now - t < 5.0]
        if not active:
            warns.append("no nodes reporting — check firmware config and IP")
        elif n_csi == 0:
            warns.append("nodes are reporting but no CSI frames yet")
        if self.dropped_backlog:
            warns.append(f"shed {self.dropped_backlog} frames to keep up")
        if self.foreign_frames:
            warns.append(f"{self.foreign_frames} frames from a foreign "
                         f"transmitter were dropped — check RV_ILLUMINATOR_MAC")
        if not self.static.enabled:
            warns.append("no empty-room baseline — still-person detection "
                         "degraded. Run tools/baseline_capture.py")
        if not self.counter.trained:
            warns.append("count model untrained: counting is 0 vs 1+ only. "
                         "Record sessions and run count_train.py")
        elif self.counter.stale_room:
            warns.append("count model was trained for a DIFFERENT room — "
                         "retrain here before trusting counts")
        if active and pos_mode == "ridge":
            warns.append("2 links: likelihood ridge only. A third receiver "
                         "turns this into coordinates.")
        elif active and pos_mode == "none" and n_csi:
            warns.append("1 link: presence and motion only.")

        self.sim_source = (now - self._sim_seen) < 5.0

        nodes_out = {}
        for nid, meta in self.nodes.items():
            fs_of_node = [r for l, r in self.link_rate.items()
                          if self.link_last.get(l) is not None
                          and self.link_last[l].node_id == nid]
            nodes_out[str(nid)] = {
                "name": meta.get("name", f"N{nid}"),
                "pos": meta["pos"],
                "type": meta.get("type", "csi"),
                "alive": bool(now - self.node_seen.get(nid, 0) < 5.0),
                "health": self.node_health.get(nid, ""),
                "fs": round(float(np.median(fs_of_node)), 1) if fs_of_node else 0.0,
            }

        hm = result["map"]
        hm = (hm / hm.max()).tolist() if hm.size and hm.max() > 0 else hm.tolist()

        self.state.update(
            status="live" if active else "waiting for nodes",
            source="SIM" if self.sim_source else "LIVE",
            nodes=nodes_out,
            links=[{"name": l, "tx": tx.tolist(), "rx": rx.tolist(),
                    "energy": float(e)}
                   for (l, tx, rx), e in zip(links, energies)],
            presence=bool(presence),
            presence_motion=bool(presence_motion),
            presence_static=bool(static_on),
            static_z=round(float(static_z), 2) if static_z is not None else None,
            confidence=float(conf),
            presence_level=round(float(presence_level), 3),
            position=None if pos is None else [pos[0], pos[1]],
            ellipse=None if ell is None else [ell[0], ell[1], ell[2]],
            speed=float(self.kf.speed) if self.kf.initialised else 0.0,
            posture=posture,
            heatmap=hm,
            grid={"nx": self.grid.nx, "ny": self.grid.ny,
                  "w": self.grid.width, "d": self.grid.depth},
            position_mode=pos_mode,
            zone=zone,
            zone_trail=[list(z) for z in self.zone_trail],
            zone_grid={"nx": self.zone_nx, "ny": self.zone_ny},
            n_links=len(links),
            rate_hz=float(rate),
            fs_per_link=float(np.median(list(self.link_rate.values())))
                        if self.link_rate else 0.0,
            frames=int(self.frames_total),
            warnings=warns,
            peak=float(result["peak"]),
            sharp=float(result["sharp"]),
            breathing=dict(
                {k: v for k, v in self.breath.items() if k != "waveform"},
                waveform=[round(float(v), 4) for v in np.asarray(
                    self.breath.get("waveform", []), dtype=float).ravel()[-120:]]),
            count=self.counter.count,
            count_label=self.counter.label,
            count_conf=round(self.counter.confidence, 2),
            count_status=self.counter.status,
            link_stats=self.align.report(),
        )

    def close(self):
        if self.record:
            self.record.close()


# ---------------------------------------------------------------------------

def open_udp(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    try:
        s.bind(("0.0.0.0", port))
    except OSError as e:
        print(f"\nFATAL: cannot bind UDP port {port}: {e}")
        print("Almost always another copy of run.py is already running.")
        sys.exit(2)
    s.settimeout(0.5)
    return s


def udp_loop(hub, sock, port, stop):
    print(f"[host] listening for RVF2 frames on UDP :{port}")
    while not stop.is_set():
        try:
            data, addr = sock.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            break
        f = protocol.parse(data, t_host=time.time())
        if f is not None:
            hub.on_frame(f, from_localhost=addr[0].startswith("127."))
    sock.close()


def main():
    ap = argparse.ArgumentParser(description="RuView-NextLevel host")
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    ap.add_argument("--record", default=None)
    args = ap.parse_args()

    cfg = load_config(args.config)
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    hub = Hub(cfg, record_path=args.record)

    web_dir = os.path.join(HERE, "web_v2")   # epic honest dashboard (web/ kept as fallback)
    http_port = int(cfg.get("http_port", 8080))
    udp_port = int(cfg.get("udp_port", 5566))

    sock = open_udp(udp_port)
    stop = threading.Event()
    t = threading.Thread(target=udp_loop, args=(hub, sock, udp_port, stop),
                         daemon=True)
    t.start()
    server.serve(hub.state, web_dir, http_port)

    print()
    print("=" * 62)
    print("  RuView-NextLevel — host running")
    print("=" * 62)
    print(f"  dashboard : http://localhost:{http_port}")
    print(f"  udp port  : {udp_port}")
    print(f"  room      : {cfg['room']['width']} x {cfg['room']['depth']} m  "
          f"('{cfg.get('room_id', 'room')}')")
    print(f"  nodes     : {len(hub.nodes)} configured")
    print(f"  baseline  : {'loaded' if hub.static.enabled else 'MISSING (run tools/baseline_capture.py)'}")
    print(f"  count     : {hub.counter.status}")
    if args.record:
        print(f"  recording : {args.record}")
    print("=" * 62)
    print("  Ctrl-C to stop")
    print()

    pacer = timing.Pacer(STEP_HZ)
    if not timing.hires_available():
        print("  ! no high-resolution timer; loop rate capped near 60 Hz")

    try:
        last_print = 0.0
        seen = 0
        next_full = 0.0
        next_tick = 0.0
        while True:
            seen = hub.data_ready.wait(seen, timeout=0.25)
            t0 = time.perf_counter()
            do_full = t0 >= next_full
            do_tick = t0 >= next_tick
            if do_full:
                next_full = t0 + 1.0 / FULL_HZ
            if do_tick:
                next_tick = t0 + 1.0 / TICK_HZ
            hub.step(full=do_full, tick=do_tick)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            (hub.full_ms if do_full else hub.step_ms).append(dt_ms)
            pacer.wait()

            now = time.time()
            if now - last_print > 5.0:
                s = hub.state.snapshot()
                pos = s["position"]
                br = s.get("breathing", {})
                print(f"[host] {s['frames']:>7} fr  {s['rate_hz']:5.0f} Hz  "
                      f"{s.get('fs_per_link', 0):5.1f} Hz/link  "
                      f"presence={'YES' if s['presence'] else ' no'}  "
                      f"count={s.get('count_label', '?')}  "
                      f"bpm={br.get('bpm', 0):4.1f} ({br.get('status', '')})  "
                      f"pos={'(%.2f, %.2f) %s' % (pos[0], pos[1], s.get('zone') or '') if (pos and s['presence']) else '  --  '}")
                for w in s["warnings"]:
                    print(f"       ! {w}")
                last_print = now
    except KeyboardInterrupt:
        print("\n[host] stopping")
    finally:
        stop.set()
        pacer.close()
        hub.close()


if __name__ == "__main__":
    main()
