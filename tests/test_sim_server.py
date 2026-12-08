"""Unit tests for the clock-driven SimulatedServer (no network).

Asserts the server never reveals data past its clock and serves point-in-time fundamentals,
so the live code running against it sees no look-ahead.
"""

import datetime as dt

import pandas as pd
import pytest

from src.config import _wrap
from src.data.base import Financials
from src.data.sim_server import SimulatedServer, trim_financials

ET = "America/New_York"


def make_cfg(tmp_path):
    return _wrap({"data": {"cache_dir": str(tmp_path), "provider": "yfinance", "bar_minutes": 5}})


def daily_df():
    idx = pd.to_datetime(["2024-06-27", "2024-06-28", "2024-07-01", "2024-07-02"]).tz_localize(ET)
    return pd.DataFrame({"open": [1, 2, 3, 4], "high": [1, 2, 3, 4], "low": [1, 2, 3, 4],
                         "close": [10, 11, 12, 13], "volume": [100] * 4}, index=idx)


def intraday_df():
    stamps = [pd.Timestamp(f"{d} {hm}", tz=ET)
              for d in ("2024-07-01", "2024-07-02", "2024-07-03")
              for hm in ("09:30", "09:35", "15:55")]
    idx = pd.DatetimeIndex(stamps)
    n = len(idx)
    return pd.DataFrame({"open": range(n), "high": range(n), "low": range(n),
                         "close": range(n), "volume": [100] * n}, index=idx)


FIN = Financials("X", ebit=[40, 30, 20], total_assets=[100, 100, 100],
                 current_liabilities=[10, 10, 10], market_cap=5e9,
                 fiscal_dates=["2025-12-31", "2023-12-31", "2022-12-31"])


class FakeBacking:
    def daily_bars(self, s, lookback_days=400):
        return daily_df()

    def intraday_history(self, s, start, end, bars=5):
        return intraday_df()

    def financials(self, s):
        return FIN

    def avg_hourly_volume(self, s, days=3):
        return 1_000_000.0


def server(tmp_path):
    return SimulatedServer(make_cfg(tmp_path), "2024-07-01", "2024-07-03", backing=FakeBacking())


# --- point-in-time fundamentals ---------------------------------------------
def test_trim_financials_drops_future_years():
    assert len(trim_financials(FIN, dt.date(2024, 7, 1)).fiscal_dates) == 2  # 2023, 2022
    # as of mid-2023 only the FY ending 2022-12-31 is known (2023/2025 are still future)
    t = trim_financials(FIN, dt.date(2023, 6, 1))
    assert t.fiscal_dates == ["2022-12-31"] and t.ebit == [20]
    # before any fiscal year-end here, nothing is known yet
    assert trim_financials(FIN, dt.date(2022, 6, 1)).fiscal_dates == []


def test_financials_are_point_in_time(tmp_path):
    srv = server(tmp_path)
    srv.set_clock("2024-07-02")
    f = srv.financials("X")
    assert "2025-12-31" not in f.fiscal_dates       # future fiscal year hidden
    assert f.fiscal_dates == ["2023-12-31", "2022-12-31"] and f.ebit == [30, 20]


# --- clock gating on bars ----------------------------------------------------
def test_daily_bars_never_after_clock(tmp_path):
    srv = server(tmp_path)
    srv.set_clock("2024-07-02")
    d = srv.daily_bars("X")
    dates = [ts.date() for ts in d.index]
    assert dates and max(dates) < dt.date(2024, 7, 2)   # only prior closes are "known"


def test_intraday_is_only_the_clock_day(tmp_path):
    srv = server(tmp_path)
    srv.set_clock("2024-07-02")
    i = srv.intraday_bars("X")
    assert {ts.date() for ts in i.index} == {dt.date(2024, 7, 2)}


def test_intraday_history_capped_at_clock(tmp_path):
    srv = server(tmp_path)
    srv.set_clock("2024-07-02")
    h = srv.intraday_history("X", dt.date(2024, 7, 1), dt.date(2024, 7, 3))
    assert max(ts.date() for ts in h.index) <= dt.date(2024, 7, 2)  # 07-03 hidden


def test_advancing_clock_reveals_next_day(tmp_path):
    srv = server(tmp_path)
    srv.set_clock("2024-07-02")
    assert {ts.date() for ts in srv.intraday_bars("X").index} == {dt.date(2024, 7, 2)}
    srv.set_clock("2024-07-03")
    assert {ts.date() for ts in srv.intraday_bars("X").index} == {dt.date(2024, 7, 3)}


def test_session_dates(tmp_path):
    assert server(tmp_path).session_dates("X") == [
        dt.date(2024, 7, 1), dt.date(2024, 7, 2), dt.date(2024, 7, 3)]


# --- the searchsorted date-indexing must return EXACTLY what the old date-filter did --------
def test_slicing_matches_reference_date_filter(tmp_path):
    """intraday_bars / daily_bars / intraday_history return the same rows the old
    `df[[ts.date() OP x for ts in df.index]]` logic would, for every clock."""
    srv = server(tmp_path)
    idf, ddf = srv._load_intraday("X"), srv._load_daily("X")
    for clock in (dt.date(2024, 7, 1), dt.date(2024, 7, 2), dt.date(2024, 7, 3)):
        srv.set_clock(clock)
        ref_i = idf[[ts.date() == clock for ts in idf.index]]
        pd.testing.assert_frame_equal(srv.intraday_bars("X"), ref_i)
        ref_d = ddf[[ts.date() < clock for ts in ddf.index]].tail(400)
        pd.testing.assert_frame_equal(srv.daily_bars("X"), ref_d)
        hi = min(dt.date(2024, 7, 3), clock)
        ref_h = idf[[dt.date(2024, 7, 1) <= ts.date() <= hi for ts in idf.index]]
        pd.testing.assert_frame_equal(
            srv.intraday_history("X", dt.date(2024, 7, 1), dt.date(2024, 7, 3)), ref_h)


def test_last_close_matches_reference(tmp_path):
    srv = server(tmp_path)
    idf = srv._load_intraday("X")
    for day in (dt.date(2024, 6, 30), dt.date(2024, 7, 1),
                dt.date(2024, 7, 2), dt.date(2024, 7, 3)):
        sub = idf[[ts.date() <= day for ts in idf.index]]
        expected = float(sub["close"].iloc[-1]) if len(sub) else None
        assert srv.last_close("X", day) == expected


class _PreMktBacking(FakeBacking):
    def intraday_history(self, s, start, end, bars=5):
        stamps = [pd.Timestamp("2024-07-01 09:00", tz=ET),   # premarket
                  pd.Timestamp("2024-07-01 09:30", tz=ET),
                  pd.Timestamp("2024-07-01 15:55", tz=ET)]
        idx = pd.DatetimeIndex(stamps)
        n = len(idx)
        return pd.DataFrame({"open": range(n), "high": range(n), "low": range(n),
                             "close": range(n), "volume": [100] * n}, index=idx)


def test_returned_frames_are_copies_not_cache_views(tmp_path):
    """Slicing must return a COPY (like the old boolean-mask), so a caller mutating the frame in place
    can't corrupt the cached history and poison later reads — the bug that made a backtest drift."""
    srv = server(tmp_path)
    srv.set_clock("2024-07-02")
    ib = srv.intraday_bars("X")
    ib.iloc[0, ib.columns.get_loc("close")] = -999.0
    assert srv.intraday_bars("X")["close"].iloc[0] != -999.0        # cache intact
    db = srv.daily_bars("X")
    db.iloc[0, db.columns.get_loc("close")] = -999.0
    assert srv.daily_bars("X")["close"].iloc[0] != -999.0
    h = srv.intraday_history("X", dt.date(2024, 7, 1), dt.date(2024, 7, 2))
    h.iloc[0, h.columns.get_loc("close")] = -999.0
    assert srv.intraday_history("X", dt.date(2024, 7, 1), dt.date(2024, 7, 2))["close"].iloc[0] != -999.0


def _shared_cfg(tmp_path):
    return _wrap({"data": {"cache_dir": str(tmp_path / "local"),
                           "history_dir": str(tmp_path / "hist"), "provider": "yfinance",
                           "bar_minutes": 5}})


def test_shared_store_backtest_does_not_write_bars(tmp_path):
    """Regression: a normal (non-read_only) SimulatedServer must NOT persist bars when a shared
    read-only history store is configured — the old ``write_back=not read_only`` overwrote (and
    corrupted) shared pickles during a backtest. Only ``ingest`` may write the store."""
    srv = SimulatedServer(_shared_cfg(tmp_path), "2024-07-01", "2024-07-03", backing=FakeBacking())
    srv.set_clock("2024-07-02")
    _ = srv.intraday_bars("X")  # triggers _load_intraday -> _cached_history
    pkls = list((tmp_path / "hist" / "intraday_cache").glob("*.pkl"))
    assert pkls == []           # shared store untouched
    assert len(srv.intraday_bars("X"))  # bars still served (fetched in-memory)


def test_legacy_mode_still_persists_bars(tmp_path):
    """Without history_dir (legacy single-repo), the server still caches bars as before."""
    cfg = _wrap({"data": {"cache_dir": str(tmp_path / "local"), "provider": "yfinance", "bar_minutes": 5}})
    srv = SimulatedServer(cfg, "2024-07-01", "2024-07-03", backing=FakeBacking())
    srv.set_clock("2024-07-02")
    _ = srv.intraday_bars("X")
    assert list((tmp_path / "local" / "intraday_cache").glob("*.pkl"))  # cached as before


def test_intraday_bars_premarket_toggle(tmp_path):
    srv = SimulatedServer(make_cfg(tmp_path), "2024-07-01", "2024-07-01", backing=_PreMktBacking())
    srv.set_clock("2024-07-01")
    full = srv.intraday_bars("X", include_premarket=True)
    reg = srv.intraday_bars("X", include_premarket=False)
    assert full.index[0].time() == dt.time(9, 0)                 # premarket present with the flag on
    assert all(t.time() >= dt.time(9, 30) for t in reg.index)    # dropped with the flag off
    assert len(reg) == len(full) - 1
