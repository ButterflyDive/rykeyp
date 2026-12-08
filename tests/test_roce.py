# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Unit tests for the ROCE + market-cap screen (no network)."""

import math

import pytest

from src.config import _wrap
from src.data.base import Financials
from src.screener.roce_screener import evaluate


def make_cfg(**roce_over):
    roce = {"min": 0.12, "years": 3, "floor": 0.08, "reject_declining": True,
            "short_history_min": 0.20}
    roce.update(roce_over)
    return _wrap({"roce": roce, "screen": {"market_cap_min": 1_000_000_000}})


def fin(symbol="TST", ebit=None, assets=None, curliab=None, market_cap=5e9):
    ebit = ebit or [120.0, 110.0, 100.0]
    assets = assets or [1000.0, 1000.0, 1000.0]
    curliab = curliab or [100.0, 100.0, 100.0]
    return Financials(symbol, ebit, assets, curliab, market_cap)


def test_roce_by_year_math():
    roces = fin().roce_by_year()
    # capital employed = 1000 - 100 = 900
    assert roces == pytest.approx([120 / 900, 110 / 900, 100 / 900])


def test_passes_quality_name():
    res = evaluate(fin(), make_cfg())
    assert res.passed
    assert res.avg_roce == pytest.approx((120 + 110 + 100) / 3 / 900)


def test_rejects_small_cap():
    res = evaluate(fin(market_cap=5e8), make_cfg())
    assert not res.passed
    assert "market cap" in res.reason


def test_rejects_low_roce():
    res = evaluate(fin(ebit=[90.0, 90.0, 90.0]), make_cfg())  # 0.10 avg < 0.12
    assert not res.passed
    assert "ROCE" in res.reason


def test_short_history_needs_higher_roce():
    # Only 2 yrs of data: avg ROCE ~12.8% is below the 20% short-history bar -> reject.
    f2 = fin(ebit=[120.0, 110.0], assets=[1000.0, 1000.0], curliab=[100.0, 100.0])
    res = evaluate(f2, make_cfg())
    assert not res.passed
    assert "20%" in res.reason and "history" in res.reason

    # Same 2-yr history but avg ROCE ~22% (>= 20%) -> passes.
    f2_high = fin(ebit=[210.0, 190.0], assets=[1000.0, 1000.0], curliab=[100.0, 100.0])
    assert evaluate(f2_high, make_cfg()).passed


def test_three_year_avg_passes_at_eight_percent():
    f = fin(ebit=[81.0, 81.0, 81.0])  # 81/900 = 9% each -> avg 9%
    assert not evaluate(f, make_cfg()).passed          # < 12% default bar
    assert evaluate(f, make_cfg(min=0.08)).passed       # >= 8%


def test_rejects_sharply_declining_even_if_avg_ok():
    # recent-first ROCE = [0.1222, 0.1444, 0.1667]: avg 0.144 >= 0.12 but eroding hard.
    res = evaluate(fin(ebit=[110.0, 130.0, 150.0]), make_cfg())
    assert not res.passed
    assert "declining" in res.reason


def test_floor_can_be_disabled():
    # One weak year (0.07) below the 0.08 floor but strong average.
    f = fin(ebit=[180.0, 180.0, 63.0])  # 0.20, 0.20, 0.07
    assert evaluate(f, make_cfg()).passed is False
    assert evaluate(f, make_cfg(floor=None)).passed is True


# --- point-in-time: ROCE as known on a past `as_of` date ---------------------
def fin5(market_cap=5e9):
    # 5 fiscal years, most-recent first: recent 2 yrs strong (0.222), older 3 weak (0.111).
    return Financials("PIT", ebit=[200, 200, 100, 100, 100], total_assets=[1000.0] * 5,
                      current_liabilities=[100.0] * 5, market_cap=market_cap,
                      fiscal_dates=["2025-09-30", "2024-09-30", "2023-09-30", "2022-09-30", "2021-09-30"])


def test_roce_by_year_as_of_excludes_future_fiscal_years():
    f = fin5()
    assert f.roce_by_year()[:3] == pytest.approx([200 / 900, 200 / 900, 100 / 900])      # present-day
    # as of mid-2024, only FY ending <= 2024-07-01 are known (2023/2022/2021)
    assert f.roce_by_year(as_of="2024-07-01") == pytest.approx([100 / 900, 100 / 900, 100 / 900])


def test_evaluate_as_of_uses_historical_roce():
    f = fin5()
    assert evaluate(f, make_cfg()).passed                          # present avg ~18.5% >= 12%
    res = evaluate(f, make_cfg(), as_of="2024-07-01")              # point-in-time avg ~11.1% < 12%
    assert not res.passed and res.avg_roce == pytest.approx(100 / 900) and "ROCE" in res.reason
