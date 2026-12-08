# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Pause / resume / speed control for a watched backtest replay.

A :class:`BacktestControl` is shared between two threads: the dashboard's HTTP
handler (which *writes* it when the user clicks Pause/Resume/Stop or moves the
speed slider) and the backtest loop (which *reads* it once per simulated day to
block while paused, end early on stop, and sleep ``delay`` seconds between steps
so the replay is watchable). It is pure stdlib ``threading`` — same model as the
live-watchlist monitor thread in :mod:`src.dashboard`.
"""

from __future__ import annotations

import threading
import time


class BacktestControl:
    """Thread-safe playback state for a replayed backtest."""

    def __init__(self, delay: float = 0.3):
        self._resume = threading.Event()
        self._resume.set()              # set == running, cleared == paused
        self._stop = threading.Event()
        self.delay = float(delay)       # seconds per day-step (the speed slider)
        self.state = "running"          # running | paused | done
        self.cur = 0                    # days replayed so far
        self.total = 0                  # total days in the run
        self.cur_date = None            # ISO date of the day just replayed (for progressive charts)

    # ----- mutators (called from the dashboard request thread) ----------
    def pause(self) -> None:
        self._resume.clear()
        if self.state != "done":
            self.state = "paused"

    def resume(self) -> None:
        self._resume.set()
        if self.state != "done":
            self.state = "running"

    def set_speed(self, delay) -> None:
        try:
            self.delay = max(0.0, float(delay))
        except (TypeError, ValueError):
            pass

    def stop(self) -> None:
        self._stop.set()
        self._resume.set()              # unblock a paused loop so it can exit

    def done(self) -> None:
        self.state = "done"

    # ----- queries / blocking (called from the backtest thread) ---------
    def should_stop(self) -> bool:
        return self._stop.is_set()

    def progress(self, cur: int, total: int, cur_date=None) -> None:
        self.cur, self.total = cur, total
        if cur_date is not None:
            self.cur_date = str(cur_date)

    def wait_if_paused(self) -> None:
        """Block while paused, staying responsive to stop (re-checks every 0.1s)."""
        while not self._resume.wait(0.1):
            if self._stop.is_set():
                return

    def step_pause(self) -> None:
        """Sleep ``delay`` seconds in small chunks so a speed change or stop takes
        effect quickly rather than after a whole long step."""
        end = time.monotonic() + self.delay
        while not self._stop.is_set():
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))

    def snapshot(self) -> dict:
        """Plain dict for embedding in the dashboard payload."""
        return {"state": self.state, "cur": self.cur, "total": self.total,
                "delay": self.delay, "cur_date": self.cur_date}
