# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""SQLite store — write/read round-trips, run isolation, and concurrent-read safety (WAL)."""

import json
import threading

from src.store import Store


def test_orders_equity_and_chart_roundtrip(tmp_path):
    s = Store(tmp_path / "trader.db")
    s.start_run(kind="charts", algorithm="sma_cross")
    s.add_order(ts="t0", symbol="AAPL", side="buy", qty=10, price=100.0,
                stop=95.0, take_profit=None, status="filled", reason="entry")
    s.add_equity(ts="t0", equity=101000.0, cash=95000.0, positions_value=6000.0,
                 n_positions=1, positions_json=json.dumps({"positions": [{"symbol": "AAPL"}]}))
    s.write_chart("AAPL", {"symbol": "AAPL", "bars": [{"time": 1, "close": 100.0}], "trades": []})

    assert s.orders()[0]["symbol"] == "AAPL"
    assert s.equity()[0]["equity"] == 101000.0
    assert s.latest_positions()["positions"][0]["symbol"] == "AAPL"
    assert s.charts()["AAPL"]["bars"][0]["close"] == 100.0
    assert s.runs()[0]["algorithm"] == "sma_cross"


def test_new_run_isolates_reads(tmp_path):
    s = Store(tmp_path / "trader.db")
    s.start_run(kind="a")
    s.add_order(ts="t", symbol="OLD", side="buy", qty=1, price=1.0, stop=None,
                take_profit=None, status="filled", reason="")
    s.start_run(kind="b")  # a fresh run — reads default to the latest
    s.add_order(ts="t", symbol="NEW", side="buy", qty=1, price=1.0, stop=None,
                take_profit=None, status="filled", reason="")
    assert [o["symbol"] for o in s.orders()] == ["NEW"]
    assert s.latest_run_id() == 2 and len(s.runs()) == 2


def test_chart_by_symbol(tmp_path):
    s = Store(tmp_path / "trader.db")
    s.start_run(kind="charts", algorithm="x")
    s.write_chart("AAPL", {"symbol": "AAPL", "bars": [{"time": 1, "close": 100.0}]})
    s.write_chart("MSFT", {"symbol": "MSFT", "bars": [{"time": 1, "close": 50.0}]})
    assert s.chart(None, "AAPL")["bars"][0]["close"] == 100.0   # latest run + symbol
    assert s.chart(None, "ZZZ") is None


def test_chart_upsert_overwrites_same_symbol(tmp_path):
    s = Store(tmp_path / "trader.db")
    s.start_run()
    s.write_chart("AAPL", {"symbol": "AAPL", "bars": [{"time": 1}]})
    s.write_chart("AAPL", {"symbol": "AAPL", "bars": [{"time": 1}, {"time": 2}]})
    assert len(s.charts()["AAPL"]["bars"]) == 2  # second write replaced the first


def test_concurrent_read_during_writes(tmp_path):
    """A reader on its own connection sees committed rows while a writer keeps appending (WAL)."""
    s = Store(tmp_path / "trader.db")
    s.start_run()
    stop = threading.Event()

    def writer():
        for i in range(50):
            s.add_equity(ts=f"t{i}", equity=float(i), cash=0.0, positions_value=0.0,
                         n_positions=0, positions_json="{}")
        stop.set()

    t = threading.Thread(target=writer); t.start()
    seen = 0
    while not stop.is_set():
        seen = max(seen, len(s.equity()))   # never raises despite concurrent writes
    t.join(2.0)
    assert len(s.equity()) == 50
