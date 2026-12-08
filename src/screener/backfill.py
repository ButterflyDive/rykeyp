# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Best-effort backfill of missing **common-stock** fundamentals.

The ROCE screen needs one ``data/fundamentals/<SYM>.json`` per name. Many universe symbols
have none — most are preferreds / warrants / units / rights with no fundamentals at all.
This fetches the missing *common-stock* names (filtering out obvious non-common securities)
through the cached financials path, so progress persists and re-runs are **resumable**
(names that now have a file are skipped). It is deliberately slow + low-concurrency to avoid
tripping Yahoo's rate-limit; a 429 just yields ``None`` and writes nothing, to retry later.
"""

from __future__ import annotations

import random
import time
from concurrent.futures import ThreadPoolExecutor

from ..config import history_dir
from ..data import make_provider
from ..universe import get_universe
from .roce_screener import _cached_financials

# 5th character of a 5-letter US ticker that marks a non-common security:
# P=preferred, W=warrant, R=rights, U=units, Q=bankruptcy, L=misc, Z=depositary/misc.
_NONCOMMON_5TH = set("PWRUQLZ")


def is_common_stock(symbol: str) -> bool:
    """Heuristic: keep ordinary common shares (incl. class shares like ``BRK-B``); drop the
    obvious preferred / warrant / unit / rights tickers so we don't waste fetches on names
    that have no fundamentals."""
    s = symbol.upper()
    if any(ch.isdigit() for ch in s):
        return False
    base = s.split("-")[0]  # class shares (BRK-B) are still common stock
    if len(base) == 5 and base[4] in _NONCOMMON_5TH:
        return False
    return True


def missing_common_symbols(cfg) -> list[str]:
    """Universe names that are common stock and have no fundamentals cache file yet."""
    fdir = history_dir(cfg) / "fundamentals"
    have = {p.stem for p in fdir.glob("*.json")} if fdir.exists() else set()
    return [s for s in get_universe(cfg)
            if s not in have and is_common_stock(s)]


def run_backfill(cfg, symbols=None, workers: int = 2, verbose: bool = True) -> dict:
    """Fetch+cache fundamentals for the missing common-stock names. Returns a counts dict."""
    provider = make_provider(cfg)
    symbols = symbols if symbols is not None else missing_common_symbols(cfg)
    total = len(symbols)
    counts = {"fetched": 0, "no_data": 0}
    if verbose:
        print(f"Backfilling {total} missing common-stock names with {max(1, workers)} workers "
              f"(slow on purpose — re-run anytime to resume) ...")
    if total == 0:
        return counts

    def _one(sym: str):
        time.sleep(random.random() * 0.3)  # jitter so we don't burst Yahoo
        # allow_write=True: backfill/ingest is the sanctioned writer of the raw store.
        fin = _cached_financials(cfg, sym, provider, use_cache=True, allow_write=True)
        return fin is not None

    started = time.time()
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        for i, ok in enumerate(ex.map(_one, symbols), 1):
            counts["fetched" if ok else "no_data"] += 1
            if verbose and (i % 25 == 0 or i == total):
                print(f"  [{i}/{total}] {counts['fetched']} fetched, "
                      f"{counts['no_data']} no-data ({time.time() - started:.0f}s)")
    if verbose:
        print(f"Backfill done: {counts['fetched']} fetched/ok, "
              f"{counts['no_data']} without fundamentals (retry later for any rate-limited).")
    return counts


def run_ingest(cfg, *, universe=False, fundamentals=False, screen=False, bars=False,
               do_all=False, start=None, end=None, workers=2, verbose=True) -> dict:
    """Populate the shared read-only raw-history store — the ONLY sanctioned writer of raw data
    (bars/fundamentals/volume/universe). Trading runs (backtest + live) read it read-only.

    Targets: ``universe`` (sp500/marketcap lists), ``fundamentals`` (exhaustive missing-common-stock
    sweep), ``screen`` (fundamentals + hourly volume for ROCE passers, writes the local pool), ``bars``
    (intraday 5-min pickles for the qualified pool). Default (nothing selected) = ``screen``."""
    from ..config import history_dir, raw_store_is_shared

    if do_all:
        universe = fundamentals = screen = bars = True
    if not any([universe, fundamentals, screen, bars]):
        screen = True

    if verbose:
        mode = "shared read-only" if raw_store_is_shared(cfg) else "local (legacy fallback)"
        print(f"[ingest] raw store: {history_dir(cfg)}  ({mode})")
    counts: dict = {}

    if universe:
        syms = get_universe(cfg, may_write=True)
        counts["universe"] = len(syms)
        if verbose:
            print(f"[ingest] universe refreshed: {len(syms)} symbols")

    if fundamentals:
        counts["fundamentals"] = run_backfill(cfg, workers=workers, verbose=verbose)

    if screen:
        from .roce_screener import run_screen
        counts["screen_qualified"] = len(run_screen(cfg, use_cache=True, allow_write=True,
                                                     verbose=verbose))

    if bars:
        counts["bars"] = _ingest_bars(cfg, start=start, end=end, verbose=verbose)

    if verbose:
        print(f"[ingest] done: {counts}")
    return counts


def _ingest_bars(cfg, start=None, end=None, bars_min: int = 5, verbose: bool = True) -> dict:
    """Fetch + persist intraday pickles (write_back=True) for the qualified pool over a window."""
    import datetime as dt

    from ..sim_common import _cached_history
    from .roce_screener import load_qualified

    provider = make_provider(cfg)
    syms = load_qualified(cfg) or get_universe(cfg)
    e = dt.date.fromisoformat(end) if end else dt.date.today()
    s = dt.date.fromisoformat(start) if start else (e - dt.timedelta(days=365))
    ok = 0
    for i, sym in enumerate(syms, 1):
        df = _cached_history(cfg, sym, s, e, bars_min, provider, write_back=True)
        if df is not None and len(df):
            ok += 1
        if verbose and (i % 25 == 0 or i == len(syms)):
            print(f"  [ingest bars] {i}/{len(syms)} ({ok} with data)")
    return {"symbols": len(syms), "with_data": ok, "window": f"{s}..{e}"}
