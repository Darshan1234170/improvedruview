"""
Timing primitives. This module exists because of one measurement.

    >>> time.sleep(0.005)    # asked for 5 ms
    15.94 ms                 # got 16

Windows' default timer resolution is 15.6 ms, and every waiting primitive in
the standard library inherits it — `time.sleep`, `Event.wait(timeout)`,
`Condition.wait(timeout)`. Measured on this machine:

    sleep(0.001) -> 15.89 ms      Event.wait(0.002) -> 15.56 ms
    sleep(0.005) -> 15.94 ms      Event.wait(0.005) -> 15.94 ms
    sleep(0.010) -> 15.94 ms      Event.wait(0.010) -> 15.55 ms
    sleep(0.020) -> 31.75 ms

Note sleep(0.020) -> 31.75. It does not round, it quantises to whole 15.6 ms
ticks — so asking for anything under 15.6 ms gets you 15.6, and asking for
20 ms gets you 31.7. You cannot build a 200 Hz loop out of it at all.

`timeBeginPeriod(1)` is the classic fix and it did NOT work here (still 15.9 ms
after the call). Since Windows 10 2004 the scheduler no longer honours it the
way it used to. So we use the two things that DO work:

  Pacer  -- CreateWaitableTimerEx with CREATE_WAITABLE_TIMER_HIGH_RESOLUTION
            (Windows 10 1803+). Measured 2.52 / 5.51 / 10.52 ms for requests
            of 2 / 5 / 10 ms: accurate to about half a millisecond.

  Signal -- a plain threading.Event, but only ever waited on WITHOUT relying
            on its timeout for pacing. Event.set() -> wake was measured at
            116 us median, 215 us p95. Kernel event signalling is not subject
            to timer quantisation; only the *timeout* path is.

The division of labour that falls out of those two numbers, and which the
whole host loop is built on:

    events pace on DATA          (116 us, instant, zero CPU while idle)
    timers pace on RATE          (0.5 ms accurate, bounds the work rate)

Never use a timeout to pace. Use it only as a heartbeat, where being 15 ms
late costs nothing.
"""

import sys
import threading
import time

_IS_WIN = sys.platform == "win32"

# ---------------------------------------------------------------------------
# High-resolution waitable timer
# ---------------------------------------------------------------------------

_hr_timer_ok = False

if _IS_WIN:
    try:
        import ctypes
        from ctypes import wintypes

        _k32 = ctypes.windll.kernel32
        _k32.CreateWaitableTimerExW.restype = wintypes.HANDLE
        _k32.CreateWaitableTimerExW.argtypes = [
            wintypes.LPVOID, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ]
        _k32.SetWaitableTimer.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.LARGE_INTEGER),
            wintypes.LONG, wintypes.LPVOID, wintypes.LPVOID, wintypes.BOOL,
        ]
        _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

        _CREATE_HIGH_RESOLUTION = 0x00000002
        _TIMER_ALL_ACCESS = 0x1F0003

        # Probe once at import. If this kernel is older than 1803 the flag is
        # rejected and we fall back rather than silently running at 15.6 ms.
        _probe = _k32.CreateWaitableTimerExW(
            None, None, _CREATE_HIGH_RESOLUTION, _TIMER_ALL_ACCESS)
        if _probe:
            _k32.CloseHandle(_probe)
            _hr_timer_ok = True
    except Exception:
        _hr_timer_ok = False


def hires_available() -> bool:
    """True if sub-millisecond sleeps are actually achievable here."""
    return _hr_timer_ok or not _IS_WIN


class _HiResSleeper:
    """One waitable timer handle, reused. Not thread-safe; one per thread."""

    def __init__(self):
        self._h = None
        if _hr_timer_ok:
            self._h = _k32.CreateWaitableTimerExW(
                None, None, _CREATE_HIGH_RESOLUTION, _TIMER_ALL_ACCESS)

    def sleep(self, seconds: float):
        if seconds <= 0:
            return
        if self._h:
            # Negative 100-nanosecond units = relative time.
            due = wintypes.LARGE_INTEGER(int(-seconds * 1e7))
            _k32.SetWaitableTimer(self._h, ctypes.byref(due), 0,
                                  None, None, False)
            _k32.WaitForSingleObject(self._h, 0xFFFFFFFF)
        else:
            time.sleep(seconds)

    def close(self):
        if self._h:
            _k32.CloseHandle(self._h)
            self._h = None


class Pacer:
    """
    Rate ceiling for a loop.

    Call wait() once per iteration; it returns when the next tick is due.

    Ticks are on an ABSOLUTE schedule, not `sleep(period)` per iteration —
    otherwise every iteration's work time and every sleep overshoot accumulate,
    and a nominal 200 Hz loop quietly settles at 150.

    If an iteration overruns its budget, the schedule SNAPS FORWARD to now
    rather than trying to catch up. Catching up would mean running several
    iterations back-to-back with no wait at all, which turns a transient
    hiccup into a burst of CPU exactly when the machine is already busy. We
    count the overrun instead, so it can be reported rather than absorbed.
    """

    def __init__(self, hz: float):
        self.set_rate(hz)
        self._sleeper = _HiResSleeper()
        self._next = time.perf_counter()
        self.overruns = 0
        self.ticks = 0

    def set_rate(self, hz: float):
        self.hz = float(hz)
        self.period = 1.0 / self.hz if self.hz > 0 else 0.0

    def wait(self) -> float:
        """Block until the next tick. Returns the seconds actually slept."""
        self.ticks += 1
        now = time.perf_counter()
        delay = self._next - now

        if delay <= 0:
            # We are late. Snap the schedule to now; do not accumulate debt.
            # A whole period late means the loop genuinely could not keep up.
            if delay < -self.period:
                self.overruns += 1
            self._next = now + self.period
            return 0.0

        self._sleeper.sleep(delay)
        self._next += self.period
        return delay

    def reset(self):
        self._next = time.perf_counter()

    def close(self):
        self._sleeper.close()


class Signal:
    """
    Edge-triggered wake with a monotonically increasing version.

    A bare Event has a lost-wakeup race: a producer that sets between the
    consumer's clear() and its wait() has its notification thrown away, and
    the consumer sleeps through data that is already sitting in the queue.
    At 10 Hz that is invisible; at 200 Hz it is a stall you will chase for
    an afternoon.

    Versioning removes the race: the consumer remembers which version it last
    saw and only sleeps if nothing has happened since.
    """

    def __init__(self):
        self._cv = threading.Condition(threading.Lock())
        self._version = 0

    def notify(self):
        """Producer side. Cheap: one lock, one increment, one notify_all."""
        with self._cv:
            self._version += 1
            self._cv.notify_all()

    @property
    def version(self) -> int:
        with self._cv:
            return self._version

    def wait(self, last_seen: int, timeout: float = 0.25) -> int:
        """
        Block until the version moves past `last_seen`, then return the
        current version. Pass that value back in as `last_seen` next time.

        `timeout` is a HEARTBEAT, not pacing — on Windows it quantises to
        15.6 ms, which is why nothing here depends on its precision. It only
        guarantees the caller eventually wakes if the producer has gone quiet.
        """
        with self._cv:
            if self._version == last_seen:
                self._cv.wait(timeout)
            return self._version
