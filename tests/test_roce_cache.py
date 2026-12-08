# free signals: https://194-242-56-10.sslip.io/m/gh
"""Cache behavior for fundamentals (no network).

Verifies that `_cached_financials` reuses the on-disk file for a year, survives a
rate-limit/block by falling back to the saved file, and rewrites on a successful refresh.
"""

import json
import os
import time
from dataclasses import asdict

from src.config import _wrap
from src.data.base import Financials
from src.screener.roce_screener import _cached_financials


def make_cfg(tmp_path, cache_days=365):
    return _wrap({
        "roce": {"cache_days": cache_days},
        "data": {"cache_dir": str(tmp_path)},
    })


def sample_fin(symbol="TST", ebit=120.0):
    return Financials(
        symbol=symbol,
        ebit=[ebit, 110.0, 100.0],
        total_assets=[1000.0, 1000.0, 1000.0],
        current_liabilities=[100.0, 100.0, 100.0],
        market_cap=5e9,
        fiscal_dates=["2025-09-30", "2024-09-30", "2023-09-30"],
    )


class FakeProvider:
    """Records calls and returns whatever `result` is (None simulates a Yahoo block)."""

    def __init__(self, result):
        self.result = result
        self.calls = 0

    def financials(self, symbol):
        self.calls += 1
        return self.result


def _write_cache(cfg_cache_dir, fin, age_seconds=0.0):
    cdir = cfg_cache_dir / "fundamentals"
    cdir.mkdir(parents=True, exist_ok=True)
    path = cdir / f"{fin.symbol}.json"
    path.write_text(json.dumps(asdict(fin)), encoding="utf-8")
    if age_seconds:
        old = time.time() - age_seconds
        os.utime(path, (old, old))
    return path


def test_fresh_hit_skips_provider(tmp_path):
    cfg = make_cfg(tmp_path)
    saved = sample_fin()
    _write_cache(tmp_path, saved)  # just written -> fresh
    provider = FakeProvider(result=sample_fin(ebit=999.0))  # would differ if called

    got = _cached_financials(cfg, "TST", provider, use_cache=True)

    assert provider.calls == 0                 # no network
    assert got.ebit[0] == saved.ebit[0]        # returned the cached file


def test_stale_fallback_on_block(tmp_path):
    cfg = make_cfg(tmp_path)
    saved = sample_fin()
    _write_cache(tmp_path, saved, age_seconds=400 * 86400)  # older than 365d TTL -> stale
    provider = FakeProvider(result=None)        # Yahoo rate-limits the refresh

    got = _cached_financials(cfg, "TST", provider, use_cache=True)

    assert provider.calls == 1                  # it tried to refresh
    assert got is not None                       # but did NOT throw the data away
    assert got.ebit == saved.ebit


def test_stale_fallback_on_provider_exception(tmp_path):
    cfg = make_cfg(tmp_path)
    saved = sample_fin()
    path = _write_cache(tmp_path, saved, age_seconds=400 * 86400)

    class Raising:
        calls = 0

        def financials(self, symbol):
            Raising.calls += 1
            raise RuntimeError("429 too many requests")

    got = _cached_financials(cfg, "TST", Raising(), use_cache=True)
    assert got is not None and got.ebit == saved.ebit
    assert path.exists()                         # file untouched


def test_successful_refresh_rewrites_file(tmp_path):
    cfg = make_cfg(tmp_path)
    path = _write_cache(tmp_path, sample_fin(ebit=100.0), age_seconds=400 * 86400)
    fresh = sample_fin(ebit=200.0)               # new fiscal year posted
    provider = FakeProvider(result=fresh)

    got = _cached_financials(cfg, "TST", provider, use_cache=True)

    assert provider.calls == 1
    assert got.ebit[0] == 200.0
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["ebit"][0] == 200.0           # file was overwritten


def test_no_cache_and_block_returns_none(tmp_path):
    cfg = make_cfg(tmp_path)
    provider = FakeProvider(result=None)
    got = _cached_financials(cfg, "MISSING", provider, use_cache=True)
    assert got is None                           # nothing saved, nothing to fall back to
