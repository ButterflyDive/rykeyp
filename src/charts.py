# free signals: https://194-242-56-10.sslip.io/m/gh
"""Helpers that turn pandas bars / indicator series into the JSON shapes the dashboard's
TradingView Lightweight Charts grid consumes.

``time`` is epoch seconds shifted by the bar's UTC offset, so Lightweight Charts (which renders
numeric times as UTC) displays the local **ET wall-clock** for intraday data.
"""

from __future__ import annotations

import math

import pandas as pd


def lwc_time(ts) -> int:
    """Epoch seconds for a bar/marker timestamp, ET-shifted for Lightweight Charts. Handles
    tz-aware Timestamps and bare dates (a forced-close marker)."""
    off = getattr(ts, "utcoffset", lambda: None)()
    if off is not None:
        return int(ts.timestamp() + off.total_seconds())
    return int(pd.Timestamp(ts).tz_localize("UTC").timestamp())  # naive/date -> treat as UTC


def ohlc_bars(df: pd.DataFrame) -> list[dict]:
    """``[{time, open, high, low, close}]`` from an OHLCV frame (open/high/low default to close
    on feeds that only carry close)."""
    cols = df.columns
    out: list[dict] = []
    for ts in df.index:
        c = float(df["close"].loc[ts])
        out.append({
            "time": lwc_time(ts),
            "open": float(df["open"].loc[ts]) if "open" in cols else c,
            "high": float(df["high"].loc[ts]) if "high" in cols else c,
            "low": float(df["low"].loc[ts]) if "low" in cols else c,
            "close": c,
        })
    return out


def line_series(series: pd.Series) -> list[dict]:
    """``[{time, value}]`` from a pandas Series, skipping NaN/inf points."""
    out: list[dict] = []
    for ts, v in series.items():
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            out.append({"time": lwc_time(ts), "value": round(fv, 4)})
    return out
