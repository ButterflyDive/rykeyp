"""US trading-session helpers shared by the entry and exit signals.

Splits an intraday OHLCV frame (tz-aware index, ideally America/New_York) into the
regular session (09:30–16:00) and the premarket (< 09:30).
"""

from __future__ import annotations

from datetime import time

import pandas as pd

MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)


def regular_session(df: pd.DataFrame | None) -> pd.DataFrame:
    """Bars during regular trading hours (09:30–16:00)."""
    if df is None or len(df) == 0:
        return df if df is not None else pd.DataFrame()
    return df[[MARKET_OPEN <= ix.time() < MARKET_CLOSE for ix in df.index]]


def premarket(df: pd.DataFrame | None) -> pd.DataFrame:
    """Bars before the regular open (< 09:30)."""
    if df is None or len(df) == 0:
        return df if df is not None else pd.DataFrame()
    return df[[ix.time() < MARKET_OPEN for ix in df.index]]
