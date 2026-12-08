"""Unit tests for the entry-day 15% take-profit (`intraday_gain`) exit (synthetic, no network).

It fires only on the entry day, at the first bar whose close reaches entry*(1+pct); it runs in parallel
with the standing take-profit via the one exit routine (earliest trigger wins), and stays inert once the
entry day has passed so the 40% target still governs longer holds.
"""

import datetime as dt

import pandas as pd
import pytest

from src.config import _wrap
from src.signals.exits import intraday_gain_scan, resolve_strategy_exit

REG = ["09:30", "09:35", "09:40", "09:45"]
DAY = dt.date(2024, 3, 4)


def _session(closes, times, day="2024-03-04"):
    idx = pd.DatetimeIndex([pd.Timestamp(f"{day} {t}", tz="America/New_York") for t in times])
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame(
        {"open": c.values, "high": c.values + 0.5, "low": c.values - 0.5,
         "close": c.values, "volume": [100000] * len(closes)},
        index=idx,
    )


CFG = _wrap({"exit": {}})


# --- the scan in isolation ---------------------------------------------------
def test_fires_on_entry_day_at_first_bar_over_target():
    df = _session([100, 110, 116, 120], REG)          # +15% target = 115 -> first hit 116 @ 09:40
    hit = intraday_gain_scan(df, None, entry=100.0, entry_date=DAY, cfg=CFG, params={"pct": 0.15})
    assert hit is not None
    ts, price, reason = hit
    assert ts == pd.Timestamp("2024-03-04 09:40", tz="America/New_York")
    assert price == pytest.approx(116.0)              # exit at the current price (>= +15%, guaranteed)
    assert "entry-day" in reason and "+15%" in reason


def test_none_when_target_not_reached():
    df = _session([100, 110, 113, 114], REG)          # never reaches 115
    assert intraday_gain_scan(df, None, 100.0, DAY, CFG, {"pct": 0.15}) is None


def test_inert_on_a_later_day():
    later = _session([100, 116, 130, 141], REG, day="2024-03-05")  # big move, but not the entry day
    assert intraday_gain_scan(later, None, 100.0, DAY, CFG, {"pct": 0.15}) is None


def test_inert_when_entry_date_unknown():
    df = _session([100, 116, 130, 141], REG)          # would hit, but entry_date=None (e.g. post-restart)
    assert intraday_gain_scan(df, None, 100.0, None, CFG, {"pct": 0.15}) is None


# --- competing with take_profit through the one exit routine ------------------
def _specs():
    return {"intraday_gain": {"pct": 0.15}, "take_profit": {"pct": 0.40}}


def test_15pct_beats_40pct_on_entry_day():
    df = _session([100, 116, 130, 141], REG)          # 15% @09:35 (116), 40% @09:45 (141)
    state = {"entry": 100.0, "entry_date": DAY}
    res = resolve_strategy_exit(CFG, _specs(), df, None, state, 1)
    assert res is not None
    ts, price, reason = res
    assert ts == pd.Timestamp("2024-03-04 09:35", tz="America/New_York")   # earliest wins = the 15%
    assert "entry-day" in reason


def test_40pct_still_wins_after_the_entry_day():
    later = _session([100, 116, 130, 141], REG, day="2024-03-05")          # a day after entry
    state = {"entry": 100.0, "entry_date": DAY}                            # 15% is now out of scope
    res = resolve_strategy_exit(CFG, _specs(), later, None, state, 2)
    assert res is not None
    _ts, price, reason = res
    assert price == pytest.approx(141.0) and "take profit" in reason        # 40% governs the longer hold


# --- the SAME-DAY post-entry check (the timing fix) via TrendJoinLong._strategy_exit ----------
def _strat():
    import types
    from src.config import load_config
    from src.strategy import TrendJoinLong
    cfg = load_config("config.yaml")   # loads strategy.yaml (gap_and_go -> intraday_gain + take_profit)
    strat = TrendJoinLong(cfg, provider=object(), broker=object(), recorder=object())
    return strat, types


def _seed(strat):
    from src.signals.exits import new_position_state
    strat._state["AAPL"] = {"entry": 100.0, "entry_name": "gap_and_go", "entry_date": DAY,
                            **new_position_state(100.0)}


def test_strategy_exit_fires_on_a_post_entry_15pct_close():
    strat, types = _strat()
    _seed(strat)
    pos = types.SimpleNamespace(symbol="AAPL", avg_entry_price=100.0)
    df = _session([100, 116, 110, 112], REG)                       # +16% CLOSE at 09:35
    entry = pd.Timestamp("2024-03-04 09:30", tz="America/New_York")
    ex = strat._strategy_exit(pos, df, after=entry)                # scan bars AFTER 09:30
    assert ex is not None and ex.should_exit and "entry-day" in ex.reason


def test_strategy_exit_ignores_a_15pct_bar_before_entry():
    strat, types = _strat()
    _seed(strat)
    pos = types.SimpleNamespace(symbol="AAPL", avg_entry_price=100.0)
    df = _session([100, 116, 110, 112], REG)                       # the +16% (09:35) is BEFORE entry
    entry = pd.Timestamp("2024-03-04 09:40", tz="America/New_York")
    ex = strat._strategy_exit(pos, df, after=entry)                # only 09:45 (112) remains -> no exit
    assert ex is None
