# free signals: https://194-242-56-10.sslip.io/m/gh
"""Intraday exit signals.

Exits are composable and defined in ``strategy.yaml``: a ``common_exit`` baseline stop plus each entry's
own exit set. ``resolve_strategy_exit`` runs every resolved exit kind and returns the earliest trigger.
Exit kinds: ``hard_stop``, ``take_profit``, ``intraday_gain`` (entry-day only), ``vwap_cross``,
``peak_rollover``, ``soft_exit`` — each reads its per-position ``params`` from the strategy file (with a
sensible literal fallback when a param is omitted).
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .indicators import atr, ema, session_vwap
from .sessions import regular_session


@dataclass
class ExitSignal:
    symbol: str
    should_exit: bool = False
    price: float = float("nan")
    vwap: float = float("nan")
    distance_pct: float = float("nan")
    reason: str = ""


def _p(params, key, default):
    """A scan threshold: from the per-position ``params`` dict (from strategy.yaml) if present, else the
    literal ``default``."""
    if params and key in params:
        return params[key]
    return default


# ----- hard take-profit — sell once price is +pct above entry -----
def _tp_pct(cfg, params=None) -> float:
    """The take-profit fraction (per-position param; default 0 = off)."""
    try:
        return float(_p(params, "pct", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def take_profit_scan(reg: pd.DataFrame, after, entry, cfg, params=None):
    """First regular-session bar (after ``after``; None = the whole session) whose close hits the
    hard take-profit target ``entry * (1 + pct)``. Returns ``(ts, close, reason)`` or ``None``.
    Close-based to match the hard-stop convention and keep backtest == live."""
    pct = _tp_pct(cfg, params)
    if pct <= 0 or not entry or reg is None or len(reg) == 0:
        return None
    target = float(entry) * (1 + pct)
    for ts in reg.index:
        if after is not None and ts <= after:
            continue
        close = float(reg["close"].loc[ts])
        if close >= target:
            return ts, close, f"take profit: +{pct:.0%} hard exit"
    return None


# ----- entry-day quick take-profit — bank a fast +pct move on the day the position was opened -----
def _intraday_gain_pct(params=None) -> float:
    """The entry-day gain target fraction (per-position param, default 0.15); 0 = off."""
    try:
        return float(_p(params, "pct", 0.15) or 0)
    except (TypeError, ValueError):
        return 0.0


def intraday_gain_scan(reg: pd.DataFrame, after, entry, entry_date, cfg, params=None):
    """First regular-session bar **on the entry day** whose close reaches ``entry * (1 + pct)``
    (default +15%). Returns ``(ts, close, reason)`` or ``None``.

    Scoped to the entry day so a fast same-day pop is banked (guaranteeing ~+15%) while slower movers
    keep running toward the standing take-profit — the two exits stay meaningful side by side. Close-based
    (realistically fillable live), so backtest == live. ``entry_date`` unknown (e.g. a position
    reconstructed after a restart) => never fires."""
    pct = _intraday_gain_pct(params)
    if pct <= 0 or not entry or entry_date is None or reg is None or len(reg) == 0:
        return None
    target = float(entry) * (1 + pct)
    for ts in reg.index:
        if after is not None and ts <= after:
            continue
        if ts.date() != entry_date:
            continue
        close = float(reg["close"].loc[ts])
        if close >= target:
            return ts, close, f"entry-day +{pct:.0%} target"
    return None


# ----- per-position exits (each takes optional `params` from the resolved exit spec) -----
def _hard_stop_pct(cfg, params=None) -> float:
    return float(_p(params, "pct", 0.80))


def hard_stop_scan(reg: pd.DataFrame, after, entry, cfg, params=None):
    """First bar whose close falls below ``pct * entry`` (downside hard stop). (ts, close, reason)|None."""
    if reg is None or len(reg) == 0 or not entry:
        return None
    pct = _hard_stop_pct(cfg, params)
    hard = pct * float(entry)
    for ts in reg.index:
        if after is not None and ts <= after:
            continue
        close = float(reg["close"].loc[ts])
        if close < hard:
            return ts, close, f"hard stop: below {pct:.0%} of entry"
    return None


def vwap_cross_scan(reg: pd.DataFrame, after, cfg, params=None):
    """Sell when close crosses at/below session VWAP. ``proximity_pct`` widens it to a band above VWAP
    (0 = exact ``price <= VWAP``; >0 = ``price <= VWAP*(1+pct)``). (ts, close, reason) or None."""
    if reg is None or len(reg) == 0:
        return None
    vwap = session_vwap(reg)
    pct = float(_p(params, "proximity_pct", 0.0) or 0.0)
    for ts in reg.index:
        if after is not None and ts <= after:
            continue
        v = vwap.loc[ts]
        if pd.isna(v):
            continue
        close = float(reg["close"].loc[ts])
        if close <= float(v) * (1 + pct):
            return ts, close, ("cross below VWAP" if pct <= 0 else f"within {pct:.0%} of VWAP")
    return None


def soft_exit_scan(reg: pd.DataFrame, after, day_index: int, state: dict, cfg, params=None):
    """Patience exit (the gap_hold soft exit, minus the hard stop): track the running local-max since
    entry; arm when price gives back past ``entry + keep*(local_max-entry)``; exit at the day's last
    close if no new high appears within ``days`` trading days. Tracks ``local_max``/``soft_start_day``
    in ``state`` across sessions. (ts, close, reason) or None."""
    if reg is None or len(reg) == 0:
        return None
    entry = state["entry"]
    keep = float(_p(params, "keep", 0.50))
    days = int(_p(params, "days", 3))
    for ts in reg.index:
        if after is not None and ts <= after:
            continue
        close = float(reg["close"].loc[ts])
        if close > state["local_max"]:                         # new high — cancel the wait, lift the ref
            state["local_max"] = close
            state["soft_start_day"] = None
        mid = entry + keep * (state["local_max"] - entry)
        if state.get("soft_start_day") is None and close < mid:  # gave back the gain -> arm
            state["soft_start_day"] = day_index
    if state.get("soft_start_day") is not None and (day_index - state["soft_start_day"]) >= days:
        ts = reg.index[-1]
        return ts, float(reg["close"].loc[ts]), f"soft exit: no new high in {days} days"
    return None


# ----- mode: peak — slope-rollover + ATR-pullback exit, with an ATR-below-VWAP floor -----
_PEAK_DEFAULTS = {"smooth_bars": 3, "slope_up": 0.25, "slope_down": 0.0,
                  "pullback_atr": 1.0, "floor_atr": 1.5, "atr_period": 14}


def _peak_param(cfg, key, params=None):
    """A peak-exit tuning value: per-position ``params[key]`` override, else the literal default."""
    return _p(params, key, _PEAK_DEFAULTS.get(key))


def _peak_hit(close, v, a, dhat, peak, armed, cfg, params=None):
    """``(should_exit, reason)`` for the peak exit at a single bar.

    Floor: price fell ``floor_atr * ATR`` below VWAP (a real breakdown). Peak: momentum has rolled
    over (the trade was *armed* by a strong slope and the slope has now decayed to ``<= slope_down``)
    AND price has pulled back ``pullback_atr * ATR`` from its running peak (confirmation)."""
    if not (a and a > 0 and v and v > 0):           # ATR/VWAP warming up -> plain VWAP cross
        return (v is not None and close <= v), "cross below VWAP (atr warming up)"
    floor_atr = float(_peak_param(cfg, "floor_atr", params))
    if close <= v - floor_atr * a:
        return True, f"floor: {floor_atr:g}*ATR below VWAP"
    if armed and dhat <= float(_peak_param(cfg, "slope_down", params)) \
            and close <= peak - float(_peak_param(cfg, "pullback_atr", params)) * a:
        return True, "peak rollover + ATR pullback"
    return False, "peak: holding"


def peak_exit_scan(reg: pd.DataFrame, after, state: dict, cfg, params=None):
    """Walk a session's regular-hours bars (after ``after``; None = the whole session) for the peak
    exit. ``state`` carries the running ``peak`` + ``armed`` flag across sessions for a carried trade.
    Returns ``(ts, price, reason)`` of the first exit bar, or ``None``."""
    if reg is None or len(reg) == 0:
        return None
    vwap = session_vwap(reg)
    atr_s = atr(reg, int(_peak_param(cfg, "atr_period", params)))
    slope = ema(reg["close"], int(_peak_param(cfg, "smooth_bars", params))).diff()
    slope_up = float(_peak_param(cfg, "slope_up", params))
    for ts in reg.index:
        if after is not None and ts <= after:
            continue
        close = float(reg["close"].loc[ts])
        v = float(vwap.loc[ts]) if pd.notna(vwap.loc[ts]) else None
        a = float(atr_s.loc[ts]) if pd.notna(atr_s.loc[ts]) else None
        state["peak"] = max(state.get("peak", close), close)
        dhat = (float(slope.loc[ts]) / a) if (a and a > 0 and pd.notna(slope.loc[ts])) else 0.0
        if dhat >= slope_up:
            state["armed"] = True
        should, reason = _peak_hit(close, v, a, dhat, state["peak"], state.get("armed", False), cfg, params)
        if should:
            return ts, close, reason
    return None


# ----- per-position exit runner: dispatch a resolved exit spec (kind + params) to its scan -----
def run_exit_spec(kind, reg, after, state, day_index, cfg, params=None):
    """Run one exit kind's scan with its per-position ``params``. Returns ``(ts, price, reason)`` | None.
    ``vwap_cross`` accepts an optional proximity band; ``peak_rollover``/``soft_exit`` carry state."""
    if kind == "hard_stop":
        return hard_stop_scan(reg, after, state.get("entry"), cfg, params)
    if kind == "take_profit":
        return take_profit_scan(reg, after, state.get("entry"), cfg, params)
    if kind == "intraday_gain":
        return intraday_gain_scan(reg, after, state.get("entry"), state.get("entry_date"), cfg, params)
    if kind == "vwap_cross":
        return vwap_cross_scan(reg, after, cfg, params)
    if kind == "peak_rollover":
        return peak_exit_scan(reg, after, state, cfg, params)
    if kind == "soft_exit":
        return soft_exit_scan(reg, after, day_index, state, cfg, params)
    return None


def new_position_state(entry_price):
    """Fresh per-position exit tracking state (peak / soft_exit fields). Callers add ``entry`` and
    ``entry_name`` around it. Shared by the backtest loop and the live strategy so both track the same
    fields."""
    return {"peak": entry_price, "armed": False, "local_max": entry_price, "soft_start_day": None}


def resolve_strategy_exit(cfg, specs, reg, after, state, day_index):
    """The single source of truth for strategy-file exits: run every resolved exit kind (the position's
    owning-entry exits + the common stop) on ``reg`` and return the **earliest** trigger as
    ``(ts, price, reason)``, or ``None``. ``state`` carries the position's ``entry`` + tracking fields.

    The one exit routine both environments call — the code-live *live-test* (`TrendJoinLong` driven by
    the SimulatedServer) and real-time paper/cash (`TrendJoinLong._strategy_exit`) — so their exits cannot
    drift apart; only the data feeding ``reg`` differs (replayed history vs the live session)."""
    cands = [run_exit_spec(kind, reg, after, state, day_index, cfg, params)
             for kind, params in specs.items()]
    cands = [c for c in cands if c]
    return min(cands, key=lambda c: c[0]) if cands else None


