# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Per-run performance stats from the order log + the results-CSV exporter."""

import csv

from src.stats import append_results_csv, run_date_range, run_stats, RESULTS_CSV
from src.store import Store


def test_run_stats_pairs_trades_and_compounds(tmp_path):
    s = Store(tmp_path / "t.db")
    s.start_run(kind="charts", algorithm="x")
    rows = [("AAPL", "buy", 100.0), ("AAPL", "sell", 110.0),    # +10%
            ("MSFT", "buy", 50.0), ("MSFT", "sell", 45.0)]      # -10%
    for sym, side, price in rows:
        s.add_order(ts="t", symbol=sym, side=side, qty=0, price=price,
                    stop=None, take_profit=None, status="filled", reason="x")
    st = run_stats(s)
    assert st["trades"] == 2
    assert abs(st["win_rate"] - 0.5) < 1e-9
    assert abs(st["avg_return"] - 0.0) < 1e-9                   # +10% and -10% average ~0
    assert abs(st["total_return"] - (1.1 * 0.9 - 1)) < 1e-9     # compounded -1%
    assert st["max_drawdown"] > 0


def test_run_stats_empty():
    class _Empty:
        def orders(self, run_id=None):
            return []

    assert run_stats(_Empty()) == {"trades": 0, "win_rate": 0.0, "total_return": 0.0,
                                   "avg_return": 0.0, "max_drawdown": 0.0}


def test_run_date_range_from_chart_bars(tmp_path):
    s = Store(tmp_path / "t.db")
    s.start_run(kind="charts")
    s.write_chart("AAPL", {"symbol": "AAPL", "bars": [{"time": 1709558400}, {"time": 1709644800}]})
    assert run_date_range(s) == ("2024-03-04", "2024-03-05")   # epoch bars -> date span


def test_run_date_range_falls_back_to_timestamps(tmp_path):
    s = Store(tmp_path / "t.db")
    s.start_run(kind="backtest")  # no charts -> use equity ts
    for ts in ("2023-01-02T10:00:00", "2023-01-05T10:00:00"):
        s.add_equity(ts=ts, equity=1.0, cash=1.0, positions_value=0.0, n_positions=0, positions_json="{}")
    assert run_date_range(s) == ("2023-01-02", "2023-01-05")


def _csv_cfg(tmp_path):
    from src.config import load_config
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    return cfg


def test_append_results_csv_writes_header_then_appends(tmp_path):
    from src.recorder import Recorder
    cfg = _csv_cfg(tmp_path)
    rec = Recorder(cfg)
    rec.reset(kind="charts", algorithm="vwap_gap")
    rec.snapshot_chart(
        "AAPL",
        [{"time": 1709558400, "open": 99, "high": 101, "low": 98, "close": 100},
         {"time": 1709644800, "open": 100, "high": 103, "low": 99, "close": 102}],
        [],
    )
    rec.log_order("AAPL", "buy", 5, 100.0, "filled")
    rec.log_order("AAPL", "sell", 5, 110.0, "filled")   # +10% completed trade

    path = append_results_csv(cfg, rec.store, rec.store.run_id)
    assert path.name == RESULTS_CSV and path.exists()
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 1
    r = rows[0]
    assert r["algorithm"] == "vwap_gap" and int(r["trades"]) == 1
    assert r["data_start"] == "2024-03-04" and r["data_end"] == "2024-03-05"
    assert float(r["win_rate"]) == 1.0 and float(r["total_return"]) == 0.1
    # richer per-run detail columns
    assert int(r["n_symbols"]) == 1
    assert float(r["cash_fraction"]) == cfg.sizing.cash_fraction
    assert float(r["start_equity"]) == float(cfg.execution.starting_equity)

    append_results_csv(cfg, rec.store, rec.store.run_id)   # second write appends, no extra header
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == 2
