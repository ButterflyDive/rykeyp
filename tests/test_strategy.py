# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""End-to-end integration test: screen -> trend -> entry -> sized order -> fill.

Uses a fake DataProvider (no network) and the offline SimulatedBroker, so it
exercises the whole funnel and order path deterministically.
"""

import numpy as np
import pandas as pd

from src.broker.base import Position
from src.broker.simulated import SimulatedBroker
from src.config import load_config
from src.data.base import Financials
from src.risk import can_open
from src.strategy import TrendJoinLong


def _daily_uptrend(n=260, end="2024-03-01"):
    idx = pd.date_range(end=end, periods=n, freq="B", tz="America/New_York")
    close = np.linspace(50.0, 120.0, n)
    return pd.DataFrame(
        {"open": close, "high": close + 1.0, "low": close - 1.0, "close": close,
         "volume": np.full(n, 2_000_000.0)},
        index=idx,
    )


def _gap_and_go_session(day="2024-03-04"):
    def ts(t):
        return pd.Timestamp(f"{day} {t}", tz="America/New_York")

    idx = pd.DatetimeIndex([ts(t) for t in ["09:00", "09:15", "09:30", "09:35", "09:40", "09:45"]])
    return pd.DataFrame(
        {
            "open": [121.0, 122.0, 125.0, 125.0, 123.0, 127.0],
            "high": [121.0, 122.0, 125.5, 125.0, 127.0, 128.0],
            "low": [120.0, 121.0, 124.5, 123.0, 123.0, 126.0],
            "close": [121.0, 122.0, 125.0, 123.0, 127.0, 127.0],
            "volume": [15000, 20000, 300000, 300000, 500000, 200000],
        },
        index=idx,
    )


class FakeProvider:
    def daily_bars(self, symbol, lookback_days=400):
        return _daily_uptrend()

    def intraday_bars(self, symbol, day=None, bar_minutes=5, include_premarket=True):
        return _gap_and_go_session()

    def financials(self, symbol):
        # ROCE = 130 / (1000-100) = 14.4% per year; mkt cap $5B -> qualifies.
        return Financials(symbol, [130.0, 130.0, 130.0], [1000.0] * 3, [100.0] * 3, 5e9)


def test_full_pipeline_places_order(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.universe.source = "list"
    cfg.universe.list = ["FAKE"]
    cfg.data.cache_dir = str(tmp_path)
    cfg.execution.broker = "simulated"
    cfg.reports.dir = str(tmp_path / "reports")

    broker = SimulatedBroker(starting_equity=100_000, state_path=tmp_path / "sim.json")
    strat = TrendJoinLong(cfg, provider=FakeProvider(), broker=broker)

    actions = strat.run_once(verbose=False)

    assert any(a["status"] == "filled" for a in actions), actions
    pos = broker.get_position("FAKE")
    assert pos is not None and pos.qty > 0
    # Rank-proportional sizing floors shares so the cost never exceeds available cash.
    assert pos.qty * pos.avg_entry_price <= 100_000


class ExitProvider(FakeProvider):
    """Daily uptrend (no trend break) but intraday price hits VWAP from above."""

    def intraday_bars(self, symbol, day=None, bar_minutes=5, include_premarket=True):
        idx = pd.DatetimeIndex(
            [pd.Timestamp(f"2024-03-04 {t}", tz="America/New_York")
             for t in ["09:30", "09:35", "09:40", "09:45"]]
        )
        c = pd.Series([100.0, 100.0, 100.0, 99.0])  # VWAP ~99.75, price 99 -> at/below VWAP
        return pd.DataFrame(
            {"open": c.values, "high": c.values + 0.5, "low": c.values - 0.5,
             "close": c.values, "volume": [100000] * 4},
            index=idx,
        )


def test_manage_positions_exits_near_vwap(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.data.cache_dir = str(tmp_path)
    cfg.reports.dir = str(tmp_path / "reports")
    # give gap_and_go a vwap_cross exit so a cross back below VWAP closes the position
    cfg["strategy"]["entries"]["gap_and_go"]["exit"] = {"vwap_cross": {"proximity_pct": 0.0}}

    broker = SimulatedBroker(starting_equity=100_000, state_path=tmp_path / "sim.json")
    broker.submit_order("FAKE", 100, side="buy", type="limit", limit_price=100,
                        ref_price=100, stop_loss=90)
    assert broker.get_position("FAKE") is not None

    strat = TrendJoinLong(cfg, provider=ExitProvider(), broker=broker)
    actions = strat.manage_positions(verbose=False)

    assert broker.get_position("FAKE") is None  # closed
    assert any("VWAP" in a["detail"] for a in actions)


def test_can_open_blocks_at_max_positions():
    cfg = load_config("config.example.yaml")
    cfg.sizing.max_positions = 2
    positions = [Position("A", 1, 10, 10), Position("B", 1, 10, 10)]
    ok, reason = can_open(100_000, positions, cfg)
    assert not ok and "max_positions" in reason


def test_can_open_blocks_on_exposure():
    cfg = load_config("config.example.yaml")
    cfg.sizing.max_exposure = 1.0
    positions = [Position("A", 1000, 100, 100)]  # market value == equity
    ok, reason = can_open(100_000, positions, cfg)
    assert not ok and "exposure" in reason


def test_can_open_blocks_on_daily_loss():
    cfg = load_config("config.example.yaml")
    ok, reason = can_open(96_000, [], cfg, day_start_equity=100_000)  # -4% > 3% limit
    assert not ok and "daily loss" in reason
