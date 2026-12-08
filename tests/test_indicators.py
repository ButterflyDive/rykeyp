# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Unit tests for indicator math."""

import pandas as pd
import pytest

from src.signals.indicators import atr, ema, session_vwap


def test_ema_of_constant_is_constant():
    s = pd.Series([5.0, 5.0, 5.0, 5.0])
    out = ema(s, 3)
    assert out.tolist() == pytest.approx([5.0, 5.0, 5.0, 5.0])
    assert len(out) == len(s)


def test_session_vwap_cumulative():
    df = pd.DataFrame(
        {
            "high": [10.0, 12.0],
            "low": [10.0, 12.0],
            "close": [10.0, 12.0],
            "volume": [100.0, 100.0],
        }
    )
    # bar1 vwap = 10; bar2 vwap = (10*100 + 12*100) / 200 = 11
    assert session_vwap(df).tolist() == pytest.approx([10.0, 11.0])


def test_atr_constant_true_range():
    df = pd.DataFrame(
        {
            "high": [11.0, 12.0, 13.0],
            "low": [9.0, 10.0, 11.0],
            "close": [10.0, 11.0, 12.0],
        }
    )
    # true range is 2 on every bar, so ATR converges to 2
    assert atr(df, period=14).iloc[-1] == pytest.approx(2.0)
