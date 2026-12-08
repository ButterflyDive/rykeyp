# free signals: https://194-242-56-10.sslip.io/m/gh
"""Unit tests for the strategy exit scans (synthetic session, no network).

Exit thresholds come from each exit kind's per-position ``params`` (from strategy.yaml); the config
is no longer read for exit knobs. ``peak_rollover`` (slope-rollover + ATR pullback, with a protective
floor) and the ``take_profit`` scan are exercised here; hard_stop / intraday_gain / soft_exit have their
own coverage in test_strategy_config.py / test_intraday_gain.py.
"""

import pandas as pd
import pytest

from src.config import _wrap
from src.signals.exits import peak_exit_scan, take_profit_scan

DAY = "2024-03-04"
REG = ["09:30", "09:35", "09:40", "09:45"]
CFG = _wrap({})   # exits read their thresholds from `params`, not from the config


def _ts(hhmm):
    return pd.Timestamp(f"{DAY} {hhmm}", tz="America/New_York")


def _session(closes, times):
    idx = pd.DatetimeIndex([_ts(t) for t in times])
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame(
        {"open": c.values, "high": c.values + 0.5, "low": c.values - 0.5,
         "close": c.values, "volume": [100000] * len(closes)},
        index=idx,
    )


# --- peak_rollover (slope-rollover + ATR pullback, with a protective floor) ---
TIMES10 = ["09:30", "09:35", "09:40", "09:45", "09:50", "09:55", "10:00", "10:05", "10:10", "10:15"]


def test_peak_rides_through_noise_then_exits_on_rollover():
    # a small early dip (noise) at 09:35, then a strong rally to ~108, then a rollover
    closes = [100, 99.5, 101, 103, 105, 107, 108, 107.5, 106.5, 105]
    df = _session(closes, TIMES10)
    state = {"peak": 100.0, "armed": False}
    hit = peak_exit_scan(df, None, state, CFG)          # default peak params
    assert hit is not None
    ts, price, reason = hit
    assert ts > _ts("09:35")                            # did NOT exit on the early noise dip
    assert state["armed"] is True                       # the rally armed the peak
    assert state["peak"] >= 107.0                       # rode up near the top
    assert price < state["peak"]                        # exited on the pullback, below the peak
    assert "peak rollover" in reason


def test_peak_floor_exits_when_price_only_drops():
    df = _session([100, 99, 97, 95, 93], TIMES10[:5])   # straight down — never a peak
    state = {"peak": 100.0, "armed": False}
    hit = peak_exit_scan(df, None, state, CFG, params={"floor_atr": 1.0})
    assert hit is not None and "floor" in hit[2]
    assert state["armed"] is False                      # never armed (no up-move)


# --- take_profit scan (+pct hard exit; pct from params, 0 disables) ----------
def test_take_profit_scan_fires_when_close_hits_target():
    df = _session([100, 130, 141, 150], REG)            # +40% target = 140 -> first hit at 141 (09:40)
    hit = take_profit_scan(df, None, entry=100.0, cfg=CFG, params={"pct": 0.40})
    assert hit is not None
    ts, price, reason = hit
    assert ts == _ts("09:40") and price == pytest.approx(141.0)
    assert "take profit" in reason and "+40%" in reason


def test_take_profit_scan_none_below_target_or_disabled():
    df = _session([100, 120, 135, 139], REG)            # never reaches +40% (140)
    assert take_profit_scan(df, None, entry=100.0, cfg=CFG, params={"pct": 0.40}) is None
    big = _session([100, 130, 141, 150], REG)
    assert take_profit_scan(big, None, entry=100.0, cfg=CFG, params={"pct": 0.0}) is None   # 0 disables
