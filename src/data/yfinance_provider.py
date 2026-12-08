"""yfinance-backed data provider (default).

Free and easy, but intraday data is ~15 min delayed and premarket coverage is
limited — good for screening and backtests, not ideal for live execution.
Fundamentals always come from here (Alpaca has none).
"""

from __future__ import annotations

import datetime as dt
import random
import time

import pandas as pd

from .base import DataProvider, Financials, standardize_bars


def _yf_call(fn, tries: int = 3):
    """Call a yfinance function, retrying with backoff on rate-limit errors."""
    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:
            msg = str(exc).lower()
            if attempt < tries - 1 and ("rate" in msg or "too many" in msg or "429" in msg):
                time.sleep(1.5 * (attempt + 1) + random.random())
                continue
            raise

# yfinance row labels drift across versions / filers, so we match by candidates.
_EBIT_ROWS = ["EBIT", "Operating Income", "Ebit", "Normalized EBITDA"]
_ASSET_ROWS = ["Total Assets"]
_CURLIAB_ROWS = ["Current Liabilities", "Total Current Liabilities"]


def _pick_row(df: pd.DataFrame | None, candidates: list[str]) -> pd.Series | None:
    if df is None or df.empty:
        return None
    lower = {str(idx).lower(): idx for idx in df.index}
    for cand in candidates:  # exact (case-insensitive) first
        if cand.lower() in lower:
            return df.loc[lower[cand.lower()]]
    for idx in df.index:  # then substring
        for cand in candidates:
            if cand.lower() in str(idx).lower():
                return df.loc[idx]
    return None


def _market_cap(ticker) -> float | None:
    try:
        fi = _yf_call(lambda: ticker.fast_info)
        mc = fi.get("market_cap") if hasattr(fi, "get") else getattr(fi, "market_cap", None)
        if mc:
            return float(mc)
    except Exception:
        pass
    try:
        mc = _yf_call(lambda: ticker.info).get("marketCap")
        return float(mc) if mc else None
    except Exception:
        return None


def yfinance_financials(symbol: str, years: int = 3) -> Financials | None:
    """Pull aligned EBIT / Total Assets / Current Liabilities + market cap."""
    try:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        income = _yf_call(lambda: ticker.income_stmt)
        balance = _yf_call(lambda: ticker.balance_sheet)
    except Exception as exc:
        print(f"[yfinance] {symbol}: financials fetch failed: {exc}")
        return None

    ebit_row = _pick_row(income, _EBIT_ROWS)
    assets_row = _pick_row(balance, _ASSET_ROWS)
    curliab_row = _pick_row(balance, _CURLIAB_ROWS)
    if ebit_row is None or assets_row is None or curliab_row is None:
        return None

    # Use fiscal-year columns present in BOTH statements, most recent first. Keep up to ~6 years (with
    # each year's end date) so a point-in-time screen can pick the years known as of a past `as_of`.
    common = [c for c in income.columns if c in set(balance.columns)]
    common = sorted(common, reverse=True)[: max(years, 6)]

    ebit: list[float] = []
    assets: list[float] = []
    cur_liab: list[float] = []
    fiscal_dates: list[str] = []
    for col in common:
        e, a, l = ebit_row.get(col), assets_row.get(col), curliab_row.get(col)
        if pd.isna(e) or pd.isna(a) or pd.isna(l):
            continue
        ebit.append(float(e))
        assets.append(float(a))
        cur_liab.append(float(l))
        try:
            fiscal_dates.append(pd.Timestamp(col).date().isoformat())
        except Exception:
            fiscal_dates.append("")

    return Financials(
        symbol=symbol,
        ebit=ebit,
        total_assets=assets,
        current_liabilities=cur_liab,
        market_cap=_market_cap(ticker),
        fiscal_dates=fiscal_dates,
    )


def yfinance_avg_hourly_volume(symbol: str, days: int = 3) -> float | None:
    """Mean **consolidated** volume per regular-hours hourly bar over the last ``days``."""
    import yfinance as yf

    df = standardize_bars(
        _yf_call(lambda: yf.Ticker(symbol).history(period="5d", interval="60m",
                                                   prepost=False, auto_adjust=False))
    )
    if df.empty or "volume" not in df.columns:
        return None
    reg = df[[dt.time(9, 30) <= t.time() < dt.time(16, 0) for t in df.index]]
    if reg.empty:
        return None
    keep = set(sorted({ts.date() for ts in reg.index})[-int(days):])
    recent = reg[[ts.date() in keep for ts in reg.index]]
    return float(recent["volume"].mean()) if len(recent) else None


class YFinanceProvider(DataProvider):
    def daily_bars(self, symbol: str, lookback_days: int = 400) -> pd.DataFrame:
        import yfinance as yf

        start = dt.date.today() - dt.timedelta(days=int(lookback_days * 1.7) + 10)
        df = yf.Ticker(symbol).history(
            start=start.isoformat(), interval="1d", auto_adjust=True
        )
        return standardize_bars(df)

    def intraday_bars(
        self,
        symbol: str,
        day: dt.date | None = None,
        bar_minutes: int = 5,
        include_premarket: bool = True,
    ) -> pd.DataFrame:
        import yfinance as yf

        interval = f"{bar_minutes}m"
        # 1m history is capped at ~7 days; 5m at ~60 days.
        period = "5d" if bar_minutes == 1 else "1mo"
        df = yf.Ticker(symbol).history(
            period=period, interval=interval, prepost=include_premarket, auto_adjust=False
        )
        df = standardize_bars(df)
        if df.empty:
            return df

        sessions = pd.Index([ts.date() for ts in df.index])
        target = day if day is not None else max(sessions)
        return df[sessions == target]

    def intraday_history(self, symbol, start, end, bar_minutes: int = 5) -> pd.DataFrame:
        """A date range of intraday bars (yfinance caps 5m history at ~60 days)."""
        import yfinance as yf

        df = _yf_call(lambda: yf.Ticker(symbol).history(
            start=start.isoformat(),
            end=(end + dt.timedelta(days=1)).isoformat(),
            interval=f"{bar_minutes}m", prepost=True, auto_adjust=False))
        return standardize_bars(df)

    def financials(self, symbol: str) -> Financials | None:
        return yfinance_financials(symbol)

    def avg_hourly_volume(self, symbol: str, days: int = 3) -> float | None:
        return yfinance_avg_hourly_volume(symbol, days)
