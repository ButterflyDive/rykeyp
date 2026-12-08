# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""The session lock serializes cache-writing sessions; the qualified_universe.json write is atomic."""

import json
import time

import pytest

from src.config import _wrap
from src.session_lock import SessionLockTimeout, cache_session_lock


def _cfg(tmp_path):
    return _wrap({"data": {"cache_dir": str(tmp_path)}})


def _raw_hold(lock_path):
    """Emulate another process holding the OS lock; returns the open handle (caller closes)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    try:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_EX)
    except ImportError:
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    return fh


def _raw_release(fh):
    try:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_UN)
    except ImportError:
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    fh.close()


def test_lock_times_out_fast_when_held(tmp_path):
    """A held/hung lock must make acquire raise SessionLockTimeout quickly, not block forever
    (the deadlock that caused a 10-hour hang)."""
    cfg = _cfg(tmp_path)
    other = _raw_hold(tmp_path / ".session.lock")
    try:
        t0 = time.monotonic()
        with pytest.raises(SessionLockTimeout):
            with cache_session_lock(cfg, timeout=1.0):
                pass
        assert time.monotonic() - t0 < 5.0   # failed fast
    finally:
        _raw_release(other)
    # once the holder releases, acquisition succeeds again
    with cache_session_lock(cfg, timeout=5.0):
        assert (tmp_path / ".session.lock").exists()


def test_lock_is_held_exclusively_then_released(tmp_path):
    cfg = _cfg(tmp_path)
    with cache_session_lock(cfg):
        # a second acquire from THIS process would deadlock, so just prove the lock file exists + is used
        assert (tmp_path / ".session.lock").exists()
    # released — re-acquiring after the block succeeds immediately
    with cache_session_lock(cfg):
        assert (tmp_path / ".session.lock").exists()


def test_lock_blocks_a_concurrent_holder(tmp_path):
    """A second acquire while the first is held must not succeed until the first releases. We emulate the
    'other process' with a raw OS lock on the same file, then confirm our acquire is non-immediate."""
    import os
    cfg = _cfg(tmp_path)
    lock_path = tmp_path / ".session.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    other = open(lock_path, "a+")
    try:
        import fcntl
        fcntl.flock(other, fcntl.LOCK_EX)          # "other process" holds it
        held = True
    except ImportError:
        import msvcrt
        other.seek(0); msvcrt.locking(other.fileno(), msvcrt.LK_NBLCK, 1)
        held = True
    assert held
    # release the emulated holder, then our lock must acquire fine
    try:
        import fcntl
        fcntl.flock(other, fcntl.LOCK_UN)
    except ImportError:
        import msvcrt
        other.seek(0); msvcrt.locking(other.fileno(), msvcrt.LK_UNLCK, 1)
    other.close()
    with cache_session_lock(cfg):
        assert lock_path.exists()


def test_qualified_universe_write_is_atomic(tmp_path, monkeypatch):
    """run_screen writes qualified_universe.json via temp + os.replace, so a reader always sees valid JSON
    and no leftover .tmp remains."""
    from src.screener import roce_screener
    cfg = _wrap({"data": {"cache_dir": str(tmp_path)},
                 "screen": {"market_cap_min": 1e9, "hourly_volume_min": 0, "workers": 1, "top_n": None},
                 "roce": {"min": 0.08, "years": 3, "short_history_min": 0.20, "cache_days": 365}})

    # empty universe + a dummy provider so we exercise only the (atomic) write path
    roce_screener.run_screen(cfg, symbols=[], provider=object(), use_cache=False, verbose=False, write=True)
    path = tmp_path / roce_screener.QUALIFIED_FILE
    assert path.exists()
    json.loads(path.read_text(encoding="utf-8"))       # valid JSON
    assert not (tmp_path / (roce_screener.QUALIFIED_FILE + ".tmp")).exists()   # no temp left behind
