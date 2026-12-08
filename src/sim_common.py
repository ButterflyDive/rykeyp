# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Shared helpers for the code-live *live-test* engine (:mod:`src.sim_runner`).

These small utilities are used by the surviving live-test driver, the simulated data server, the
``explain`` command, and the ingest/backfill path. They were extracted from the retired bespoke
intraday backtest so the code-live engine and its dependants keep working after that engine was
removed.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pandas as pd

from .config import history_dir, raw_store_is_shared, strategy_summary


@dataclass
class IBTrade:
    symbol: str
    entry_time: object
    entry: float
    exit_time: object
    exit: float
    qty: int

    @property
    def pnl(self) -> float:
        return self.qty * (self.exit - self.entry)


def _parse_date(v):
    if v is None:
        return None
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v))


def _cached_history(cfg, symbol, start, end, bars, provider, write_back=None) -> pd.DataFrame:
    """Intraday history for a window, cached per symbol in the raw-history store. ``write_back=False`` is
    a **read-only** mode (dashboard chart builder; any shared read-only store): it reuses any cached
    pickle regardless of age — a past run's bars are fixed — and never writes, so a run/chart can't mutate
    trading data. Default (``None``) writes through in legacy single-repo mode but never in a shared store
    (``data.history_dir`` set) — there, only ``ingest`` populates the pickles."""
    if write_back is None:
        write_back = not raw_store_is_shared(cfg)
    cdir = history_dir(cfg) / "intraday_cache"
    cdir.mkdir(parents=True, exist_ok=True)
    path = cdir / f"{symbol}_{bars}m.pkl"
    fresh = path.exists() and (not write_back
                               or (dt.datetime.now().timestamp() - path.stat().st_mtime) < 86400)
    if fresh:
        try:
            df = pd.read_pickle(path)
            # reuse only if the cached pickle actually covers the requested window's start; otherwise a
            # short cache (e.g. last 3 months) would silently shadow a longer (e.g. 2-year) live-test.
            if len(df) and df.index.min().date() <= start:
                return df
        except Exception:
            pass
    try:
        df = provider.intraday_history(symbol, start, end, bars)
    except Exception:
        df = pd.DataFrame()
    if df is not None and len(df) and write_back:
        try:
            df.to_pickle(path)
        except Exception:
            pass
    return df if df is not None else pd.DataFrame()


def _session_bars(hist: pd.DataFrame, d: dt.date) -> pd.DataFrame:
    return hist[[ts.date() == d for ts in hist.index]]


def _prev_close(daily, d) -> float | None:
    if daily is None or len(daily) == 0:
        return None
    prior = daily[[ts.date() < d for ts in daily.index]]
    return float(prior["close"].iloc[-1]) if len(prior) else None


def _summary(cfg, start, end, final_equity, trades, equity_curve) -> dict:
    start_eq = float(cfg.execution.starting_equity)
    wins = [t for t in trades if t.pnl > 0]
    peak, maxdd = start_eq, 0.0
    for _, e in equity_curve:
        peak = max(peak, e)
        maxdd = max(maxdd, (peak - e) / peak if peak else 0.0)
    return {
        "start": str(start), "end": str(end), "trades": trades,
        "strategy": strategy_summary(cfg)["text"],
        "n_trades": len(trades),
        "win_rate": len(wins) / len(trades) if trades else 0.0,
        "avg_pnl": sum(t.pnl for t in trades) / len(trades) if trades else 0.0,
        "total_pnl": final_equity - start_eq,
        "total_return": (final_equity - start_eq) / start_eq,
        "end_equity": final_equity,
        "max_drawdown": maxdd,
    }


def print_run_report(r: dict) -> None:
    print(f"\n=== Live-test  {r['start']} -> {r['end']} ===")
    if r.get("strategy"):
        print("  " + r["strategy"].replace("\n", "\n  "))
    print(f"  trades        : {r['n_trades']}")
    print(f"  win rate      : {r['win_rate']:.1%}")
    print(f"  avg P&L/trade : ${r['avg_pnl']:,.0f}")
    print(f"  total return  : {r['total_return']:+.1%}")
    print(f"  max drawdown  : {r['max_drawdown']:.1%}")
    print(f"  end equity    : ${r['end_equity']:,.0f}")
    for t in r["trades"][-12:]:
        print(f"    {t.symbol:<6} {t.entry_time} -> {t.exit_time}  "
              f"{t.qty} @ {t.entry:.2f} -> {t.exit:.2f}  P&L ${t.pnl:,.0f}")
