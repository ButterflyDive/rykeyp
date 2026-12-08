# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Market + fundamental data providers."""

from __future__ import annotations

from .base import DataProvider, Financials, OHLCV, standardize_bars


def make_provider(cfg) -> DataProvider:
    """Build the configured DataProvider (yfinance by default)."""
    if cfg.data.provider == "alpaca":
        from .alpaca_provider import AlpacaProvider

        a = cfg.execution.alpaca
        return AlpacaProvider(a.key, a.secret)
    from .yfinance_provider import YFinanceProvider

    return YFinanceProvider()


__all__ = [
    "DataProvider",
    "Financials",
    "OHLCV",
    "standardize_bars",
    "make_provider",
]
