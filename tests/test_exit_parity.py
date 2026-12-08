# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Live ↔ backtest exit parity (no network).

The live strategy (`TrendJoinLong._strategy_exit`) and the backtest both route through the same
`resolve_strategy_exit`. These tests assert the live wrapper produces the *same* exit decision the
shared routine does — including `soft_exit`, which used to be backtest-only — so the two engines can't
diverge.
"""

import copy

import pandas as pd

from src.broker.base import Position
from src.config import _wrap, resolve_exits
from src.signals.exits import new_position_state, resolve_strategy_exit
from src.signals.sessions import regular_session
from src.strategy import TrendJoinLong

ET = "America/New_York"

CFG = _wrap({
    # exit thresholds come from the per-position strategy params (the scans read `params`, not cfg.exit).
    "strategy": {
        "common_exit": {"hard_stop": {"pct": 0.90}},
        "entries": {
            "gap_and_go": {"enabled": True, "exit": {
                "take_profit": {"pct": 0.40},
                "soft_exit": {"keep": 0.50, "days": 2},
            }},
        },
    },
})


def session(closes, date="2024-07-05"):
    slots = [(9, 30), (10, 0), (11, 0), (15, 55)][:len(closes)]
    idx = pd.DatetimeIndex([pd.Timestamp(f"{date} {h:02d}:{m:02d}", tz=ET) for h, m in slots])
    return pd.DataFrame({"open": closes, "high": closes, "low": closes,
                         "close": closes, "volume": [1000] * len(closes)}, index=idx)


def state(local_max=120.0, soft_start=0, entry=100.0):
    s = {"entry": entry, "entry_name": "gap_and_go", **new_position_state(entry)}
    s.update(local_max=local_max, peak=local_max, soft_start_day=soft_start)
    return s


def live_exit(intraday, st, day_index):
    strat = TrendJoinLong(CFG, provider=object(), broker=object(), recorder=object())
    strat._state = {"TST": copy.deepcopy(st)}
    strat._day_index = day_index
    return strat._strategy_exit(Position("TST", 10, st["entry"], 0.0), intraday)


def shared_exit(intraday, st, day_index):
    specs = resolve_exits(CFG, "gap_and_go")
    return resolve_strategy_exit(CFG, specs, regular_session(intraday), None,
                                 copy.deepcopy(st), day_index)


def test_soft_exit_now_fires_live_and_matches_backtest():
    bars = session([106, 106, 106, 106])     # armed (gave back past mid=110), no new high
    st = state(local_max=120.0, soft_start=0)
    ref = shared_exit(bars, st, day_index=5)  # (5 - 0) >= 2 days -> soft exit
    assert ref is not None and ref[2].startswith("soft exit")
    ex = live_exit(bars, st, day_index=5)
    assert ex is not None and ex.should_exit
    assert ex.reason == ref[2] and ex.price == ref[1]


def test_take_profit_fires_live_and_matches_backtest():
    bars = session([100, 145, 145, 145])     # +45% > +40% target
    st = state(local_max=100.0, soft_start=None)
    ref = shared_exit(bars, st, day_index=0)
    assert ref is not None and ref[2].startswith("take profit")
    ex = live_exit(bars, st, day_index=0)
    assert ex is not None and ex.should_exit and ex.reason == ref[2]


def test_no_exit_on_new_high_live_and_backtest_agree():
    bars = session([120, 125, 130, 128])     # new highs -> soft timer resets, target not hit
    st = state(local_max=120.0, soft_start=0)
    assert shared_exit(bars, st, day_index=9) is None
    assert live_exit(bars, st, day_index=9) is None
