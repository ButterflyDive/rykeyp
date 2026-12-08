# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Resolve the trading universe (list of symbols) from config.

For ``source: sp500`` we scrape the current S&P 500 constituents from Wikipedia,
cache them to ``<cache_dir>/sp500.json``, and fall back to a static list if the
fetch fails. Symbols are normalised to the dash form brokers expect
(e.g. ``BRK.B`` -> ``BRK-B``).
"""

from __future__ import annotations

import io
import json
import re
import time
from pathlib import Path

from .config import history_dir, raw_store_is_shared

WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NASDAQ_SCREENER_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true"
MARKETCAP_CACHE = "marketcap_universe.json"
CACHE_TTL_SECONDS = 30 * 24 * 3600  # refresh the constituent list monthly
_SYMBOL_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")  # common stock + class shares (BRK-B)

# Static fallback (liquid large caps) used only if the live fetch fails and no
# cache exists. Not the full index — just enough to keep the system runnable.
FALLBACK_SP500 = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "BRK-B", "LLY", "AVGO", "JPM",
    "TSLA", "UNH", "XOM", "V", "PG", "MA", "HD", "COST", "MRK", "ABBV",
    "CVX", "PEP", "ADBE", "KO", "WMT", "CRM", "BAC", "ACN", "MCD", "NFLX",
    "AMD", "LIN", "CSCO", "ORCL", "ABT", "DIS", "WFC", "TMO", "INTC", "QCOM",
]


def _normalize(symbol: str) -> str:
    return symbol.strip().upper().replace(".", "-").replace("/", "-")


def get_universe(cfg, may_write: bool | None = None) -> list[str]:
    """Return the list of symbols to screen/trade, honouring ``max_symbols``.

    ``may_write`` controls whether a fetched universe list is written back to the raw store; default
    (None) writes only in legacy mode, never into a shared read-only store — ``ingest`` passes True."""
    if may_write is None:
        may_write = not raw_store_is_shared(cfg)
    source = cfg.universe.source
    if source == "list":
        symbols = [_normalize(s) for s in cfg.universe.list]
    elif source == "sp500":
        symbols = _load_sp500(history_dir(cfg), may_write=may_write)
    elif source == "marketcap":
        symbols = _marketcap_universe(cfg, may_write=may_write)
    else:  # pragma: no cover - guarded by config validation
        raise ValueError(f"unknown universe.source: {source}")

    cap = cfg.universe.max_symbols
    if cap:
        symbols = symbols[: int(cap)]
    return symbols


def _load_sp500(store_dir: Path, may_write: bool = True) -> list[str]:
    store_dir.mkdir(parents=True, exist_ok=True)
    cache = store_dir / "sp500.json"

    if cache.exists() and (time.time() - cache.stat().st_mtime) < CACHE_TTL_SECONDS:
        cached = _read_cache(cache)
        if cached:
            return cached

    fetched = _fetch_sp500()
    if fetched:
        if may_write:   # a shared read-only history store is populated only by `ingest`
            cache.write_text(json.dumps(fetched), encoding="utf-8")
        return fetched

    # Live fetch failed — use a stale cache if we have one, else the static list.
    cached = _read_cache(cache)
    if cached:
        print("[universe] using stale S&P 500 cache (live fetch failed)")
        return cached
    print("[universe] using static fallback list (no cache, live fetch failed)")
    return list(FALLBACK_SP500)


def _fetch_sp500() -> list[str] | None:
    try:
        import pandas as pd
        import requests

        html = requests.get(
            WIKI_URL,
            headers={"User-Agent": "Mozilla/5.0 (compatible; trend-join-long/0.1)"},
            timeout=20,
        ).text
        tables = pd.read_html(io.StringIO(html))
        df = tables[0]
        symbols = [_normalize(str(s)) for s in df["Symbol"].tolist()]
        symbols = [s for s in symbols if s and s != "NAN"]
        return symbols or None
    except Exception as exc:  # network, parse, or missing dep
        print(f"[universe] S&P 500 fetch failed: {exc}")
        return None


def _read_cache(cache: Path) -> list[str] | None:
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        return data if isinstance(data, list) and data else None
    except Exception:
        return None


# --- marketcap universe: all US tickers > min market cap (Nasdaq screener) ---

def _clean_symbol(sym: str) -> str | None:
    s = str(sym).strip().upper().replace(".", "-").replace("/", "-")
    return s if _SYMBOL_RE.match(s) else None


def _parse_marketcap(v) -> float:
    try:
        return float(str(v).replace("$", "").replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def _parse_screener(payload: dict, min_cap: float) -> list[str]:
    """Symbols with market cap >= min_cap from a Nasdaq screener JSON payload."""
    data = (payload or {}).get("data") or {}
    table = data.get("table") if isinstance(data.get("table"), dict) else None
    rows = (table or {}).get("rows") or data.get("rows") or []
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if _parse_marketcap(row.get("marketCap")) < min_cap:
            continue
        sym = _clean_symbol(row.get("symbol", ""))
        if sym and sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def _fetch_nasdaq(min_cap: float) -> list[str] | None:
    import urllib.request

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        req = urllib.request.Request(NASDAQ_SCREENER_URL, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[universe] Nasdaq screener fetch failed: {exc}")
        return None
    return _parse_screener(payload, min_cap) or None


def _alpaca_tradable(cfg) -> set[str] | None:
    """Active, tradable US-equity symbols from Alpaca (or None if keys/fetch unavailable)."""
    from .config import alpaca_keys_present

    if not alpaca_keys_present(cfg):
        return None
    import urllib.request

    a = cfg.execution.alpaca
    base = (getattr(a, "base_url", None) or "https://paper-api.alpaca.markets").rstrip("/")
    req = urllib.request.Request(
        base + "/v2/assets?status=active&asset_class=us_equity",
        headers={"APCA-API-KEY-ID": a.key, "APCA-API-SECRET-KEY": a.secret},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            assets = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[universe] Alpaca assets fetch failed ({exc}); skipping tradability filter")
        return None
    return {x["symbol"] for x in assets if x.get("tradable")}


def _marketcap_universe(cfg, may_write: bool | None = None) -> list[str]:
    """All US tickers with market cap >= screen.market_cap_min (Nasdaq screener,
    cached), optionally intersected with Alpaca-tradable names."""
    min_cap = float(cfg.screen.market_cap_min)
    hdir = history_dir(cfg)
    if may_write is None:
        may_write = not raw_store_is_shared(cfg)   # shared read-only store is populated only by `ingest`
    cache = hdir / MARKETCAP_CACHE
    ttl = max(int(cfg.schedule.screen_cadence_days), 1) * 86400

    symbols = None
    if cache.exists() and (time.time() - cache.stat().st_mtime) < ttl:
        symbols = _read_cache(cache)
    if not symbols:
        fetched = _fetch_nasdaq(min_cap)
        if fetched:
            if may_write:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(fetched), encoding="utf-8")
            symbols = fetched
        else:
            symbols = _read_cache(cache) or _load_sp500(hdir, may_write=may_write)
            print("[universe] market-cap fetch failed — using cache / S&P 500 fallback")

    if getattr(cfg.universe, "tradable_only", False):
        tradable = _alpaca_tradable(cfg)
        if tradable:
            before = len(symbols)
            symbols = [s for s in symbols if s in tradable]
            print(f"[universe] tradable filter: kept {len(symbols)}/{before} Alpaca-tradable names")
    return symbols
