# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Data-provider abstraction.

A ``DataProvider`` supplies three things the strategy needs:

* ``daily_bars``    — daily OHLCV for the trend filter (EMA50/EMA200, ATR).
* ``intraday_bars`` — minute/5-minute OHLCV (incl. premarket) for VWAP + volume.
* ``financials``    — the figures needed to compute ROCE + market cap.

Implementations: :class:`~src.data.yfinance_provider.YFinanceProvider` (default,
free, delayed) and :class:`~src.data.alpaca_provider.AlpacaProvider` (real-time +
premarket for live runs). Both return bars as a tidy pandas DataFrame with lowercase
``open/high/low/close/volume`` columns and a tz-aware index.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import datetime as dt

import pandas as pd

OHLCV = ["open", "high", "low", "close", "volume"]


def _to_date(v) -> dt.date | None:
    """Coerce a date / ISO-string / None to a ``date`` (None passes through)."""
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


@dataclass
class Financials:
    """Fiscal-year figures for one company, most-recent year first.

    ``ebit[i]``, ``total_assets[i]`` and ``current_liabilities[i]`` are aligned to
    the *same* fiscal year, so ROCE for year ``i`` is well defined. ``fiscal_dates[i]``
    (ISO year-end, same order) lets a *point-in-time* screen use only years known as of a
    past date — see ``roce_by_year(as_of=...)``.
    """

    symbol: str
    ebit: list[float] = field(default_factory=list)
    total_assets: list[float] = field(default_factory=list)
    current_liabilities: list[float] = field(default_factory=list)
    market_cap: float | None = None
    fiscal_dates: list[str] = field(default_factory=list)

    def roce_by_year(self, as_of=None) -> list[float]:
        """ROCE = EBIT / (Total Assets − Current Liabilities), per aligned year (most-recent first).

        With ``as_of`` (a date or ISO string), only fiscal years ending on or before it are included
        — so the screen sees the fundamentals a trader would have had on that date, never the future.
        ``as_of=None`` keeps every year (today's behavior)."""
        cutoff = _to_date(as_of)
        out: list[float] = []
        for i, (ebit, assets, cur_liab) in enumerate(
            zip(self.ebit, self.total_assets, self.current_liabilities)
        ):
            if cutoff is not None:
                fd = self.fiscal_dates[i] if i < len(self.fiscal_dates) else None
                if fd is None or _to_date(fd) > cutoff:
                    continue
            capital_employed = assets - cur_liab
            if capital_employed and capital_employed > 0:
                out.append(ebit / capital_employed)
        return out

    @property
    def years_available(self) -> int:
        return min(len(self.ebit), len(self.total_assets), len(self.current_liabilities))


def standardize_bars(df: pd.DataFrame | None) -> pd.DataFrame:
    """Lowercase columns, keep OHLCV, drop empty rows. Never returns ``None``."""
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=OHLCV)
    df = df.rename(columns={c: str(c).lower() for c in df.columns})
    keep = [c for c in OHLCV if c in df.columns]
    df = df[keep].copy()
    return df.dropna(how="all")


class DataProvider(ABC):
    """Interface every data backend implements."""

    @abstractmethod
    def daily_bars(self, symbol: str, lookback_days: int = 400) -> pd.DataFrame:
        """Daily OHLCV, oldest→newest, tz-aware index."""

    @abstractmethod
    def intraday_bars(
        self,
        symbol: str,
        day: dt.date | None = None,
        bar_minutes: int = 5,
        include_premarket: bool = True,
    ) -> pd.DataFrame:
        """Intraday OHLCV for a single session (defaults to the latest one)."""

    @abstractmethod
    def financials(self, symbol: str) -> Financials | None:
        """Fundamentals for ROCE + market cap, or ``None`` if unavailable."""

    def avg_hourly_volume(self, symbol: str, days: int = 3) -> float | None:
        """Mean volume per regular-hours hourly bar over the last ``days`` sessions.
        Default ``None``; providers that support it (yfinance, alpaca) override."""
        return None

    def intraday_history(self, symbol: str, start: dt.date, end: dt.date,
                         bar_minutes: int = 5) -> pd.DataFrame:
        """Intraday OHLCV across a date range (oldest→newest, tz-aware ET index), for
        the intraday backtest. Default empty; yfinance/alpaca override."""
        return pd.DataFrame(columns=OHLCV)
