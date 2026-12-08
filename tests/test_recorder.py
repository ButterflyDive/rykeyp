# free signals: https://194-242-56-10.sslip.io/m/gh
"""Recorder tests — the rows the dashboard reads, now backed by SQLite (src/store.py)."""

from pathlib import Path

from src.broker.base import Account, Position
from src.config import load_config
from src.recorder import DB_FILE, Recorder
from src.store import Store


def _cfg(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    return cfg


def _store(cfg):
    return Store(Path(cfg.reports.dir) / DB_FILE)


def test_logs_orders_and_metrics(tmp_path):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    rec.log_order("AAPL", "buy", 10, 50.0, "filled", reason="entry", stop=45.0, take_profit=60.0)
    rec.log_metric("AAPL", roce=0.2, current_price=51.0, vwap=50.5,
                   premarket_volume=30_000, firsthour_volume=1_500_000, gap=0.04,
                   uptrend=True, eligible=True, triggered=False)

    s = _store(cfg)
    orders = s.orders()
    assert orders[0]["symbol"] == "AAPL"
    assert orders[0]["side"] == "buy"
    assert orders[0]["stop"] == 45.0

    metrics = s.metrics()
    assert metrics[0]["roce"] == 0.2
    assert metrics[0]["firsthour_volume"] == 1_500_000
    assert metrics[0]["triggered"] is False


def test_snapshot_equity_writes_curve_and_positions(tmp_path):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    acct = Account(equity=101_000, cash=95_000, buying_power=95_000)
    positions = [Position("AAPL", 100, 50.0, 60.0)]  # market_value 6000, unrealized +1000
    rec.snapshot_equity(acct, positions)

    s = _store(cfg)
    eq = s.equity()
    assert eq[0]["positions_value"] == 6000.0
    assert eq[0]["n_positions"] == 1

    snap = s.latest_positions()
    assert snap["positions"][0]["symbol"] == "AAPL"
    assert snap["positions"][0]["unrealized_pnl"] == 1000.0


def test_nan_values_become_none(tmp_path):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    rec.log_metric("X", roce=float("nan"), current_price=None, vwap=float("nan"))
    row = _store(cfg).metrics()[0]
    assert row["roce"] is None and row["vwap"] is None and row["current_price"] is None


def test_snapshot_watchlist_sorts_by_rank_not_roce(tmp_path):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    # rank 1 must lead even though it has the lowest ROCE — the designed ROCE/mcap order.
    rec.snapshot_watchlist([
        {"symbol": "BBB", "rank": 2, "roce": 0.40},
        {"symbol": "AAA", "rank": 1, "roce": 0.10},
        {"symbol": "CCC", "rank": 3, "roce": 0.25},
    ])
    snap = _store(cfg).watchlist()
    assert [r["symbol"] for r in snap["rows"]] == ["AAA", "BBB", "CCC"]
    assert snap["rows"][0]["rank"] == 1


def test_snapshot_chart_stored_per_symbol(tmp_path):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    rec.snapshot_chart(
        "AAPL",
        [{"time": 1709558400, "open": 99.0, "high": 100.5, "low": 98.5, "close": 100.0},
         {"time": 1709558700, "open": 100.0, "high": 101.2, "low": 99.8, "close": 101.0}],
        [{"time": 1709558400, "side": "buy", "price": 100.0, "qty": 10},
         {"time": 1709558700, "side": "sell", "price": 101.0, "qty": 10}],
        overlays={"VWAP": [{"time": 1709558400, "value": 99.5},
                           {"time": 1709558700, "value": 100.2}]},
    )
    chart = _store(cfg).charts()["AAPL"]
    assert chart["symbol"] == "AAPL"
    assert len(chart["bars"]) == 2
    b0 = chart["bars"][0]
    assert b0["time"] == 1709558400                                  # epoch seconds for LWC
    assert (b0["open"], b0["high"], b0["low"], b0["close"]) == (99.0, 100.5, 98.5, 100.0)
    assert {t["side"] for t in chart["markers"]} == {"buy", "sell"}
    assert chart["markers"][0]["time"] == 1709558400
    assert chart["overlays"]["VWAP"][0]["value"] == 99.5             # indicator line overlay


def test_reset_starts_a_new_run(tmp_path):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    rec.log_order("AAPL", "buy", 1, 10.0, "filled")     # run 1
    rec.reset()                                          # start a fresh run
    rec.log_order("MSFT", "buy", 1, 20.0, "filled")     # run 2
    s = _store(cfg)
    assert [o["symbol"] for o in s.orders()] == ["MSFT"]   # latest run only
    assert len(s.runs()) == 2
