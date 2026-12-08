# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Regression tests: the watchlist of filtered companies must reach the live view
even when the market is closed.

Two paths keep it populated, both writing into the same store/run the live dashboard
reads (``live.db``), not the backtest store (``trader.db``):
  * the engine refreshes the snapshot on every closed-market tick, and
  * the dashboard's monitor loop (``--live``) refreshes it on an interval.

A plain ``Recorder(cfg)`` writes to ``trader.db`` on a stray run, so before the fix the
panel stayed empty off-hours. These tests fail if that regression returns.
"""

from pathlib import Path

from src import dashboard, engine, strategy
from src.config import load_config
from src.recorder import DB_FILE, LIVE_DB, Recorder
from src.store import Store


def _cfg(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    return cfg


class _FakeStrat:
    """Stand-in for TrendJoinLong: record_watchlist writes one row via its recorder,
    exactly as the real strategy does — without needing a data provider/broker."""

    ROWS = [{"symbol": "AAPL", "rank": 1, "roce": 0.3, "eligible": True, "triggered": False}]

    def __init__(self, cfg, recorder=None, **_):
        self.cfg = cfg
        self.recorder = recorder or Recorder(cfg)
        self.provider = None
        self.broker = type("_B", (), {"get_positions": staticmethod(lambda: [])})()

    def manage_positions(self):
        pass

    def run_once(self, verbose=True):
        return []

    def record_watchlist(self, verbose=False):
        self.recorder.snapshot_watchlist(self.ROWS)
        return self.ROWS


class _OneShotStop:
    """Lets a `while not stop.is_set()` loop body run exactly once, then stop."""

    def __init__(self):
        self._n = 0

    def is_set(self):
        self._n += 1
        return self._n > 1

    def wait(self, _interval):
        pass


def test_engine_records_watchlist_when_market_closed(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(engine, "market_is_open", lambda *a, **k: False)
    monkeypatch.setattr(engine, "TrendJoinLong", _FakeStrat)

    engine.run_engine(cfg, max_ticks=1, reset=True)

    # The snapshot must land in the LIVE store the dashboard reads, on the live run.
    live = Store(Path(cfg.reports.dir) / LIVE_DB)
    snap = live.watchlist(live.latest_run_id())
    assert [r["symbol"] for r in snap["rows"]] == ["AAPL"]
    # And the live dashboard view surfaces it.
    data = dashboard._load(cfg, use_live=True, db_file=LIVE_DB)
    assert [r["symbol"] for r in data["watch"]] == ["AAPL"]


def test_monitor_loop_writes_to_live_store_not_trader_db(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    # A live run exists (as the engine would create); the monitor must attach to it.
    live_rec = Recorder(cfg, db_file=LIVE_DB)
    live_rec.reset(kind="live", algorithm="paper")
    live_rid = live_rec.store.latest_run_id()

    monkeypatch.setattr(strategy, "TrendJoinLong", _FakeStrat)

    dashboard._monitor_loop(cfg, _OneShotStop(), db_file=LIVE_DB, run_id=None)

    live = Store(Path(cfg.reports.dir) / LIVE_DB)
    snap = live.watchlist(live_rid)
    assert snap and [r["symbol"] for r in snap["rows"]] == ["AAPL"]

    # It must NOT have created a stray run in the backtest store.
    trader_path = Path(cfg.reports.dir) / DB_FILE
    if trader_path.exists():
        assert Store(trader_path).latest_run_id() is None


def test_monitor_loop_skips_when_no_run_yet(tmp_path, monkeypatch, capsys):
    """With no recorded run, the monitor must not spawn one in the live store."""
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(strategy, "TrendJoinLong", _FakeStrat)

    dashboard._monitor_loop(cfg, _OneShotStop(), db_file=LIVE_DB, run_id=None)

    live_path = Path(cfg.reports.dir) / LIVE_DB
    if live_path.exists():
        assert Store(live_path).latest_run_id() is None
    assert "start the engine" in capsys.readouterr().out
