# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Alpaca-backed data provider for live runs.

Provides real-time (IEX feed, free) and premarket bars, which the gap / premarket-
volume gates need. Fundamentals have no Alpaca equivalent, so ``financials`` simply
delegates to yfinance.

Requires ``alpaca-py``. Imports are done lazily so the rest of the system works
without it installed.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd

from .base import DataProvider, Financials, OHLCV, standardize_bars
from .yfinance_provider import yfinance_financials


def _to_et(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    df.index = df.index.tz_convert("America/New_York")
    return df


def _bars_to_df(bars, symbol: str) -> pd.DataFrame:
    df = getattr(bars, "df", None)
    if df is None or df.empty:
        return pd.DataFrame(columns=OHLCV)
    if isinstance(df.index, pd.MultiIndex):
        if symbol in df.index.get_level_values(0):
            df = df.xs(symbol, level=0)
        else:
            df = df.droplevel(0)
    df = standardize_bars(df)
    return _to_et(df)


class AlpacaProvider(DataProvider):
    def __init__(self, key: str, secret: str, feed: str = "iex"):
        from alpaca.data.historical import StockHistoricalDataClient

        self._client = StockHistoricalDataClient(key, secret)
        self._feed = feed

    def daily_bars(self, symbol: str, lookback_days: int = 400) -> pd.DataFrame:
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame

        start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(
            days=int(lookback_days * 1.7) + 10
        )
        req = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=TimeFrame.Day,
            start=start,
            feed=self._feed,
        )
        return _bars_to_df(self._client.get_stock_bars(req), symbol)

    def intraday_bars(
        self,
        symbol: str,
        day: dt.date | None = None,
        bar_minutes: int = 5,
        include_premarket: bool = True,
    ) -> pd.DataFrame:
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

        session = day or dt.date.today()
        # Pull the full extended-hours span for the session (04:00–20:00 ET ≈ 08:00 UTC
        # to next-day 00:00 UTC); we filter to the session below.
        start = dt.datetime.combine(session, dt.time(0, 0), tzinfo=dt.timezone.utc)
        end = start + dt.timedelta(days=1)
        req = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=TimeFrame(bar_minutes, TimeFrameUnit.Minute),
            start=start,
            end=end,
            feed=self._feed,
        )
        df = _bars_to_df(self._client.get_stock_bars(req), symbol)
        if df.empty:
            return df
        sessions = pd.Index([ts.date() for ts in df.index])
        df = df[sessions == session]
        if not include_premarket:
            df = df[[t.time() >= dt.time(9, 30) for t in df.index]]
        return df

    def intraday_history(self, symbol, start, end, bar_minutes: int = 5) -> pd.DataFrame:
        """A date range of intraday bars in one (auto-paginated) request — for backtests."""
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

        s = dt.datetime.combine(start, dt.time(0, 0), tzinfo=dt.timezone.utc)
        e = dt.datetime.combine(end, dt.time(0, 0), tzinfo=dt.timezone.utc) + dt.timedelta(days=1)
        req = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=TimeFrame(bar_minutes, TimeFrameUnit.Minute),
            start=s, end=e, feed=self._feed,
        )
        return _bars_to_df(self._client.get_stock_bars(req), symbol)

    def financials(self, symbol: str) -> Financials | None:
        return yfinance_financials(symbol)

    def avg_hourly_volume(self, symbol: str, days: int = 3) -> float | None:
        # Use consolidated volume (yfinance) for the screen's liquidity gate — Alpaca's
        # free IEX feed reports only a few percent of consolidated volume.
        from .yfinance_provider import yfinance_avg_hourly_volume

        return yfinance_avg_hourly_volume(symbol, days)
