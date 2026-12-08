"""Per-run performance stats from the SQLite store, plus the results CSV exporter.

Sizing-independent: each completed trade is a buy→sell pair (FIFO per symbol) measured as a *percent*
return, so algorithms with different position sizing still compare fairly. Reports trade count, win
rate, compounded total return, average trade return, and max drawdown.

`append_results_csv` writes one row per run to ``reports/algorithm_results.csv`` (algorithm, the
data's date range, and the stats) so single-algorithm runs are easy to compare in a spreadsheet —
this replaced the old in-dashboard Results comparison panel.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from .config import entry_param, strategy_summary

RESULTS_CSV = "algorithm_results.csv"
_CSV_FIELDS = ["created_at", "run_id", "kind", "algorithm", "n_symbols",
               "data_start", "data_end", "start_equity", "end_equity", "total_pnl",
               "trades", "win_rate", "total_return", "avg_return", "max_drawdown",
               "gap_min", "cash_fraction", "strategy"]


def run_stats(store, run_id=None) -> dict:
    """Compute performance for one run (latest if ``run_id`` is None) from its order log."""
    rets: list[float] = []
    opens: dict[str, list[float]] = {}
    for o in store.orders(run_id):
        if o.get("status") == "skipped":
            continue   # shadow trades (signals not taken for lack of cash) — informational only
        price, sym, side = o.get("price"), o.get("symbol"), o.get("side")
        if price is None:
            continue
        if side == "buy":
            opens.setdefault(sym, []).append(price)
        elif side == "sell" and opens.get(sym):
            buy = opens[sym].pop(0)
            if buy:
                rets.append((price - buy) / buy)

    n = len(rets)
    wins = sum(1 for r in rets if r > 0)
    cum, peak, maxdd = 1.0, 1.0, 0.0
    for r in rets:
        cum *= (1 + r)
        peak = max(peak, cum)
        if peak:
            maxdd = max(maxdd, (peak - cum) / peak)
    return {
        "trades": n,
        "win_rate": (wins / n) if n else 0.0,
        "total_return": cum - 1.0,
        "avg_return": (sum(rets) / n) if n else 0.0,
        "max_drawdown": maxdd,
    }


def run_date_range(store, run_id=None) -> tuple[str, str]:
    """``(start, end)`` as ``YYYY-MM-DD`` for a run's traded window, or ``("", "")`` if unknown.

    A backtest's equity curve spans exactly the simulated window, so it's the most accurate; a
    ``charts`` run has no equity, so fall back to the charted bars' epoch span, then the order log."""
    rid = run_id if run_id is not None else store.latest_run_id()
    if rid is None:
        return "", ""
    stamps = [str(r.get("ts")) for r in store.equity(rid) if r.get("ts")]
    stamps = [s for s in stamps if s and s != "None"]
    if stamps:
        return min(stamps)[:10], max(stamps)[:10]
    times = [int(b["time"]) for payload in store.charts(rid).values()
             for b in (payload.get("bars") or []) if b.get("time") is not None]
    if times:
        d0 = datetime.fromtimestamp(min(times), tz=timezone.utc).date()
        d1 = datetime.fromtimestamp(max(times), tz=timezone.utc).date()
        return d0.isoformat(), d1.isoformat()
    stamps = [str(r.get("ts")) for r in store.orders(rid) if r.get("ts") and str(r.get("ts")) != "None"]
    if stamps:
        return min(stamps)[:10], max(stamps)[:10]
    return "", ""


def append_results_csv(cfg, store, run_id=None) -> Path | None:
    """Append one run's performance to ``reports/algorithm_results.csv`` (header written once).

    Called automatically when a ``charts`` / backtest run finishes, so a comparison history
    accumulates over time. Returns the CSV path, or ``None`` if there is no run to record."""
    rid = run_id if run_id is not None else store.latest_run_id()
    if rid is None:
        return None
    meta = next((r for r in store.runs() if r.get("id") == rid), {})
    s = run_stats(store, rid)
    start, end = run_date_range(store, rid)
    orders = store.orders(rid)
    equity = store.equity(rid)
    start_eq = float(cfg.execution.starting_equity)
    end_eq = float(equity[-1]["equity"]) if equity and equity[-1].get("equity") is not None else start_eq
    row = {
        "created_at": meta.get("created_at", ""),
        "run_id": rid,
        "kind": meta.get("kind", ""),
        "algorithm": meta.get("algorithm") or meta.get("kind") or "",
        "n_symbols": len({o["symbol"] for o in orders if o.get("symbol")}),
        "data_start": start,
        "data_end": end,
        "start_equity": round(start_eq, 2),
        "end_equity": round(end_eq, 2),
        "total_pnl": round(end_eq - start_eq, 2),
        "trades": s["trades"],
        "win_rate": round(s["win_rate"], 4),
        "total_return": round(s["total_return"], 4),
        "avg_return": round(s["avg_return"], 4),
        "max_drawdown": round(s["max_drawdown"], 4),
        "gap_min": entry_param(cfg, "gap_and_go", "gap_min", 0.03),
        "cash_fraction": cfg.sizing.cash_fraction,
        "strategy": strategy_summary(cfg)["compact"],
    }
    out = Path(cfg.reports.dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / RESULTS_CSV
    header = ",".join(_CSV_FIELDS)
    try:  # if the columns changed across versions, archive the stale file so the new one is clean
        if path.exists():
            first = path.read_text(encoding="utf-8").split("\n", 1)[0].rstrip("\r")
            if first != header:
                bak = out / f"algorithm_results_old_{datetime.now():%Y%m%d_%H%M%S}.csv"
                try:
                    path.rename(bak)
                except OSError:
                    path.unlink()
    except OSError:
        pass  # can't read/rotate (locked) -> the append below falls back to a per-run file

    if _append_csv_row(path, row):
        return path
    # The main file is locked (commonly: open in Excel). Don't lose the result — write a per-run file.
    fallback = out / f"algorithm_results_{rid}.csv"
    return fallback if _append_csv_row(fallback, row) else None


def _append_csv_row(path: Path, row: dict) -> bool:
    """Append one row (writing the header if the file is new). Returns False if the file can't be
    written (e.g. locked by another program) so the caller can fall back."""
    try:
        write_header = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=_CSV_FIELDS)
            if write_header:
                w.writeheader()
            w.writerow(row)
        return True
    except (PermissionError, OSError):
        return False
