# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Run recorder — persists equity, orders, per-symbol metrics, the watchlist, and per-symbol
chart payloads to a SQLite database (``reports/trader.db``) via :class:`src.store.Store`, so the
dashboard can visualise them.

The public methods are unchanged from the old CSV/JSON recorder, so every caller
(`run_once` / `manage_positions` / the engine loop / a backtest) keeps working without edits.
``reset()`` starts a new *run*; the dashboard shows the latest run.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

from .store import Store

DB_FILE = "trader.db"
LIVE_DB = "live.db"     # separate store for the paper/live account (persists across restarts, until reset)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _num(v, n=2):
    """Round to a JSON-friendly number; NaN/inf/None -> None."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return round(x, n)


def _intval(v):
    x = _num(v, 0)
    return int(x) if x is not None else None


def _flag(v):
    return None if v is None else bool(v)


def clean_chart_payload(symbol, bars, markers, overlays=None, sessions=None, ts=None) -> dict:
    """Build the sanitized per-stock chart payload the dashboard renders (rounded, NaN/inf-safe). Shared by
    ``Recorder.snapshot_chart`` (which then persists it) and the dashboard's on-demand chart builder (which
    returns it), so a stored chart and an on-the-fly one have the identical shape."""
    clean_bars = [
        {"time": int(b["time"]),
         "open": _num(b.get("open")), "high": _num(b.get("high")),
         "low": _num(b.get("low")), "close": _num(b.get("close"))}
        for b in bars if b is not None and b.get("time") is not None
    ]
    clean_overlays = {
        name: [{"time": int(p["time"]), "value": _num(p.get("value"))}
               for p in series if p is not None and p.get("time") is not None]
        for name, series in (overlays or {}).items()
    }
    clean_markers = [
        {"time": int(m["time"]), "side": m.get("side"),
         "price": _num(m.get("price")), "qty": _num(m.get("qty"), 4), "status": m.get("status")}
        for m in (markers or []) if m.get("time") is not None
    ]
    clean_sessions = {
        str(date): {"gap": _num(s.get("gap"), 4),
                    "premarket_volume": _intval(s.get("premarket_volume")),
                    "firsthour_volume": _intval(s.get("firsthour_volume")),
                    "triggered": _flag(s.get("triggered")),
                    "exit": s.get("exit")}   # per-session exit context (levels/reached/fired); may be None
        for date, s in (sessions or {}).items()
    }
    return {"symbol": symbol, "updated": ts or _now(), "bars": clean_bars,
            "overlays": clean_overlays, "markers": clean_markers, "sessions": clean_sessions}


class Recorder:
    """Record a run to ``reports/trader.db`` so it can be replayed/visualised later."""

    def __init__(self, cfg, db_file: str | None = None):
        self.cfg = cfg
        d = Path(cfg.reports.dir)
        d.mkdir(parents=True, exist_ok=True)
        self.store = Store(d / (db_file or DB_FILE))

    def _stamp(self) -> str:
        """Default timestamp for recorded rows — the current time in the configured **market timezone**
        (``schedule.timezone``, ET), NOT naive machine-local time. The charts key markers by ET session
        date (``chart_recorder.build_chart``), so a machine ahead of ET (e.g. Asia) would otherwise stamp
        live orders with the *next* calendar date and every marker would be dropped. Falls back to naive
        local time only if the timezone can't be resolved. (The live-test wraps this recorder in
        ``_ClockRecorder``, which always passes an explicit ``ts``, so this default is a live-only path.)"""
        try:
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(self.cfg.schedule.timezone)).isoformat(timespec="seconds")
        except Exception:
            return _now()

    # ----- start a fresh run (was: clear the report files) --------------
    def reset(self, kind: str = "backtest", algorithm=None) -> None:
        """Start a new run so this run's dashboard shows only its own rows."""
        self.store.start_run(kind=kind, algorithm=algorithm)

    def resume(self, kind: str = "live", algorithm=None) -> None:
        """Continue the newest run of ``kind`` (append to it) so the record accumulates across restarts;
        start a fresh one only if none exists yet."""
        if self.store.resume_latest_run(kind) is None:
            self.store.start_run(kind=kind, algorithm=algorithm)

    # ----- order log ----------------------------------------------------
    def log_order(self, symbol, side, qty, price, status, reason="",
                  stop=None, take_profit=None, ts=None) -> None:
        self.store.add_order(
            ts=ts or self._stamp(), symbol=symbol, side=side, qty=_num(qty, 4),
            price=_num(price), stop=_num(stop), take_profit=_num(take_profit),
            status=status, reason=reason)

    # ----- per-symbol watchlist metrics ---------------------------------
    def log_metric(self, symbol, roce=None, current_price=None, vwap=None,
                   premarket_volume=None, firsthour_volume=None, gap=None,
                   uptrend=None, eligible=None, triggered=None, ts=None, rank=None) -> None:
        self.store.add_metric(ts or self._stamp(), symbol, {
            "roce": _num(roce, 4), "rank": _intval(rank),
            "current_price": _num(current_price), "vwap": _num(vwap),
            "premarket_volume": _intval(premarket_volume),
            "firsthour_volume": _intval(firsthour_volume), "gap": _num(gap, 4),
            "uptrend": _flag(uptrend), "eligible": _flag(eligible), "triggered": _flag(triggered),
        })

    # ----- equity / net-worth snapshot ----------------------------------
    def snapshot_equity(self, account, positions, ts=None) -> None:
        ts = ts or self._stamp()
        positions = list(positions or [])
        pos_value = sum(p.market_value for p in positions)
        snap = {
            "ts": ts,
            "equity": _num(account.equity),
            "cash": _num(account.cash),
            "buying_power": _num(getattr(account, "buying_power", None)),
            "positions": [
                {
                    "symbol": p.symbol,
                    "qty": _num(p.qty, 4),
                    "avg_entry": _num(p.avg_entry_price),
                    "current_price": _num(p.current_price),
                    "market_value": _num(p.market_value),
                    "unrealized_pnl": _num((p.current_price - p.avg_entry_price) * p.qty
                                           if p.current_price else 0.0),
                }
                for p in positions
            ],
        }
        self.store.add_equity(
            ts=ts, equity=_num(account.equity), cash=_num(account.cash),
            positions_value=_num(pos_value), n_positions=len(positions),
            positions_json=json.dumps(snap))

    # ----- live watchlist snapshot (overwritten each refresh) -----------
    def snapshot_watchlist(self, rows, ts=None) -> None:
        ts = ts or self._stamp()
        clean = [
            {
                "symbol": r.get("symbol"),
                "rank": _intval(r.get("rank")),
                "roce": _num(r.get("roce"), 4),
                "current_price": _num(r.get("current_price")),
                "vwap": _num(r.get("vwap")),
                "premarket_volume": _intval(r.get("premarket_volume")),
                "firsthour_volume": _intval(r.get("firsthour_volume")),
                "gap": _num(r.get("gap"), 4),
                "uptrend": _flag(r.get("uptrend")),
                "eligible": _flag(r.get("eligible")),
                "triggered": _flag(r.get("triggered")),
            }
            for r in rows
        ]
        # Preserve the designed ROCE / market-cap ranking: rank 1 first, then by ROCE.
        clean.sort(key=lambda x: (x["rank"] if x["rank"] is not None else 10**9,
                                  -(x["roce"] if x["roce"] is not None else -1.0)))
        self.store.write_watchlist({"updated": ts, "rows": clean}, ts=ts)

    # ----- benchmark (e.g. buy-and-hold) net-worth series ---------------
    def snapshot_baseline(self, symbols, series, label=None, ts=None) -> None:
        """Record a reference net-worth series the dashboard overlays on the equity chart.
        ``series`` is ``[{"ts": ..., "value": ...}, ...]``; ``symbols`` are the held names."""
        clean = [{"ts": str(p.get("ts")), "value": _num(p.get("value"))}
                 for p in (series or []) if p is not None and p.get("ts") is not None]
        self.store.write_baseline(
            {"updated": ts or _now(), "label": label or "Buy & hold (top 3)",
             "symbols": list(symbols or []), "series": clean}, ts=ts)

    # ----- per-symbol OHLC / overlay / marker chart ---------------------
    def snapshot_chart(self, symbol, bars, markers, overlays=None, ts=None, sessions=None) -> None:
        """Record a per-stock chart payload for the dashboard's TradingView Lightweight Charts grid.

        ``bars``     : list of ``{"time", "open", "high", "low", "close"}`` (``time`` = epoch secs).
        ``markers``  : list of ``{"time", "side", "price", "qty", "status"}`` (buy/sell arrows; ``status``
                       tells conducted ``filled``/``closed`` from ``skipped`` shadow signals for colouring).
        ``overlays`` : optional ``{name: [{"time", "value"}, ...]}`` indicator lines (VWAP, SMAs).
        ``sessions`` : optional ``{"YYYY-MM-DD": {gap, premarket_volume, firsthour_volume, triggered}}``
                       — per-session entry context the chart's hover tooltip looks up by bar date.
        """
        payload = clean_chart_payload(symbol, bars, markers, overlays, sessions, ts)
        self.store.write_chart(symbol, payload, ts=ts)
