"""Persistent, separate paper-trading record (no network)."""

from src.broker.base import Account
from src.config import _wrap
from src.recorder import LIVE_DB, Recorder


def cfg(tmp_path):
    return _wrap({"reports": {"dir": str(tmp_path)}})


def _snap(rec, eq):
    rec.snapshot_equity(Account(eq, eq, eq), [])


def test_recorder_uses_a_separate_db_file(tmp_path):
    Recorder(cfg(tmp_path), db_file=LIVE_DB).store  # touch -> creates the file
    assert (tmp_path / LIVE_DB).exists()
    assert not (tmp_path / "trader.db").exists()     # default store untouched


def test_resume_appends_to_the_same_run_across_restarts(tmp_path):
    c = cfg(tmp_path)
    r1 = Recorder(c, db_file=LIVE_DB); r1.resume(kind="live", algorithm="paper")
    _snap(r1, 100_000)
    rid1 = r1.store.run_id

    # "restart": a brand-new Recorder resumes the SAME live run and appends more equity
    r2 = Recorder(c, db_file=LIVE_DB); r2.resume(kind="live", algorithm="paper")
    _snap(r2, 101_000)
    assert r2.store.run_id == rid1                   # same continuous run
    assert len(r2.store.equity(rid1)) == 2           # both snapshots accumulated in one run


def test_reset_starts_a_fresh_run(tmp_path):
    c = cfg(tmp_path)
    r1 = Recorder(c, db_file=LIVE_DB); r1.resume(kind="live", algorithm="paper"); _snap(r1, 100_000)
    rid1 = r1.store.run_id

    r2 = Recorder(c, db_file=LIVE_DB); r2.reset(kind="live", algorithm="paper"); _snap(r2, 90_000)
    assert r2.store.run_id != rid1                   # a new run
    assert len(r2.store.equity()) == 1               # the fresh run has only its own row
