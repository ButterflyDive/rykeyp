# free signals: https://194-242-56-10.sslip.io/m/gh
"""A single-holder advisory lock so only ONE cache-writing session runs at a time.

The shared cache under ``data/`` — especially ``qualified_universe.json`` — is written by every screen /
backtest / live session. Two at once clobber each other (and orphaned processes made this worse: hours of
confusing cross-run divergence earlier). This serializes the cache-*writing* commands (`screen`,
`backtest`, `run`, `once`, `charts`, `backfill`); the read-only `dashboard` / `account` are exempt, so you
can watch the dashboard while a run is active.

It uses an **OS advisory lock** (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows) on
``<cache_dir>/.session.lock``. Such locks **auto-release when the process exits or crashes**, so a dead
holder never leaves a stale lock — exactly the orphan problem we hit.
"""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path

from .config import cache_dir

LOCK_FILE = ".session.lock"

# Fail fast rather than hang forever: if the lock isn't free within this many seconds, a previous
# session almost certainly HUNG (a dead one auto-releases on exit). Override with TRADER_LOCK_TIMEOUT;
# set it to 0 to wait indefinitely (the old behaviour).
DEFAULT_LOCK_TIMEOUT = 300.0
_POLL_SECONDS = 0.5


class SessionLockTimeout(TimeoutError):
    """Raised when the shared-cache lock can't be acquired within the timeout."""


def _default_timeout() -> float | None:
    raw = os.getenv("TRADER_LOCK_TIMEOUT")
    if raw is None:
        return DEFAULT_LOCK_TIMEOUT
    try:
        val = float(raw)
    except ValueError:
        return DEFAULT_LOCK_TIMEOUT
    return None if val <= 0 else val   # 0 / negative => wait forever


@contextlib.contextmanager
def cache_session_lock(cfg, timeout: float | None | object = ...):
    """Hold the exclusive session lock for the ``with`` block.

    Tries once without blocking; if another session holds it, polls until free or until ``timeout``
    seconds elapse — then raises :class:`SessionLockTimeout` instead of hanging forever (the deadlock
    that cost a 10-hour wait). ``timeout=None`` waits indefinitely; the default comes from
    ``TRADER_LOCK_TIMEOUT`` (else 300s). The OS frees the lock automatically if the holder dies."""
    if timeout is ...:
        timeout = _default_timeout()
    path = Path(cache_dir(cfg)) / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        _acquire(fh, timeout)
        yield
    finally:
        try:
            _release(fh)
        finally:
            fh.close()


def _try_lock(fh) -> bool:
    """One non-blocking attempt to take the exclusive lock. True if acquired."""
    try:
        import fcntl
    except ImportError:
        import msvcrt
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _acquire(fh, timeout: float | None) -> None:
    if _try_lock(fh):
        return
    print("[lock] another session is using the shared cache — waiting for it to finish...")
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise SessionLockTimeout(
                f"could not acquire the shared cache lock within {timeout:.0f}s. Another "
                f"cache-writing session (screen/backtest/run/once/charts/ingest) may be running, "
                f"or a previous one HUNG. Check for a stray python process holding "
                f"'{LOCK_FILE}' and kill it (the OS lock frees on exit), or wait and retry. "
                f"Set TRADER_LOCK_TIMEOUT=0 to wait indefinitely.")
        time.sleep(_POLL_SECONDS)
        if _try_lock(fh):
            return


def _release(fh) -> None:
    try:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_UN)
    except ImportError:
        import msvcrt
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
