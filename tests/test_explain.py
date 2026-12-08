# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""explain_entry — recompute & explain the entry decision for a symbol+date (no network)."""

import pandas as pd

from src.config import load_config
from src.explain import explain_entry, format_explanation


def _cfg(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.data.cache_dir = str(tmp_path / "cache")   # explain reads/writes the intraday cache here
    return cfg


class FakeTrigger:
    """A >3% gap that reclaims VWAP -> the gap-and-go path triggers."""

    def intraday_history(self, symbol, start, end, bar_minutes=5):
        idx = pd.DatetimeIndex([pd.Timestamp(f"2024-03-04 {t}", tz="America/New_York")
                                for t in ["09:30", "09:35", "09:40", "09:45"]])
        return pd.DataFrame(
            {"open": [104.0, 104.0, 107.0, 108.0], "high": [104.2, 107.0, 108.0, 108.0],
             "low": [103.8, 104.0, 106.0, 101.0], "close": [104.0, 107.0, 108.0, 101.0],
             "volume": [3e5, 4e5, 3.5e5, 5e5]}, index=idx)

    def daily_bars(self, symbol, lookback_days=400):
        idx = pd.DatetimeIndex([pd.Timestamp(d, tz="America/New_York")
                                for d in ["2024-02-28", "2024-02-29", "2024-03-01"]])
        return pd.DataFrame(
            {"open": [99.0] * 3, "high": [101.0] * 3, "low": [98.0] * 3,
             "close": [99.0, 99.5, 100.0], "volume": [1e6] * 3}, index=idx)   # prev close 100

    def financials(self, symbol):
        return None


class FakeNoCross(FakeTrigger):
    """Price never reclaims VWAP -> no entry, regardless of the gap."""

    def intraday_history(self, symbol, start, end, bar_minutes=5):
        idx = pd.DatetimeIndex([pd.Timestamp(f"2024-03-04 {t}", tz="America/New_York")
                                for t in ["09:30", "09:35", "09:40", "09:45"]])
        return pd.DataFrame(
            {"open": [104.0] * 4, "high": [105.0] * 4, "low": [103.0] * 4,
             "close": [103.0] * 4, "volume": [3e5] * 4}, index=idx)   # always below VWAP


def test_explain_triggered_gap_path(tmp_path):
    r = explain_entry(_cfg(tmp_path), "FAKE", "2024-03-04", provider=FakeTrigger())
    assert r["has_data"] and r["triggered"]
    assert r["gap_pass"] and r["vwap_cross"]
    assert "gap-and-go" in r["reason"]
    assert "TRIGGERED" in format_explanation(r)


def test_explain_not_triggered_no_cross(tmp_path):
    r = explain_entry(_cfg(tmp_path), "FAKE", "2024-03-04", provider=FakeNoCross())
    assert r["has_data"] and not r["triggered"]
    assert r["vwap_cross"] is False
    text = format_explanation(r)
    assert "NOT triggered" in text and "VWAP cross" in text


def test_explain_no_data_for_date(tmp_path):
    # the provider has no bars for this date -> explain says so rather than crashing
    r = explain_entry(_cfg(tmp_path), "FAKE", "2024-03-05", provider=FakeNoCross())
    assert r["has_data"] is False
    assert "no intraday bars" in format_explanation(r)
