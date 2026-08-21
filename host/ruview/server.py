"""
Tiny HTTP + Server-Sent-Events server. Standard library only.

Why SSE and not WebSockets: the data flow here is entirely server -> browser,
SSE is one line in the browser (`new EventSource('/stream')`), and it needs no
third-party package. Fewer dependencies, less to go wrong, and you can read
the whole transport in this file.
"""

import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import timing

# Frames per second pushed to the browser. 60 matches a typical display
# refresh; past that the browser coalesces them and the extra JSON is burned
# for nothing. This is a ceiling — see the SSE loop.
SSE_HZ = 60.0


class State:
    """Thread-safe snapshot of everything the UI needs."""

    def __init__(self):
        self._lock = threading.Lock()
        # Bumped on every update() so SSE streams can block until there is
        # genuinely something new, instead of polling on a timer. See
        # ruview/timing.Signal for why this is versioned rather than a bare
        # Event (lost-wakeup race at high rates).
        self.changed = timing.Signal()
        self._json = None            # cache, invalidated on update
        self._d = {
            "t": 0.0,
            "status": "starting",
            "nodes": {},
            "links": [],
            "presence": False,
            "confidence": 0.0,
            "position": None,
            "position_mode": "none",
            "n_links": 0,
            "ellipse": None,
            "speed": 0.0,
            "posture": {"standing": 0.34, "seated": 0.33, "lying": 0.33},
            # Motion statistic in units of its own analytic threshold, plus a
            # rolling trace of it. This replaced breathing_bpm/breathing_conf/
            # waveform — dead keys were still being serialised to every client
            # 60 times a second after the estimator behind them was removed.
            "micro_motion": 0.0,
            "micro_trace": [],
            "heatmap": [],
            "grid": {"nx": 0, "ny": 0, "w": 0.0, "d": 0.0},
            "room": {"w": 6.0, "d": 5.0, "h": 2.7},
            "rate_hz": 0.0,
            "fs_per_link": 0.0,
            "frames": 0,
            "warnings": [],
        }

    def update(self, **kw):
        with self._lock:
            self._d.update(kw)
            self._d["t"] = time.time()
            self._json = None
        self.changed.notify()

    def snapshot(self):
        with self._lock:
            return dict(self._d)

    def json(self):
        """
        Serialised state, cached until the next update().

        The heatmap alone is nx*ny floats and json.dumps is not free. With N
        browser tabs open, every tab was serialising the SAME dict
        independently, N times per frame. Caching makes the cost per update
        rather than per update per client, which is what it always should
        have been.
        """
        with self._lock:
            if self._json is None:
                self._json = json.dumps(self._d, separators=(",", ":"),
                                        default=float)
            return self._json


def make_handler(state: State, web_dir: str):

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        # keep the console readable
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, ctype, body: bytes, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]

            if path == "/stream":
                return self._sse()

            if path == "/api/state":
                return self._send(200, "application/json",
                                  state.json().encode("utf-8"))

            if path in ("/", "/index.html"):
                path = "/index.html"

            fp = os.path.normpath(os.path.join(web_dir, path.lstrip("/")))
            if not fp.startswith(os.path.normpath(web_dir)) or not os.path.isfile(fp):
                return self._send(404, "text/plain", b"not found")

            ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
            with open(fp, "rb") as f:
                return self._send(200, ctype, f.read())

        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            # Push on CHANGE, ceiling at SSE_HZ. Was a flat time.sleep(0.1),
            # i.e. 10 Hz polling, which put 0-100 ms of pure latency between
            # a computed result and the browser seeing it — on top of the same
            # again in the main loop. Half the end-to-end delay in this system
            # was two sleep() calls.
            #
            # The pacer is a CEILING, not a clock: if the host updates at
            # 200 Hz we emit at SSE_HZ, and if it updates at 3 Hz we emit at
            # 3 Hz and sleep the rest. No fixed-rate spinning either way.
            pacer = timing.Pacer(SSE_HZ)
            seen = 0
            try:
                while True:
                    seen = state.changed.wait(seen, timeout=0.5)
                    payload = state.json()      # cached; encoded once per update
                    self.wfile.write(b"data: " + payload.encode("utf-8") + b"\n\n")
                    self.wfile.flush()
                    pacer.wait()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            finally:
                pacer.close()

    return Handler


def serve(state: State, web_dir: str, port: int = 8080):
    """Start the HTTP server on a daemon thread. Returns the server object."""
    handler = make_handler(state, web_dir)
    httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd
