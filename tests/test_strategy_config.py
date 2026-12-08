# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Composable strategy file: per-entry exits + a common baseline stop; strategy.yaml is required."""

import pytest

from src.config import (
    _wrap,
    entry_enabled,
    entry_param,
    has_strategy,
    load_config,
    owning_entry,
    resolve_exits,
    strategy_entries,
    strategy_summary,
)


class _Sig:
    def __init__(self, gap=False):
        self.gates = {"gap": gap, "vwap": True}


def _cfg(strategy):
    return _wrap({"strategy": strategy})


STRAT = {
    "common_exit": {"hard_stop": {"description": "stop", "pct": 0.80}},
    "entries": {
        "gap_and_go": {"enabled": True, "params": {"gap_min": 0.05},
                       "exit": {"vwap_cross": {"proximity_pct": 0.0}}},
    },
}


def test_has_strategy_and_enabled():
    cfg = _cfg(STRAT)
    assert has_strategy(cfg)
    assert [n for n, _ in strategy_entries(cfg)] == ["gap_and_go"]
    assert entry_enabled(cfg, "gap_and_go")
    # a disabled entry drops out of strategy_entries
    s2 = {**STRAT, "entries": {"gap_and_go": {**STRAT["entries"]["gap_and_go"], "enabled": False}}}
    assert [n for n, _ in strategy_entries(_cfg(s2))] == []


def test_entry_param_override_else_default():
    cfg = _cfg(STRAT)
    assert entry_param(cfg, "gap_and_go", "gap_min", 0.03) == 0.05    # strategy override
    assert entry_param(cfg, "gap_and_go", "missing", 0.99) == 0.99    # falls back to the default


def test_resolve_exits_common_plus_entry_and_null():
    cfg = _cfg(STRAT)
    # gap_and_go: common stop + its own vwap_cross
    assert resolve_exits(cfg, "gap_and_go") == {"hard_stop": {"pct": 0.80},
                                                "vwap_cross": {"proximity_pct": 0.0}}
    # exit: null -> only the common stop
    s2 = {**STRAT, "entries": {"gap_and_go": {**STRAT["entries"]["gap_and_go"], "exit": None}}}
    assert resolve_exits(_cfg(s2), "gap_and_go") == {"hard_stop": {"pct": 0.80}}


def test_exit_enabled_switch():
    # an exit block with enabled: false is dropped from resolve_exits (kept in the file, just off)
    strat = {
        "common_exit": {"hard_stop": {"pct": 0.80}},
        "entries": {"gap_and_go": {"enabled": True, "params": {"gap_min": 0.05}, "exit": {
            "take_profit": {"enabled": True, "pct": 0.40},
            "peak_rollover": {"enabled": False, "slope_up": 0.25},
        }}},
    }
    assert resolve_exits(_cfg(strat), "gap_and_go") == {"hard_stop": {"pct": 0.80},
                                                        "take_profit": {"pct": 0.40}}  # peak off
    # flip it on -> it appears with its params (description/enabled stripped)
    strat["entries"]["gap_and_go"]["exit"]["peak_rollover"]["enabled"] = True
    assert resolve_exits(_cfg(strat), "gap_and_go")["peak_rollover"] == {"slope_up": 0.25}


def test_shipped_example_exit_switches():
    # the shipped example keeps three exits ON and three OFF via the enabled switch
    cfg = load_config("config.example.yaml")
    kinds = set(resolve_exits(cfg, "gap_and_go"))
    assert kinds == {"hard_stop", "intraday_gain", "take_profit"}
    assert {"soft_exit", "vwap_cross", "peak_rollover"}.isdisjoint(kinds)


def test_owning_entry_fires_on_gap():
    cfg = _cfg(STRAT)
    assert owning_entry(cfg, _Sig(gap=True)) == "gap_and_go"
    assert owning_entry(cfg, _Sig(gap=False)) is None


def test_strategy_summary_lists_entries():
    txt = strategy_summary(_cfg(STRAT))["text"]
    assert "common stop" in txt and "gap_and_go" in txt


def test_strategy_file_required(tmp_path):
    # the trading algorithm must live in strategy.yaml — a missing strategy file is a clear error
    p = tmp_path / "c.yaml"
    p.write_text("strategy_file: nope_missing.yaml\nexecution:\n  broker: simulated\n", encoding="utf-8")
    with pytest.raises(ValueError, match="strategy_file"):
        load_config(str(p))


def test_shipped_example_loads_with_strategy():
    cfg = load_config("config.example.yaml")
    assert has_strategy(cfg)
    assert entry_enabled(cfg, "gap_and_go")
    # sizing + portfolio guards come from strategy.yaml (overlaid onto cfg.sizing)
    assert cfg.sizing.mode == "rank_proportional"
    assert cfg.sizing.max_exposure == 1.0 and cfg.sizing.daily_loss_limit == 0.03
