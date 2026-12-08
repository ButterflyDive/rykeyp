# free signals: https://194-242-56-10.sslip.io/m/gh
"""Stage 3 — gap + VWAP-cross intraday entry.

Buy when BOTH hold for the session:
  * overnight gap > ``gap_min``        (regular open vs prior close)
  * price crosses above session VWAP   (``vwap_mode``)

The VWAP cross is the actual entry instant — a >3% gap usually opens above VWAP, so
the trigger is the *reclaim* after an early dip, which confirms the gap is defended.
Volume is no longer a gate; the trailing-60-minute volume at the cross
(``trailing_hour_volume``) is reported for the position-sizing formula instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pandas as pd

from ..config import entry_enabled, entry_param
from .indicators import session_vwap
from .sessions import MARKET_OPEN, premarket, regular_session


@dataclass
class EntrySignal:
    symbol: str
    triggered: bool = False
    entry_price: float | None = None
    entry_time: object | None = None
    gap: float = float("nan")
    premarket_volume: float = 0.0
    firsthour_volume: float = 0.0
    trailing_hour_volume: float = 0.0
    vwap_at_entry: float = float("nan")
    vwap_last: float = float("nan")
    current_price: float = float("nan")
    gates: dict = field(default_factory=dict)
    reason: str = ""


def entry_reason(sig: "EntrySignal") -> str:
    """The buy-order reason that names the entry path that fired (``"entry: gap-and-go"``).

    Derives from the signal's authoritative ``reason`` (``"ok (<path>)"``). Falls back to the raw reason
    for a non-triggered signal."""
    if not sig.triggered:
        return sig.reason
    r = sig.reason or ""
    if r.startswith("ok (") and r.endswith(")"):
        return "entry: " + r[len("ok ("):-1]
    return "entry"


def _firsthour_cutoff(window_min: int) -> time:
    return (datetime(2000, 1, 1, 9, 30) + timedelta(minutes=window_min)).time()


def _vwap_trigger(reg: pd.DataFrame, vwap: pd.Series, mode: str):
    """Return ``(timestamp, price)`` of the entry bar, or ``None``."""
    close = reg["close"]
    above = close > vwap

    if mode == "above":
        hits = above[above].index
        return (hits[0], float(close.loc[hits[0]])) if len(hits) else None

    # cross_above / breakout: first below->above transition
    crosses = above & ~above.shift(1, fill_value=False)
    candidates = crosses[crosses].index

    if mode == "breakout":
        prior_high = reg["high"].cummax().shift(1)
        for ts in candidates:
            ref = prior_high.loc[ts]
            if pd.isna(ref) or close.loc[ts] > ref:
                return (ts, float(close.loc[ts]))
        return None

    # default: cross_above
    return (candidates[0], float(close.loc[candidates[0]])) if len(candidates) else None


def evaluate_entry(symbol: str, intraday: pd.DataFrame, prev_close: float, cfg) -> EntrySignal:
    """Evaluate the gap-and-go + VWAP-cross entry over one session's bars."""
    if intraday is None or len(intraday) == 0 or not prev_close:
        return EntrySignal(symbol, reason="no intraday data / prev_close")

    reg = regular_session(intraday)
    pre = premarket(intraday)
    if reg.empty:
        return EntrySignal(symbol, reason="no regular-session bars yet")

    reg_open = float(reg["open"].iloc[0]) if "open" in reg.columns else float(reg["close"].iloc[0])
    gap = (reg_open - prev_close) / prev_close
    premarket_volume = float(pre["volume"].sum()) if not pre.empty else 0.0

    cutoff = _firsthour_cutoff(int(entry_param(cfg, "gap_and_go", "window_min", 60)))
    fh = reg[[MARKET_OPEN <= ts.time() < cutoff for ts in reg.index]]
    firsthour_volume = float(fh["volume"].sum())

    # Volume is no longer a gate — only the gap and the VWAP cross trigger a buy. Tunables resolve from
    # the strategy file (entry_param), with sensible literal defaults.
    gap_min = float(entry_param(cfg, "gap_and_go", "gap_min", 0.03))
    vwap_mode = entry_param(cfg, "gap_and_go", "vwap_mode", "cross_above")
    gates = {
        "gap": bool(gap > gap_min),
        "vwap": False,
    }

    vwap = session_vwap(reg)
    trigger = _vwap_trigger(reg, vwap, vwap_mode)
    entry_time = entry_price = None
    vwap_at_entry = float("nan")
    trailing_hour_volume = 0.0
    if trigger is not None:
        gates["vwap"] = True
        entry_time, entry_price = trigger
        vwap_at_entry = float(vwap.loc[entry_time])
        # trailing 60-minute volume up to the cross bar (feeds the sizing formula)
        window_start = entry_time - timedelta(minutes=60)
        mask = (intraday.index > window_start) & (intraday.index <= entry_time)
        trailing_hour_volume = float(intraday.loc[mask, "volume"].sum())

    # Single entry path: gap-and-go — a >gap_min overnight gap reclaimed on a cross above session VWAP.
    gap_on = entry_enabled(cfg, "gap_and_go")
    triggered = gates["vwap"] and gap_on and gates["gap"]
    if triggered:
        reason = "ok (gap-and-go)"
    else:
        missing = [k for k, v in gates.items() if not v]
        reason = "failed: " + ", ".join(missing) if missing else "failed: gap-and-go disabled"

    return EntrySignal(
        symbol=symbol,
        triggered=triggered,
        entry_price=entry_price,
        entry_time=entry_time,
        gap=gap,
        premarket_volume=premarket_volume,
        firsthour_volume=firsthour_volume,
        trailing_hour_volume=trailing_hour_volume,
        vwap_at_entry=vwap_at_entry,
        vwap_last=float(vwap.iloc[-1]) if len(vwap) else float("nan"),
        current_price=float(reg["close"].iloc[-1]),
        gates=gates,
        reason=reason,
    )
