"""Explain *why* a symbol did or didn't trigger an entry on a given date.

Recomputes the entry decision on demand from locally cached (or freshly fetched) intraday bars via
:func:`src.signals.entry.evaluate_entry`, so any symbol/date can be queried after the fact — there is
no extra storage and the answer always reflects the current entry rule (gap-and-go).

    from src.explain import explain_entry, format_explanation
    print(format_explanation(explain_entry(cfg, "NVDA", "2026-06-12")))
"""

from __future__ import annotations

import datetime as dt
import math

from .sim_common import _cached_history, _prev_close, _session_bars
from .config import entry_param
from .data import make_provider
from .signals.entry import evaluate_entry


def _to_date(value) -> dt.date:
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value))


def _finite(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(f) or math.isinf(f)) else f


def explain_entry(cfg, symbol: str, date, provider=None) -> dict:
    """Return a structured breakdown of the entry decision for ``symbol`` on ``date``.

    Uses the on-disk intraday cache when present, else fetches that day's bars from the provider.
    The breakdown names each gate (gap, VWAP cross) so a not-triggered day is explainable.
    """
    symbol = symbol.upper()
    if provider is None:
        # explaining works offline from cached bars; only build a live provider if its deps load
        try:
            provider = make_provider(cfg)
        except Exception:
            provider = None
    d = _to_date(date)
    bars_min = int(cfg.data.bar_minutes)

    hist = _cached_history(cfg, symbol, d, d, bars_min, provider)
    day_bars = _session_bars(hist, d) if hist is not None and len(hist) else None
    if day_bars is None or len(day_bars) == 0:   # cache missed this date -> fetch just this day
        try:
            fresh = provider.intraday_history(symbol, d, d, bars_min)
            day_bars = _session_bars(fresh, d) if fresh is not None and len(fresh) else None
        except Exception:
            day_bars = None

    try:
        daily = provider.daily_bars(symbol)
    except Exception:
        daily = None
    prev_close = _prev_close(daily, d)

    sig = evaluate_entry(symbol, day_bars, prev_close, cfg)

    gap = _finite(sig.gap)
    gap_min = float(entry_param(cfg, "gap_and_go", "gap_min", 0.03))
    return {
        "symbol": symbol,
        "date": d.isoformat(),
        "has_data": day_bars is not None and len(day_bars) > 0,
        "prev_close": _finite(prev_close),
        "triggered": bool(sig.triggered),
        "reason": sig.reason,
        # gap gate
        "gap": gap,
        "gap_min": gap_min,
        "gap_pass": (gap is not None and gap > gap_min),
        # vwap-cross gate
        "vwap_cross": bool(sig.gates.get("vwap")),
        "entry_time": str(sig.entry_time) if sig.entry_time is not None else None,
        "entry_price": _finite(sig.entry_price),
        # context
        "vwap_last": _finite(sig.vwap_last),
        "current_price": _finite(sig.current_price),
        "premarket_volume": _finite(sig.premarket_volume),
        "firsthour_volume": _finite(sig.firsthour_volume),
    }


def _pct(v) -> str:
    return "—" if v is None else f"{v * 100:+.2f}%"


def _mark(ok: bool | None) -> str:
    return "n/a" if ok is None else ("PASS ✓" if ok else "FAIL ✗")


def format_explanation(r: dict) -> str:
    """A human-readable, multi-line summary of an :func:`explain_entry` result."""
    if not r.get("has_data"):
        return (f"{r['symbol']} {r['date']}: no intraday bars available for that date "
                f"(outside the cached/​fetchable window) — cannot evaluate.")

    lines = [f"{r['symbol']} {r['date']} — "
             + ("TRIGGERED" if r["triggered"] else "NOT triggered") + f"  ({r['reason']})", ""]

    # gap gate
    lines.append(f"  Gap gate     : gap {_pct(r['gap'])} vs min {_pct(r['gap_min'])}  -> {_mark(r['gap_pass'])}")

    # vwap-cross gate
    if r["vwap_cross"]:
        at = f" at {r['entry_time']} (price {r['entry_price']:.2f})" if r["entry_price"] is not None else ""
        lines.append(f"  VWAP cross   : price reclaimed session VWAP{at}  -> PASS ✓")
    else:
        lines.append("  VWAP cross   : price never crossed above session VWAP  -> FAIL ✗")

    # bottom line
    lines.append("")
    if r["triggered"]:
        lines.append("  => Entered via gap-and-go (a >gap_min overnight gap reclaimed on a cross above VWAP).")
    elif not r["vwap_cross"]:
        lines.append("  => No entry: price never crossed above session VWAP.")
    else:
        lines.append("  => No entry: VWAP cross happened, but the overnight gap was below gap_min.")
    return "\n".join(lines)
