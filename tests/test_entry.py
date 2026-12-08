# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Unit tests for the gap-and-go entry gate (synthetic session, no network)."""

import pandas as pd
import pytest

from src.config import _wrap
from src.signals.entry import EntrySignal, entry_reason, evaluate_entry

DAY = "2024-03-04"


def _ts(hhmm):
    return pd.Timestamp(f"{DAY} {hhmm}", tz="America/New_York")


def session():
    idx = pd.DatetimeIndex(
        [_ts(t) for t in ["09:00", "09:15", "09:30", "09:35", "09:40", "09:45"]]
    )
    return pd.DataFrame(
        {
            "open": [101.0, 101.0, 104.0, 104.0, 102.0, 106.0],
            "high": [101.0, 102.0, 104.5, 104.0, 106.0, 107.0],
            "low": [100.0, 101.0, 103.5, 102.0, 102.0, 105.0],
            "close": [101.0, 102.0, 104.0, 102.0, 106.0, 106.0],
            "volume": [15000, 20000, 300000, 300000, 500000, 200000],
        },
        index=idx,
    )


def make_cfg(**over):
    # Entry params live in a strategy block now (entry_param reads strategy.entries.gap_and_go.params).
    params = {"gap_min": 0.03, "vwap_mode": "cross_above", "window_min": 60}
    params.update(over)
    return _wrap({"strategy": {"entries": {"gap_and_go": {"enabled": True, "params": params}}}})


def test_gap_and_go_triggers():
    sig = evaluate_entry("TST", session(), prev_close=100.0, cfg=make_cfg())
    assert sig.triggered, sig.reason
    assert sig.gates == {"gap": True, "vwap": True}
    assert sig.gap == pytest.approx(0.04)
    # VWAP reclaim happens on the 09:40 bar at 106.
    assert sig.entry_price == pytest.approx(106.0)
    assert sig.entry_time == _ts("09:40")
    # trailing 60 min up to the cross (09:00..09:40, excludes the 09:45 bar) feeds sizing
    assert sig.trailing_hour_volume == pytest.approx(1_135_000)
    # premarket / first-hour volumes are still reported for display, just not gated
    assert sig.firsthour_volume == pytest.approx(1_300_000)


def test_small_gap_blocks_entry():
    sig = evaluate_entry("TST", session(), prev_close=103.0, cfg=make_cfg())
    assert not sig.triggered
    assert sig.gates["gap"] is False
    assert "gap" in sig.reason


def test_volume_no_longer_gates():
    # Volume thresholds are ignored now — gap + VWAP cross alone still triggers.
    sig = evaluate_entry("TST", session(), prev_close=100.0,
                         cfg=make_cfg(vol_premarket_min=10_000_000, vol_firsthour_min=10_000_000))
    assert sig.triggered
    assert set(sig.gates) == {"gap", "vwap"}


def _below_vwap_session():
    idx = pd.DatetimeIndex([_ts(t) for t in ["09:30", "09:35", "09:40", "09:45"]])
    return pd.DataFrame(
        {"open": [104.0] * 4, "high": [105.0] * 4, "low": [103.0] * 4,
         "close": [103.0] * 4, "volume": [300000] * 4},
        index=idx,
    )


def test_no_vwap_cross_no_trigger():
    # Price never reclaims VWAP -> no entry even with a >3% gap.
    sig = evaluate_entry("TST", _below_vwap_session(), prev_close=100.0, cfg=make_cfg())
    assert not sig.triggered
    assert sig.gates["vwap"] is False


def test_entry_reason_names_the_path():
    # entry_reason derives the path from the signal's authoritative reason ("ok (<path>)")
    assert entry_reason(EntrySignal("X", triggered=True, reason="ok (gap-and-go)")) == "entry: gap-and-go"
    # not triggered -> falls back to the signal's own reason
    assert entry_reason(EntrySignal("X", triggered=False, reason="failed: vwap")) == "failed: vwap"
