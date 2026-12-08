# free signals: https://194-242-56-10.sslip.io/m/gh
"""Per-stock chart builder — turns provider bars + the recorded order log into the dashboard's
Lightweight-Charts payload.

Charts are display-only, so they are **not** built during trading. The server backtest builds every traded
symbol's chart **once at the end of the run** (`sim_runner`), and the live/paper dashboard builds a symbol's
chart **on demand** the first time its `/stock` page is opened (`dashboard.chart_payload`). Both call
:func:`build_chart`; only the injected provider differs (the run's in-memory ``SimulatedServer`` for a
backtest, the live provider for the paper account).

Payload shape matches :func:`~src.recorder.clean_chart_payload`: candlesticks + a session-VWAP overlay +
buy/sell/skipped markers (from the order log, coloured by ``status``) + a per-session entry-context map.
"""

from __future__ import annotations

import pandas as pd

from .charts import line_series, lwc_time, ohlc_bars
from .recorder import clean_chart_payload
from .signals.entry import evaluate_entry
from .signals.indicators import session_vwap
from .signals.sessions import regular_session


def _marker_epoch(ts, tz):
    """An order timestamp -> the chart's ET-shifted epoch (the same space bar times use), so the frontend
    snaps the marker to the bar it actually happened on. A live order carries an intraday time (precise
    placement); a day-only backtest stamp lands at midnight and snaps to the session open. Returns
    ``None`` if the timestamp can't be parsed (caller then falls back to the session's first bar)."""
    try:
        t = pd.Timestamp(ts)
    except (ValueError, TypeError):
        return None
    if pd.isna(t):
        return None
    if t.hour == 0 and t.minute == 0 and t.second == 0:
        return None  # a date-only stamp (the server backtest stamps the day) — caller uses session open
    if t.tzinfo is None:
        try:
            t = t.tz_localize(tz)
        except Exception:
            return None
    return lwc_time(t)


def build_chart_series(cfg, provider, sym, start, end):
    """One symbol's candlesticks + session-VWAP overlay + per-session entry context over ``[start, end]``,
    sourced through ``provider.intraday_history``. Returns ``(bars, vwap, sessions, first_bar_by_date)`` or
    ``None`` if there are no bars. Groups by session date in a single pass (no per-day O(n) rescan)."""
    try:
        hist = provider.intraday_history(sym, start, end)
    except Exception:
        return None
    if hist is None or len(hist) == 0:
        return None
    bars, vwap, sessions, first_bar = [], [], {}, {}
    prev_close = None
    for d, day_bars in hist.groupby(hist.index.date):   # one pass, ascending date (sort=True default)
        reg = regular_session(day_bars)
        if reg is None or len(reg) == 0:
            continue
        bars += ohlc_bars(reg)
        vw = session_vwap(reg)
        vwap += line_series(vw)
        first_bar[str(d)] = lwc_time(reg.index[0])
        closes = reg["close"]
        try:
            vwl = float(vw.iloc[-1]); vwl = vwl if vwl == vwl else None   # last VWAP (NaN -> None)
        except Exception:
            vwl = None
        # per-session OHLC/close stats: the tooltip's Exit section uses them to judge whether a (close-based)
        # exit level was reached that day. `close_max`/`close_min` (max/min of bar closes) match how the exit
        # scans check each bar's close. Dropped from the shipped payload (only the derived `exit` ships).
        sess = {"high": float(reg["high"].max()), "low": float(reg["low"].min()),
                "close": float(closes.iloc[-1]), "close_max": float(closes.max()),
                "close_min": float(closes.min()), "vwap": vwl}
        try:  # per-session entry context for the chart's hover tooltip
            sig = evaluate_entry(sym, day_bars, prev_close, cfg)
            sess.update({"gap": sig.gap, "premarket_volume": sig.premarket_volume,
                         "firsthour_volume": sig.firsthour_volume, "triggered": sig.triggered})
        except Exception:
            pass
        sessions[str(d)] = sess
        prev_close = float(closes.iloc[-1])
    if not bars:
        return None
    return bars, vwap, sessions, first_bar


def _holdings(orders):
    """FIFO-reconstruct one symbol's holding periods from its executed order log:
    ``(entry_date, exit_date, entry_price, entry_reason, exit_reason)`` — a still-open position has
    ``exit_date``/``exit_reason`` = ``None``. Same buy→sell matching as ``sim_runner._trades_from_orders``."""
    lots, out = [], []
    for o in sorted(orders, key=lambda r: r.get("ts") or ""):
        if o.get("status") not in ("filled", "closed") or o.get("price") is None:
            continue
        d = str(o.get("ts"))[:10]
        if o.get("side") == "buy":
            lots.append([d, float(o["price"]), o.get("reason") or ""])
        elif lots:                       # sell/closed -> close the earliest open lot
            ed, ep, er = lots.pop(0)
            out.append((ed, d, ep, er, o.get("reason") or ""))
    for ed, ep, er in lots:              # never sold -> held to the end
        out.append((ed, None, ep, er, None))
    return out


def _owning_entry(cfg, reason):
    """The enabled entry whose name matches a buy's ``reason`` string (e.g. 'entry: gap-and-go'), else the
    first enabled entry. Exit levels are uniform across entries in the shipped config, so this only picks
    which exit set to display."""
    from .config import strategy_entries
    ents = strategy_entries(cfg)
    rn = (reason or "").lower().replace("-", "").replace("_", "").replace(" ", "")
    for name, _block in ents:
        if name.lower().replace("_", "") in rn:
            return name
    return ents[0][0] if ents else None


def _attach_exit_context(cfg, orders, sessions):
    """For every session a position was held, add ``sessions[date]['exit']``: the active exits' trigger
    levels (reusing the exit engine's own pct helpers so the numbers match), whether the day's closes
    reached each, and which exit fired that day. Powers the /stock tooltip's Exit section."""
    from .config import has_strategy, resolve_exits
    from .signals.exits import _hard_stop_pct, _intraday_gain_pct, _p, _tp_pct

    if not has_strategy(cfg) or not sessions:
        return                            # exit levels come from strategy.yaml; skip the legacy exit.mode
    dates = sorted(sessions)              # 'YYYY-MM-DD' strings sort chronologically
    for ed, xd, entry, ereason, xreason in _holdings(orders):
        if ed not in sessions or not entry:
            continue
        specs = resolve_exits(cfg, _owning_entry(cfg, ereason))
        end_d = xd if xd is not None else dates[-1]
        for d in dates:
            if not (ed <= d <= end_d):
                continue
            s = sessions[d]
            cmax, cmin, close, vwap = (s.get("close_max"), s.get("close_min"),
                                       s.get("close"), s.get("vwap"))
            levels = []
            for kind, params in specs.items():
                if kind == "hard_stop":
                    lvl = entry * _hard_stop_pct(cfg, params)
                    levels.append({"kind": "hard_stop", "level": round(lvl, 2), "dir": "down",
                                   "reached": bool(cmin is not None and cmin <= lvl)})
                elif kind == "take_profit":
                    lvl = entry * (1 + _tp_pct(cfg, params))
                    levels.append({"kind": "take_profit", "level": round(lvl, 2), "dir": "up",
                                   "reached": bool(cmax is not None and cmax >= lvl)})
                elif kind == "intraday_gain" and d == ed:   # entry-day only
                    lvl = entry * (1 + _intraday_gain_pct(params))
                    levels.append({"kind": "intraday_gain", "level": round(lvl, 2), "dir": "up",
                                   "reached": bool(cmax is not None and cmax >= lvl)})
                elif kind == "vwap_cross" and vwap is not None:
                    lvl = vwap * (1 + float(_p(params, "proximity_pct", 0.0) or 0.0))
                    levels.append({"kind": "vwap_cross", "level": round(lvl, 2), "dir": "down",
                                   "reached": bool(close is not None and close <= lvl)})
                elif kind == "soft_exit":
                    levels.append({"kind": "soft_exit",
                                   "note": f"patience keep={_p(params, 'keep', '—')} days={_p(params, 'days', '—')}"})
            s["exit"] = {"held": True, "entry": round(entry, 2), "entry_date": ed,
                         "day": dates.index(d) - dates.index(ed) + 1,
                         "high": s.get("high"), "low": s.get("low"), "levels": levels,
                         "fired": xreason if (xd is not None and d == xd) else None}


def build_chart(cfg, store, rid, symbol, provider, start, end):
    """Assemble one symbol's full chart payload (the dashboard shape): candlesticks + VWAP overlay +
    buy/sell/skipped markers from run ``rid``'s order log (coloured by ``status``, placed at the order's
    real time, snapped to the nearest bar) + per-session entry & exit context. Returns the cleaned payload
    dict, or ``None`` if the symbol has no bars in ``[start, end]``."""
    ser = build_chart_series(cfg, provider, symbol, start, end)
    if ser is None:
        return None
    bars, vwap, sessions, first_bar = ser
    tz = getattr(cfg.schedule, "timezone", "America/New_York")
    marks = []
    symbol_orders = [o for o in store.orders(rid) if o.get("symbol") == symbol]
    for o in symbol_orders:
        if o.get("price") is None or o.get("status") not in ("filled", "closed", "skipped"):
            continue
        date = str(o.get("ts"))[:10]
        if date not in first_bar:      # order day isn't a charted session — drop the marker
            continue
        t = _marker_epoch(o.get("ts"), tz) or first_bar[date]
        marks.append({"time": t, "side": o.get("side"), "price": float(o["price"]),
                      "qty": float(o.get("qty") or 0), "status": o.get("status")})
    _attach_exit_context(cfg, symbol_orders, sessions)
    return clean_chart_payload(symbol, bars, marks, overlays={"VWAP": vwap}, sessions=sessions)
