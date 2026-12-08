# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Shared read-only raw-history store (Phase 2).

The raw market data (bars / fundamentals / volume / universe) is read-only to trading runs when
``data.history_dir`` is configured; only ``ingest`` (allow_write=True) writes it. Without
``history_dir`` the project stays in legacy single-repo mode (writes through ``cache_dir``).
Also pins the fix to the old ``_cached_hourly_volume`` unconditional-write bug.
"""

import datetime as dt
from pathlib import Path

import pandas as pd

from src.sim_common import _cached_history
from src.config import _wrap, history_dir, raw_store_is_shared
from src.data.base import Financials
from src.screener.roce_screener import _cached_financials, _cached_hourly_volume


def make_cfg(tmp_path, shared=False):
    data = {"cache_dir": str(tmp_path / "local")}
    if shared:
        data["history_dir"] = str(tmp_path / "hist")
    return _wrap({
        "roce": {"cache_days": 365},
        "schedule": {"screen_cadence_days": 7},
        "screen": {"hourly_volume_days": 20},
        "data": data,
    })


def sample_fin(symbol="TST"):
    return Financials(symbol=symbol, ebit=[120.0, 110.0, 100.0],
                      total_assets=[1000.0] * 3, current_liabilities=[100.0] * 3,
                      market_cap=5e9, fiscal_dates=["2025-09-30", "2024-09-30", "2023-09-30"])


class FinProvider:
    def __init__(self, result):
        self.result, self.calls = result, 0

    def financials(self, symbol):
        self.calls += 1
        return self.result


# ----- helpers ---------------------------------------------------------------

def test_history_dir_fallback_and_shared_detection(tmp_path):
    legacy = make_cfg(tmp_path, shared=False)
    assert raw_store_is_shared(legacy) is False
    assert history_dir(legacy) == Path(str(tmp_path / "local"))

    shared = make_cfg(tmp_path, shared=True)
    assert raw_store_is_shared(shared) is True
    assert history_dir(shared) == Path(str(tmp_path / "hist"))


# ----- fundamentals: read-only to runs, writable only by ingest --------------

def test_run_does_not_write_shared_fundamentals(tmp_path):
    cfg = make_cfg(tmp_path, shared=True)
    provider = FinProvider(sample_fin())
    got = _cached_financials(cfg, "TST", provider, use_cache=True)  # allow_write=None -> shared => read-only
    assert got is not None and provider.calls == 1
    assert not (tmp_path / "hist" / "fundamentals" / "TST.json").exists()


def test_ingest_writes_shared_fundamentals(tmp_path):
    cfg = make_cfg(tmp_path, shared=True)
    provider = FinProvider(sample_fin())
    _cached_financials(cfg, "TST", provider, use_cache=True, allow_write=True)
    assert (tmp_path / "hist" / "fundamentals" / "TST.json").exists()


def test_legacy_mode_still_writes_fundamentals(tmp_path):
    cfg = make_cfg(tmp_path, shared=False)
    _cached_financials(cfg, "TST", FinProvider(sample_fin()), use_cache=True)
    assert (tmp_path / "local" / "fundamentals" / "TST.json").exists()  # legacy write-through unchanged


# ----- hourly volume: bug fix (no unconditional write) -----------------------

def test_hourly_volume_readonly_in_shared_store(tmp_path):
    cfg = make_cfg(tmp_path, shared=True)
    v = _cached_hourly_volume(cfg, "TST", lambda s, d: 1_000_000.0, use_cache=True)
    assert v == 1_000_000.0
    assert not (tmp_path / "hist" / "hourly_volume" / "TST.json").exists()


def test_hourly_volume_no_write_when_use_cache_false(tmp_path):
    # The old bug wrote unconditionally even for an in-memory view (use_cache=False). Now gated.
    cfg = make_cfg(tmp_path, shared=False)
    _cached_hourly_volume(cfg, "TST", lambda s, d: 42.0, use_cache=False)
    assert not (tmp_path / "local" / "hourly_volume" / "TST.json").exists()


def test_hourly_volume_writes_on_ingest(tmp_path):
    cfg = make_cfg(tmp_path, shared=True)
    _cached_hourly_volume(cfg, "TST", lambda s, d: 42.0, use_cache=True, allow_write=True)
    assert (tmp_path / "hist" / "hourly_volume" / "TST.json").exists()


# ----- bars: read-only to runs ------------------------------------------------

class BarProvider:
    def intraday_history(self, symbol, start, end, bars):
        idx = pd.to_datetime(["2024-01-02 09:30", "2024-01-02 09:35"])
        return pd.DataFrame({"open": [1, 1], "high": [1, 1], "low": [1, 1],
                             "close": [1, 1], "volume": [1, 1]}, index=idx)


def test_run_does_not_write_shared_bars(tmp_path):
    cfg = make_cfg(tmp_path, shared=True)
    out = _cached_history(cfg, "TST", dt.date(2024, 1, 1), dt.date(2024, 1, 3), 5, BarProvider())
    assert len(out) == 2  # data still returned (fetched in-memory)
    assert not (tmp_path / "hist" / "intraday_cache" / "TST_5m.pkl").exists()  # but not persisted


def test_ingest_writes_shared_bars(tmp_path):
    cfg = make_cfg(tmp_path, shared=True)
    _cached_history(cfg, "TST", dt.date(2024, 1, 1), dt.date(2024, 1, 3), 5, BarProvider(), write_back=True)
    assert (tmp_path / "hist" / "intraday_cache" / "TST_5m.pkl").exists()
