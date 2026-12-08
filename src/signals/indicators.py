# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Pure indicator math on OHLCV DataFrames (lowercase columns).

Kept dependency-light and side-effect-free so they're easy to unit-test.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential moving average (standard, adjust=False)."""
    return series.ewm(span=period, adjust=False).mean()


def session_vwap(df: pd.DataFrame) -> pd.Series:
    """Cumulative volume-weighted average price across the rows given.

    Pass a single session's bars (e.g. regular hours) so VWAP resets at the open.
    Uses the typical price (H+L+C)/3 per bar.
    """
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = typical * df["volume"]
    cum_vol = df["volume"].cumsum().replace(0, np.nan)
    return pv.cumsum() / cum_vol


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder's Average True Range."""
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    true_range = pd.concat(
        [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    # Wilder smoothing == EMA with alpha = 1/period.
    return true_range.ewm(alpha=1.0 / period, adjust=False).mean()


def rolling_volume_avg(df: pd.DataFrame, window: int = 20) -> pd.Series:
    """Rolling average volume (for volume-expansion checks)."""
    return df["volume"].rolling(window, min_periods=1).mean()
