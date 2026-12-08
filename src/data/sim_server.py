# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""A clock-driven data "server" for backtests.

This mimics how the live machine consumes a broker data feed (Alpaca): it answers the
:class:`~src.data.base.DataProvider` interface, but only ever returns data **up to its
internal clock** — never the future. Drive it by advancing the clock one trading day at a
time and running the *real* live strategy (``TrendJoinLong``) against it, so a backtest
exercises the same code path as live (see :mod:`src.sim_runner`).

History is loaded **lazily per symbol** from a backing provider (and cached to disk via the
backtest's per-symbol pickle cache), so only the names the strategy actually asks about get
fetched. Fundamentals are served **point-in-time** — fiscal years ending after the clock are
dropped — which makes the ROCE screen produce no-look-ahead ROCE with no changes to the
screener. Market cap and average volume stay present-day (the same documented residual bias
the existing rolling backtest accepts).
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from .base import DataProvider, Financials, OHLCV


def _as_date(v) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


def trim_financials(fin: Financials, as_of: dt.date) -> Financials:
    """Copy ``fin`` keeping only fiscal years ending on/before ``as_of`` (point-in-time).

    The aligned EBIT / assets / current-liabilities / fiscal-date lists are filtered together
    by index so ROCE stays well defined. Market cap is left present-day. If the record has no
    fiscal dates (an older cache), it is returned unchanged — best effort."""
    if not fin.fiscal_dates:
        return fin
    keep = [i for i, d in enumerate(fin.fiscal_dates)
            if d and _as_date(d) <= as_of]

    def pick(lst):
        return [lst[i] for i in keep if i < len(lst)]

    return Financials(
        symbol=fin.symbol,
        ebit=pick(fin.ebit),
        total_assets=pick(fin.total_assets),
        current_liabilities=pick(fin.current_liabilities),
        market_cap=fin.market_cap,
        fiscal_dates=pick(fin.fiscal_dates),
    )


class SimulatedServer(DataProvider):
    """A historical data feed gated by a movable clock (one trading day at a time)."""

    def __init__(self, cfg, start, end, backing=None, bar_minutes: int | None = None,
                 read_only: bool = False):
        self.cfg = cfg
        self.start = _as_date(start)
        self.end = _as_date(end)
        self.bar_minutes = int(bar_minutes if bar_minutes is not None else cfg.data.bar_minutes)
        # read_only: never write back to the shared intraday-pickle cache (used by the dashboard's
        # on-demand chart builder, so viewing charts can't mutate the trading cache).
        self.read_only = read_only
        if backing is None:
            from . import make_provider

            backing = make_provider(cfg)
        self.backing = backing
        self._clock: dt.date | None = None
        # per-symbol memoised history / fundamentals (loaded once, sliced by the clock)
        self._daily: dict[str, pd.DataFrame] = {}
        self._intraday: dict[str, pd.DataFrame] = {}
        self._fins: dict[str, Financials | None] = {}
        self._vol: dict[str, float | None] = {}
        # Per-symbol bar-date caches so date slicing is O(log n) searchsorted, not an O(rows) Python
        # `.date()` scan on every call (run_once hits these hundreds of times per simulated day).
        self._idates: dict[str, np.ndarray] = {}     # each intraday bar's session date (sorted asc)
        self._ddates: dict[str, np.ndarray] = {}     # each daily bar's date (sorted asc)
        self._idatelist: dict[str, list] = {}        # sorted unique intraday session dates

    # ----- clock --------------------------------------------------------
    def set_clock(self, day) -> None:
        self._clock = _as_date(day)

    @property
    def clock(self) -> dt.date | None:
        return self._clock

    # ----- lazy loaders -------------------------------------------------
    def _load_intraday(self, symbol: str) -> pd.DataFrame:
        if symbol not in self._intraday:
            from ..sim_common import _cached_history

            try:
                # read_only (dashboard) never writes; otherwise defer to _cached_history's own gate
                # (write_back=None) so a shared read-only history store is never mutated by a backtest.
                df = _cached_history(self.cfg, symbol, self.start, self.end, self.bar_minutes,
                                     self.backing, write_back=False if self.read_only else None)
            except Exception:
                df = pd.DataFrame(columns=OHLCV)
            df = df if df is not None else pd.DataFrame(columns=OHLCV)
            self._intraday[symbol] = df
            self._idates[symbol] = df.index.date if len(df) else np.array([], dtype=object)
            self._idatelist[symbol] = sorted(set(self._idates[symbol].tolist()))
        return self._intraday[symbol]

    def _load_daily(self, symbol: str) -> pd.DataFrame:
        if symbol not in self._daily:
            try:
                lookback = (dt.date.today() - self.start).days + 60
                df = self.backing.daily_bars(symbol, lookback_days=max(lookback, 400))
            except Exception:
                df = pd.DataFrame(columns=OHLCV)
            df = df if df is not None else pd.DataFrame(columns=OHLCV)
            self._daily[symbol] = df
            self._ddates[symbol] = df.index.date if len(df) else np.array([], dtype=object)
        return self._daily[symbol]

    def session_dates(self, symbol: str) -> list[dt.date]:
        """Sorted trading-day dates this symbol has intraday bars for (used to build the
        backtest calendar from a liquid reference name)."""
        self._load_intraday(symbol)
        return list(self._idatelist.get(symbol, []))

    def last_close(self, symbol: str, day: dt.date) -> float | None:
        """Last intraday close at/before ``day`` — for marking open positions to market."""
        df = self._intraday.get(symbol)
        if df is None or len(df) == 0 or "close" not in df.columns:
            return None
        hi = int(np.searchsorted(self._idates[symbol], _as_date(day), side="right"))
        return float(df["close"].iloc[hi - 1]) if hi > 0 else None

    # ----- DataProvider interface (clock-gated) -------------------------
    def daily_bars(self, symbol: str, lookback_days: int = 400) -> pd.DataFrame:
        df = self._load_daily(symbol)
        if df is None or len(df) == 0 or self._clock is None:
            return df if df is not None else pd.DataFrame(columns=OHLCV)
        # prior closes are "known"; the current session is delivered via intraday_bars
        hi = int(np.searchsorted(self._ddates[symbol], self._clock, side="left"))  # rows dated < clock
        past = df.iloc[:hi]
        past = past.tail(int(lookback_days)) if lookback_days else past
        return past.copy()   # a COPY (like the old boolean-mask) so callers can't mutate the cached frame

    def intraday_bars(self, symbol: str, day: dt.date | None = None, bar_minutes: int = 5,
                      include_premarket: bool = True) -> pd.DataFrame:
        df = self._load_intraday(symbol)
        if df is None or len(df) == 0:
            return pd.DataFrame(columns=OHLCV)
        target = _as_date(day) if day is not None else self._clock
        if target is None:
            return pd.DataFrame(columns=OHLCV)
        dates = self._idates[symbol]
        lo = int(np.searchsorted(dates, target, side="left"))
        hi = int(np.searchsorted(dates, target, side="right"))
        sub = df.iloc[lo:hi].copy()   # COPY (like the old boolean-mask) — callers must not mutate the cache
        if not include_premarket:
            sub = sub[[t.time() >= dt.time(9, 30) for t in sub.index]]
        return sub

    def intraday_history(self, symbol: str, start, end, bar_minutes: int = 5) -> pd.DataFrame:
        df = self._load_intraday(symbol)
        if df is None or len(df) == 0:
            return pd.DataFrame(columns=OHLCV)
        lo_d, hi_d = _as_date(start), _as_date(end)
        if self._clock is not None:
            hi_d = min(hi_d, self._clock)
        dates = self._idates[symbol]
        lo = int(np.searchsorted(dates, lo_d, side="left"))
        hi = int(np.searchsorted(dates, hi_d, side="right"))
        return df.iloc[lo:hi].copy()   # COPY so callers can't mutate the cached frame

    def financials(self, symbol: str) -> Financials | None:
        if symbol not in self._fins:
            self._fins[symbol] = self._load_financials(symbol)
        fin = self._fins[symbol]
        if fin is None or self._clock is None:
            return fin
        return trim_financials(fin, self._clock)

    def _load_financials(self, symbol: str) -> Financials | None:
        """Prefer the on-disk full-history cache (so a whole-universe re-screen makes **no** network
        calls); only a name without a cache file falls back to the backing provider."""
        from ..config import history_dir
        from ..screener.roce_screener import _read_cached_fin

        fin = _read_cached_fin(history_dir(self.cfg) / "fundamentals" / f"{symbol}.json")
        if fin is not None:
            return fin
        try:
            return self.backing.financials(symbol)
        except Exception:
            return None

    def avg_hourly_volume(self, symbol: str, days: int = 3) -> float | None:
        # Liquidity gate uses present-day consolidated volume (same as the existing backtest);
        # read the on-disk volume cache first, then the backing provider — memoised either way so
        # repeated re-screens across the run don't re-hit the network.
        if symbol not in self._vol:
            self._vol[symbol] = self._load_volume(symbol, days)
        return self._vol[symbol]

    def _load_volume(self, symbol: str, days: int) -> float | None:
        import json

        from ..config import history_dir

        path = history_dir(self.cfg) / "hourly_volume" / f"{symbol}.json"
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8")).get("v")
            except Exception:
                pass
        try:
            return self.backing.avg_hourly_volume(symbol, days)
        except Exception:
            return None
