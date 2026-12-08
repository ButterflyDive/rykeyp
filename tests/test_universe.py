# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Unit tests for the marketcap universe parser (no network)."""

from src.universe import _parse_screener


def test_parse_screener_filters_and_normalizes():
    payload = {"data": {"table": {"rows": [
        {"symbol": "AAPL", "marketCap": "3450000000000"},   # >$1B -> keep
        {"symbol": "BRK/B", "marketCap": "900000000000"},   # keep, normalize -> BRK-B
        {"symbol": "TINY", "marketCap": "500000000"},       # $0.5B -> drop
        {"symbol": "NOCAP", "marketCap": ""},               # missing cap -> drop
        {"symbol": "ABCDEFG", "marketCap": "2000000000"},   # too long -> junk, drop
        {"symbol": "AAPL", "marketCap": "3450000000000"},   # dup -> once
    ]}}}
    assert _parse_screener(payload, 1_000_000_000) == ["AAPL", "BRK-B"]


def test_parse_screener_alt_shape_and_dollar_format():
    payload = {"data": {"rows": [
        {"symbol": "MSFT", "marketCap": "$2,700,000,000,000"},
    ]}}
    assert _parse_screener(payload, 1_000_000_000) == ["MSFT"]
