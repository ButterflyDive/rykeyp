# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Server-driven backtest — runs the **real** live trading code over history.

This is the code-live *live-test* engine: it drives the actual
live strategy (:class:`~src.strategy.TrendJoinLong`, the same object the autonomous engine
uses) against a :class:`~src.data.sim_server.SimulatedServer`. The server gradually feeds
data one trading day at a time — exactly the way the machine consumes Alpaca live — so the
backtest exercises the identical entry / sizing / exit / screening code path.

Each simulated day: advance the server clock, re-screen on the configured cadence
(point-in-time ROCE comes for free because the server trims fundamentals to the clock), then
``manage_positions()`` and ``run_once()`` — the unchanged live methods. Everything is recorded
through the normal :class:`~src.recorder.Recorder` (with the *simulated* day as the timestamp)
so the existing dashboard renders the run.
"""

from __future__ import annotations

import datetime as dt

from .sim_common import IBTrade, _parse_date, _summary
from .broker.simulated import SimulatedBroker
from .chart_recorder import build_chart
from .config import history_dir
from .data.sim_server import SimulatedServer
from .recorder import Recorder
from .screener.roce_screener import load_qualified, run_screen
from .strategy import TrendJoinLong
from .universe import get_universe

_REFERENCES = ("SPY", "AAPL", "MSFT", "QQQ")


class _ClockRecorder:
    """Wraps a :class:`Recorder` so any call that omits ``ts`` is stamped with the simulated
    clock date instead of wall-clock ``now()`` — otherwise the live code would tag every
    backtest row with today's date and the dashboard's time axis would collapse."""

    def __init__(self, rec: Recorder, clock_fn):
        self._rec = rec
        self._clock_fn = clock_fn

    def _ts(self, ts):
        return ts if ts is not None else str(self._clock_fn())

    def log_order(self, *a, ts=None, **k):
        return self._rec.log_order(*a, ts=self._ts(ts), **k)

    def log_metric(self, *a, ts=None, **k):
        return self._rec.log_metric(*a, ts=self._ts(ts), **k)

    def snapshot_equity(self, *a, ts=None, **k):
        return self._rec.snapshot_equity(*a, ts=self._ts(ts), **k)

    def snapshot_watchlist(self, *a, ts=None, **k):
        return self._rec.snapshot_watchlist(*a, ts=self._ts(ts), **k)

    def snapshot_chart(self, *a, ts=None, **k):
        return self._rec.snapshot_chart(*a, ts=self._ts(ts), **k)

    def reset(self, *a, **k):
        return self._rec.reset(*a, **k)

    @property
    def store(self):
        return self._rec.store


def _trades_from_orders(orders: list[dict]) -> list[IBTrade]:
    """Reconstruct trades by FIFO-matching filled sells against filled buys (the live code logs
    orders, not trade pairs). Only realised (closed) round-trips become trades; ``status='skipped'``
    shadow orders are ignored. Returns ``IBTrade`` objects (``.pnl`` + the fields the report prints)."""
    lots: dict[str, list[list]] = {}      # symbol -> [[qty, price, ts], ...]
    trades: list[IBTrade] = []
    for o in sorted(orders, key=lambda r: r.get("ts") or ""):
        if o.get("status") not in ("filled", "closed"):
            continue
        sym, side = o.get("symbol"), o.get("side")
        qty, px = float(o.get("qty") or 0), o.get("price")
        if px is None or qty <= 0:
            continue
        px, ts = float(px), o.get("ts")
        if side == "buy":
            lots.setdefault(sym, []).append([qty, px, ts])
        else:  # sell / closed -> close earliest lot(s)
            remaining = qty
            while remaining > 1e-9 and lots.get(sym):
                lot = lots[sym][0]
                take = min(remaining, lot[0])
                trades.append(IBTrade(sym, lot[2], lot[1], ts, px, take))
                lot[0] -= take
                remaining -= take
                if lot[0] <= 1e-9:
                    lots[sym].pop(0)
    return trades


def run_server_backtest(cfg, start=None, end=None, record=True, control=None,
                        rescreen_cadence_days=None, verbose=True, reference=None) -> dict:
    """Replay ``[start, end]`` by driving the live ``TrendJoinLong`` through a SimulatedServer,
    one trading day per tick. Returns a summary dict shaped like the intraday backtest's."""
    end = _parse_date(end) or dt.date.today()
    start = _parse_date(start) or (end - dt.timedelta(days=90))
    # Reshuffle cadence in CALENDAR days (default ~6 months). The pool is rebuilt this often; ROCE is
    # quarterly, so a long cadence avoids churning the universe on cap/volume noise.
    cadence = int(rescreen_cadence_days or cfg.schedule.rescreen_cadence_days)

    server = SimulatedServer(cfg, start=start, end=end)
    broker = SimulatedBroker(float(cfg.execution.starting_equity), persist=False)
    base_rec = Recorder(cfg)
    base_rec.reset(kind="backtest", algorithm="server")
    rec = _ClockRecorder(base_rec, lambda: server.clock)
    strat = TrendJoinLong(cfg, provider=server, broker=broker, recorder=rec)

    # Candidate set for the screen = names we already have fundamentals for (bounds the work).
    fdir = history_dir(cfg) / "fundamentals"
    have = sorted(p.stem for p in fdir.glob("*.json")) if fdir.exists() else []
    candidates = have or get_universe(cfg)

    # Trading calendar from a liquid reference name's intraday sessions.
    refs = [reference] if reference else list(_REFERENCES)
    days: list[dt.date] = []
    for r in refs:
        days = [d for d in server.session_dates(r) if start <= d <= end]
        if days:
            if verbose:
                print(f"[server-backtest] calendar from {r}: {len(days)} sessions "
                      f"{days[0]} -> {days[-1]}")
            break
    if not days:
        print("[server-backtest] No intraday sessions in range. yfinance only serves ~60 days of "
              "5-min bars — for a multi-month/2-year run set data.provider=alpaca (with keys), or "
              "use a more recent --from. Aborting.")
        return _summary(cfg, start, end, broker.get_account().cash, [], [])

    if verbose:
        print(f"[server-backtest] {len(candidates)} screen candidates, reshuffle every {cadence} "
              f"calendar days (~{cadence/30:.0f}mo), trading {start} -> {end} via the live code path ...")

    equity_curve: list[tuple] = []
    last_screen_date: dt.date | None = None
    baseline_symbols: list[str] = []
    i = 0
    for i, day in enumerate(days):
        if control is not None:
            control.wait_if_paused()
            if control.should_stop():
                break
            control.progress(i + 1, len(days), str(day))
        server.set_clock(day)
        # Feed the simulated broker today's prices so it values the book at market — exactly like the
        # real Alpaca account. The live code's own snapshot_equity is then mark-to-market, unchanged.
        held = [p.symbol for p in broker.get_positions()]
        broker.mark_prices({s: server.last_close(s, day) for s in held})

        if last_screen_date is None or (day - last_screen_date).days >= cadence:
            run_screen(cfg, symbols=candidates, provider=server, use_cache=False,
                       verbose=False, write=True)
            if not baseline_symbols:                       # top-3 ranked at the FIRST screen, held fixed
                baseline_symbols = load_qualified(cfg)[:3]
                # Record the buy-and-hold benchmark NOW (it's a fixed series, independent of how far the
                # run has progressed) so it shows from early in a --watch, not only when the run finishes.
                try:
                    syms, series = _baseline_series(server, baseline_symbols, days,
                                                    float(cfg.execution.starting_equity))
                    if series:
                        base_rec.snapshot_baseline(syms, series)
                except Exception:
                    pass
            last_screen_date = day

        strat.manage_positions(verbose=False)
        strat.run_once(verbose=False)

        equity = broker.get_account().equity   # mark-to-market net worth (cash + open positions @ mark)
        equity_curve.append((day, equity))
        if verbose and (i % 20 == 0 or i == len(days) - 1):
            print(f"  [{i + 1}/{len(days)}] {day}  equity ${equity:,.0f}  "
                  f"({len(broker.get_positions())} open)")
        if control is not None:
            control.step_pause()

    # Leave the book open (like a live account); mark it to the final day and record the final MTM state,
    # then write this run's row to reports/algorithm_results.csv so it shows alongside the others.
    last_day = days[min(i, len(days) - 1)]
    held = [p.symbol for p in broker.get_positions()]
    broker.mark_prices({s: server.last_close(s, last_day) for s in held})
    final_equity = broker.get_account().equity
    base_rec.snapshot_equity(broker.get_account(), broker.get_positions(), ts=str(last_day))

    # Charts are display-only, so build them ONCE now the run is finished — every traded name, from the
    # run's own in-memory server (no per-fill rebuilding during trading, no extra cache I/O).
    server.set_clock(last_day)
    rid = base_rec.store.run_id
    traded = {o["symbol"] for o in base_rec.store.orders(rid)
              if o.get("status") in ("filled", "closed", "skipped")}
    for sym in sorted(traded):
        try:
            payload = build_chart(cfg, base_rec.store, rid, sym, server, start, last_day)
            if payload:
                base_rec.store.write_chart(sym, payload, ts=payload["updated"])
        except Exception as exc:
            if verbose:
                print(f"  [charts] {sym}: {type(exc).__name__}: {exc}")

    try:
        from .stats import RESULTS_CSV, append_results_csv

        out = append_results_csv(cfg, base_rec.store, base_rec.store.run_id)
        if out is None:
            print("[server-backtest] could not write the results CSV (file locked?) — result not recorded.")
        elif out.name != RESULTS_CSV:
            print(f"[server-backtest] {RESULTS_CSV} is locked (open in Excel?) — wrote {out.name} instead.")
    except Exception as exc:
        print(f"[server-backtest] results CSV not written: {type(exc).__name__}: {exc}")

    trades = _trades_from_orders(base_rec.store.orders())
    return _summary(cfg, start, end, final_equity, trades, equity_curve)


def _baseline_series(server, symbols, days, start_equity):
    """Buy-and-hold series: split ``start_equity`` equally across ``symbols`` at ``days[0]``'s price and
    value the fixed shares each day. Returns ``(held_symbols, [{ts, value}, ...])``; names without a
    start price are dropped and the allocation split equally among the rest."""
    if not symbols or not days:
        return [], []
    for s in symbols:            # force the server to load each name's bars (it may not have traded)
        server.session_dates(s)
    p0 = {s: server.last_close(s, days[0]) for s in symbols}
    valid = [s for s in symbols if p0.get(s)]
    if not valid:
        return [], []
    alloc = start_equity / len(valid)
    shares = {s: alloc / p0[s] for s in valid}
    series = [{"ts": str(d),
               "value": round(sum(shares[s] * (server.last_close(s, d) or p0[s]) for s in valid), 2)}
              for d in days]
    return valid, series
