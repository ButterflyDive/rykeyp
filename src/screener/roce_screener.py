# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Stage 1 — fundamental quality screen.

Keep a company only if its **3-year average ROCE ≥ 12%** *and* its **market cap > $1B**
(both configurable). ROCE for a year = EBIT / (Total Assets − Current Liabilities).

The screen is slow (one fundamentals pull per name), so results — and the raw
fundamentals — are cached to disk and refreshed on the ``screen_cadence_days`` schedule.
The surviving names are written to ``<cache_dir>/qualified_universe.json``; everything
downstream trades only those.
"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from statistics import mean

from ..config import cache_dir, history_dir, raw_store_is_shared
from ..data import Financials, make_provider
from ..universe import get_universe

QUALIFIED_FILE = "qualified_universe.json"


@dataclass
class ScreenResult:
    symbol: str
    avg_roce: float
    roce_by_year: list[float] = field(default_factory=list)
    market_cap: float = 0.0
    passed: bool = False
    reason: str = ""
    roce_per_mcap: float = 0.0
    rank: int = 0


def _strictly_declining(roces: list[float]) -> bool:
    """``roces`` is most-recent-first. True if quality eroded each year and the
    latest reading is meaningfully (>20%) below the oldest."""
    if len(roces) < 2:
        return False
    decreasing = all(roces[i] < roces[i + 1] for i in range(len(roces) - 1))
    sharp = roces[0] < 0.8 * roces[-1]
    return decreasing and sharp


def evaluate(fin: Financials, cfg, as_of=None) -> ScreenResult:
    """Apply the ROCE + market-cap rules to one company's fundamentals.

    The ROCE bar scales with history length: a name with >= ``roce.years`` of data
    needs ``roce.min`` (8%); a name too new for that needs the stricter
    ``roce.short_history_min`` (20%). (The average-hourly-volume gate is applied in
    ``run_screen``, which has the data provider.) ``as_of`` makes the ROCE point-in-time —
    only fiscal years known by that date are used (see ``Financials.roce_by_year``)."""
    years = int(cfg.roce.years)
    roces = fin.roce_by_year(as_of=as_of)[:years]
    market_cap = fin.market_cap or 0.0
    n = len(roces)

    if n == 0:
        return ScreenResult(fin.symbol, float("nan"), roces, market_cap, False, "no ROCE data")

    avg = mean(roces)
    full_history = n >= years
    threshold = cfg.roce.min if full_history else cfg.roce.short_history_min

    if market_cap < cfg.screen.market_cap_min:
        return ScreenResult(fin.symbol, avg, roces, market_cap, False,
                            f"market cap ${market_cap/1e9:.2f}B < "
                            f"${cfg.screen.market_cap_min/1e9:.2f}B")
    if avg < threshold:
        hist = f"{years}yr" if full_history else f"{n}yr"
        return ScreenResult(fin.symbol, avg, roces, market_cap, False,
                            f"avg ROCE {avg:.1%} < {threshold:.0%} ({hist} history)")
    if cfg.roce.floor is not None and min(roces) < cfg.roce.floor:
        return ScreenResult(fin.symbol, avg, roces, market_cap, False,
                            f"a year's ROCE {min(roces):.1%} < floor {cfg.roce.floor:.0%}")
    if cfg.roce.reject_declining and _strictly_declining(roces):
        return ScreenResult(fin.symbol, avg, roces, market_cap, False,
                            "ROCE declining sharply 3 yrs running")

    return ScreenResult(fin.symbol, avg, roces, market_cap, True, "ok")


def _read_cached_fin(path) -> Financials | None:
    """Parse a fundamentals cache file, or None if missing/corrupt/too old a format.
    Older caches lack fiscal dates, which point-in-time screening needs -> treat as a miss."""
    if not path.exists():
        return None
    try:
        fin = Financials(**json.loads(path.read_text(encoding="utf-8")))
        return fin if fin.fiscal_dates else None
    except Exception:
        return None


def _may_write_raw(cfg, use_cache: bool, allow_write: bool | None) -> bool:
    """Whether a raw-store write is allowed. Explicit ``allow_write`` wins (``ingest`` passes True);
    otherwise legacy single-repo mode writes through, but a shared read-only store never does."""
    if allow_write is not None:
        return allow_write
    return use_cache and not raw_store_is_shared(cfg)


def _cached_financials(cfg, symbol, provider, use_cache: bool,
                       allow_write: bool | None = None) -> Financials | None:
    """Fundamentals for one symbol, read from the raw-history store, cached for ``roce.cache_days``
    (default a year, since 3-yr ROCE only changes when a new fiscal year posts). If a refresh is
    needed but the provider fails — e.g. Yahoo rate-limits us — fall back to the saved file.

    ``use_cache=False`` skips the fresh-cache read shortcut (e.g. the point-in-time SimulatedServer,
    which trims fiscal years in memory). Writes are gated by ``_may_write_raw`` — only ``ingest``
    (allow_write=True) or legacy mode persist; a shared read-only store is never mutated by a run."""
    cdir = history_dir(cfg) / "fundamentals"
    cdir.mkdir(parents=True, exist_ok=True)
    path = cdir / f"{symbol}.json"
    ttl = max(int(cfg.roce.cache_days), 1) * 86400

    cached = _read_cached_fin(path)
    if use_cache and cached is not None and (time.time() - path.stat().st_mtime) < ttl:
        return cached  # fresh -> no network call

    try:
        fin = provider.financials(symbol)
    except Exception:
        fin = None
    if fin is not None:
        if _may_write_raw(cfg, use_cache, allow_write):
            path.write_text(json.dumps(asdict(fin)), encoding="utf-8")
        return fin
    return cached  # refresh blocked/failed -> keep using the saved file if we have one


def _cached_hourly_volume(cfg, symbol, vol_fn, use_cache: bool,
                          allow_write: bool | None = None) -> float | None:
    """Mean hourly volume over the last `hourly_volume_days`, cached per ticker in the raw store."""
    cdir = history_dir(cfg) / "hourly_volume"
    cdir.mkdir(parents=True, exist_ok=True)
    path = cdir / f"{symbol}.json"
    ttl = max(int(cfg.schedule.screen_cadence_days), 1) * 86400

    if use_cache and path.exists() and (time.time() - path.stat().st_mtime) < ttl:
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("v")
        except Exception:
            pass
    try:
        v = vol_fn(symbol, int(cfg.screen.hourly_volume_days))
    except Exception:
        v = None
    if v is not None and _may_write_raw(cfg, use_cache, allow_write):
        path.write_text(json.dumps({"v": v}), encoding="utf-8")
    return v


def run_screen(cfg, symbols=None, provider=None, use_cache=True, verbose=True,
               as_of=None, write=True, allow_write=None) -> list[ScreenResult]:
    """Run the full screen (concurrently) and persist the qualified set.

    Funnel per name: fundamentals → ROCE/market-cap (`evaluate`) → average hourly
    volume ≥ `screen.hourly_volume_min`. The market-cap floor is enforced upstream by
    the `marketcap` universe; `evaluate`'s check is a safety net. ``as_of`` (date/ISO) runs a
    **point-in-time** screen — ROCE uses only fiscal years known by then (market-cap/volume stay
    present-day; documented residual bias)."""
    provider = provider or make_provider(cfg)
    symbols = symbols if symbols is not None else get_universe(cfg)
    total = len(symbols)
    vol_fn = getattr(provider, "avg_hourly_volume", None)
    vol_min = float(cfg.screen.hourly_volume_min)

    def _screen_one(symbol: str) -> ScreenResult:
        fin = _cached_financials(cfg, symbol, provider, use_cache, allow_write=allow_write)
        if fin is None:
            return ScreenResult(symbol, float("nan"), [], 0.0, False, "no fundamentals")
        res = evaluate(fin, cfg, as_of=as_of)
        if not res.passed or vol_fn is None:
            return res
        v = _cached_hourly_volume(cfg, symbol, vol_fn, use_cache, allow_write=allow_write)
        if v is None or v < vol_min:
            return ScreenResult(symbol, res.avg_roce, res.roce_by_year, res.market_cap, False,
                                f"avg hourly vol {(v or 0)/1e3:.0f}k < {vol_min/1e3:.0f}k")
        return res

    results: list[ScreenResult] = []
    workers = max(1, int(cfg.screen.workers))
    if verbose:
        print(f"Screening {total} names with {workers} workers ...")
    started = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, res in enumerate(ex.map(_screen_one, symbols), 1):
            results.append(res)
            if verbose and (i % 100 == 0 or i == total):
                npass = sum(1 for r in results if r.passed)
                print(f"  [{i}/{total}] scanned, {npass} qualify so far ({time.time()-started:.0f}s)")

    qualified = [r for r in results if r.passed]
    # Rank by ROCE / market cap (higher ratio = more growth headroom); keep ALL passers
    # (screen.top_n optionally caps the list, null = no cap).
    for r in qualified:
        r.roce_per_mcap = (r.avg_roce / r.market_cap) if r.market_cap > 0 else 0.0
    qualified.sort(key=lambda r: r.roce_per_mcap, reverse=True)
    if cfg.screen.top_n is not None:
        qualified = qualified[: int(cfg.screen.top_n)]
    for i, r in enumerate(qualified, 1):
        r.rank = i

    if write:   # the rolling backtest screens at several as-of dates and uses the return value instead
        _write_qualified(cfg, qualified, as_of=as_of)
    if verbose:
        cap = f" (top {cfg.screen.top_n})" if cfg.screen.top_n else ""
        names = ", ".join(r.symbol for r in qualified[:25])
        print(f"\nScreen complete: {len(qualified)}/{total} qualified{cap}, "
              f"ranked by ROCE/mcap: {names}")
    return qualified


def _write_qualified(cfg, qualified: list[ScreenResult], as_of=None) -> None:
    payload = {
        "generated_at": time.time(),
        "params": {
            "roce_min": cfg.roce.min,
            "roce_years": cfg.roce.years,
            "market_cap_min": cfg.screen.market_cap_min,
            "as_of": str(as_of) if as_of is not None else None,
        },
        "symbols": [
            {
                "symbol": r.symbol,
                "rank": r.rank,
                "avg_roce": r.avg_roce,
                "roce_per_mcap": r.roce_per_mcap,
                "roce_by_year": r.roce_by_year,
                "market_cap": r.market_cap,
            }
            for r in qualified
        ],
    }
    out = cache_dir(cfg) / QUALIFIED_FILE
    tmp = out.with_name(out.name + ".tmp")   # write + atomic rename so a reader never sees a partial file
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, out)


def load_qualified(cfg, max_age_days: float | None = None) -> list[str]:
    """Return cached qualified symbols (optionally requiring freshness)."""
    path = cache_dir(cfg) / QUALIFIED_FILE
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if max_age_days is not None:
        age = time.time() - payload.get("generated_at", 0)
        if age > max_age_days * 86400:
            return []
    return [s["symbol"] for s in payload.get("symbols", [])]


def load_qualified_scores(cfg) -> dict[str, float]:
    """Map symbol -> 3-yr average ROCE from the cached qualified set (empty if none)."""
    path = cache_dir(cfg) / QUALIFIED_FILE
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {s["symbol"]: s.get("avg_roce") for s in payload.get("symbols", [])}


def load_qualified_ranks(cfg) -> dict[str, int]:
    """Map symbol -> 1-based rank (by ROCE / market cap) from the cached set."""
    path = cache_dir(cfg) / QUALIFIED_FILE
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {s["symbol"]: int(s.get("rank", i))
            for i, s in enumerate(payload.get("symbols", []), 1)}


def qualified_symbols(cfg, provider=None, refresh_if_stale=True) -> list[str]:
    """Symbols allowed to trade: cached if fresh, otherwise re-run the screen."""
    cached = load_qualified(cfg, max_age_days=cfg.schedule.screen_cadence_days)
    if cached:
        return cached
    if not refresh_if_stale:
        return load_qualified(cfg)  # possibly stale or empty
    return [r.symbol for r in run_screen(cfg, provider=provider)]
