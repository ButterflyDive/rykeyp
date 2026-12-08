# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Net-worth chart data plumbing (no network): equity positions, baseline storage, baseline calc."""

import datetime as dt
import json

from src.sim_runner import _baseline_series
from src.store import Store


def test_equity_is_lean_and_positions_fetched_on_demand(tmp_path):
    s = Store(tmp_path / "t.db")
    s.start_run(kind="backtest")
    pj = json.dumps({"positions": [{"symbol": "AAA", "market_value": 1300, "avg_entry": 100, "qty": 10}]})
    s.add_equity(ts="2024-07-01", equity=101300, cash=100000, positions_value=1300,
                 n_positions=1, positions_json=pj)
    s.add_equity(ts="2024-07-02", equity=100000, cash=100000, positions_value=0,
                 n_positions=0, positions_json="{}")
    assert "positions_json" not in s.equity()[0]               # lean rows (kept small for /data)
    got = s.positions_at(None, ["2024-07-01"])                 # fetched only when needed
    assert json.loads(got["2024-07-01"])["positions"][0]["symbol"] == "AAA"


def test_baseline_round_trip(tmp_path):
    s = Store(tmp_path / "t.db")
    s.start_run(kind="backtest")
    payload = {"label": "Buy & hold (top 3)", "symbols": ["AAA", "BBB"],
               "series": [{"ts": "2024-07-01", "value": 100000.0}, {"ts": "2024-07-02", "value": 103000.0}]}
    s.write_baseline(payload)
    got = s.baseline()
    assert got["symbols"] == ["AAA", "BBB"]
    assert got["series"][1]["value"] == 103000.0
    assert s.baseline(99999) is None        # unknown run -> None


class FakeServer:
    """Minimal stand-in: session_dates triggers 'load', last_close returns the last close <= day."""
    def __init__(self, prices):
        self.prices = prices                # {symbol: {date: close}}

    def session_dates(self, s):
        return sorted(self.prices.get(s, {}))

    def last_close(self, s, day):
        ds = [d for d in self.prices.get(s, {}) if d <= day]
        return self.prices[s][max(ds)] if ds else None


def test_baseline_series_starts_at_start_equity_and_tracks_prices():
    d0, d1 = dt.date(2024, 7, 1), dt.date(2024, 7, 2)
    prices = {"AAA": {d0: 100.0, d1: 110.0}, "BBB": {d0: 50.0, d1: 50.0}}
    syms, series = _baseline_series(FakeServer(prices), ["AAA", "BBB"], [d0, d1], 99_000.0)
    assert syms == ["AAA", "BBB"]
    assert series[0]["value"] == 99_000.0                 # fully invested at start
    # 495 sh AAA @110 + 990 sh BBB @50 = 54450 + 49500 = 103950
    assert series[1]["value"] == 103_950.0


def test_baseline_series_drops_name_without_start_price():
    d0 = dt.date(2024, 7, 1)
    prices = {"AAA": {d0: 100.0}}            # BBB has no price -> dropped, all into AAA
    syms, series = _baseline_series(FakeServer(prices), ["AAA", "BBB"], [d0], 100_000.0)
    assert syms == ["AAA"] and series[0]["value"] == 100_000.0


def test_results_csv_falls_back_when_main_file_locked(tmp_path):
    """When algorithm_results.csv can't be written (e.g. open in Excel), the run's row is written to a
    per-run fallback file instead of being silently lost."""
    from src.config import _wrap
    from src.stats import RESULTS_CSV, append_results_csv
    from src.store import Store

    rdir = tmp_path / "reports"
    rdir.mkdir()
    cfg = _wrap({"reports": {"dir": str(rdir)},
                 "execution": {"starting_equity": 100000},
                 "exit": {"mode": "at_vwap"}, "entry": {"gap_min": 0.03}, "sizing": {"cash_fraction": 0.05},
                 "strategy": None})
    s = Store(rdir / "trader.db")
    rid = s.start_run(kind="backtest", algorithm="server")
    s.add_order(ts="2024-07-01", symbol="AAA", side="buy", qty=10, price=100, stop=None,
                take_profit=None, status="filled", reason="entry")
    s.add_order(ts="2024-07-05", symbol="AAA", side="sell", qty=10, price=120, stop=None,
                take_profit=None, status="closed", reason="exit")
    s.add_equity(ts="2024-07-05", equity=100200, cash=100200, positions_value=0,
                 n_positions=0, positions_json="{}")

    # Simulate the main CSV being locked: pre-create a directory where the file should be, so open() fails.
    (rdir / RESULTS_CSV).mkdir()
    out = append_results_csv(cfg, s, rid)
    assert out is not None                              # not lost
    assert out.name == f"algorithm_results_{rid}.csv"   # fell back to a per-run file
    text = out.read_text(encoding="utf-8")
    assert text.startswith("created_at,run_id")         # header written
    assert ",server," in text and "100200.0" in text    # the run's row landed
