# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Integration tests for the screen: only the right names qualify, and the
top-N-by-ROCE cap keeps the best ones. No network — a fake provider feeds
``Financials`` straight in."""

from src.config import load_config
from src.data.base import Financials
from src.screener.roce_screener import load_qualified, run_screen


class ScreenProvider:
    """Minimal DataProvider: only ``financials`` is exercised by the screen."""

    def __init__(self, fins):
        self._fins = fins

    def financials(self, symbol):
        return self._fins.get(symbol)

    def daily_bars(self, *a, **k):  # pragma: no cover - unused by the screen
        raise NotImplementedError

    def intraday_bars(self, *a, **k):  # pragma: no cover - unused by the screen
        raise NotImplementedError


def _cfg(tmp_path, top_n=None):
    cfg = load_config("config.example.yaml")
    cfg.data.cache_dir = str(tmp_path)
    cfg.screen.top_n = top_n
    return cfg


def test_screen_keeps_only_qualifiers(tmp_path):
    fins = {
        "GOOD": Financials("GOOD", [130.0] * 3, [1000.0] * 3, [100.0] * 3, 5e9),    # 14.4%, $5B
        "SMALL": Financials("SMALL", [130.0] * 3, [1000.0] * 3, [100.0] * 3, 5e8),  # ROCE ok, $0.5B
        "LOWROCE": Financials("LOWROCE", [60.0] * 3, [1000.0] * 3, [100.0] * 3, 9e9),  # 6.7% avg < 8%
        "NODATA": None,
    }
    cfg = _cfg(tmp_path)
    res = run_screen(cfg, symbols=list(fins), provider=ScreenProvider(fins),
                     use_cache=False, verbose=False)

    assert {r.symbol for r in res} == {"GOOD"}
    assert load_qualified(cfg) == ["GOOD"]


def test_top_n_keeps_best_roce(tmp_path):
    fins = {
        "A": Financials("A", [130.0] * 3, [1000.0] * 3, [100.0] * 3, 5e9),  # 14.4%
        "B": Financials("B", [180.0] * 3, [1000.0] * 3, [100.0] * 3, 5e9),  # 20.0%
        "C": Financials("C", [150.0] * 3, [1000.0] * 3, [100.0] * 3, 5e9),  # 16.7%
    }
    cfg = _cfg(tmp_path, top_n=2)
    run_screen(cfg, symbols=list(fins), provider=ScreenProvider(fins),
               use_cache=False, verbose=False)

    assert load_qualified(cfg) == ["B", "C"]


class VolProvider(ScreenProvider):
    """ScreenProvider that also reports average hourly volume per symbol."""

    def __init__(self, fins, vols):
        super().__init__(fins)
        self._vols = vols

    def avg_hourly_volume(self, symbol, days=3):
        return self._vols.get(symbol)


def test_hourly_volume_gate_drops_illiquid(tmp_path):
    fins = {
        "LIQ": Financials("LIQ", [130.0] * 3, [1000.0] * 3, [100.0] * 3, 5e9),
        "ILLIQ": Financials("ILLIQ", [130.0] * 3, [1000.0] * 3, [100.0] * 3, 5e9),
    }
    vols = {"LIQ": 800_000, "ILLIQ": 100_000}  # screen.hourly_volume_min default 500k
    cfg = _cfg(tmp_path)
    run_screen(cfg, symbols=list(fins), provider=VolProvider(fins, vols),
               use_cache=False, verbose=False)
    assert load_qualified(cfg) == ["LIQ"]  # top 2 by ROCE, sorted desc
