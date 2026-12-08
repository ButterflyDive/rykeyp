# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Market-hours-aware autonomous loop.

Each tick (while the market is open): manage existing positions, then scan for new
entries. The slow ROCE screen refreshes itself on its own cadence inside
``qualified_symbols`` — no separate scheduler needed. Run with ``python -m src.main run``.
"""

from __future__ import annotations

import datetime as dt
import time

from .strategy import TrendJoinLong


def _is_market_hours(cfg) -> bool:
    """Regular US session check (weekday, 09:30–16:00 ET). Ignores holidays —
    Alpaca's clock (used when broker=alpaca) handles those precisely."""
    try:
        from zoneinfo import ZoneInfo

        now = dt.datetime.now(ZoneInfo(cfg.schedule.timezone))
    except Exception:
        now = dt.datetime.now()
    if now.weekday() >= 5:  # Sat/Sun
        return False
    open_t = now.replace(hour=9, minute=30, second=0, microsecond=0)
    close_t = now.replace(hour=16, minute=0, second=0, microsecond=0)
    return open_t <= now <= close_t


def market_is_open(cfg, broker) -> bool:
    # Prefer the broker's authoritative clock (Alpaca); fall back to local hours.
    is_open = getattr(broker, "is_market_open", None)
    if cfg.execution.broker == "alpaca" and callable(is_open):
        try:
            return broker.is_market_open()
        except Exception:
            pass
    return _is_market_hours(cfg)


def run_engine(cfg, max_ticks: int | None = None, reset: bool = False) -> None:
    # Record to a SEPARATE, persistent store (reports/live.db) that accumulates across restarts until
    # explicitly reset — kept isolated from the backtest DB.
    from .recorder import LIVE_DB, Recorder

    rec = Recorder(cfg, db_file=LIVE_DB)
    if reset:
        rec.reset(kind="live", algorithm="paper")
        print("[engine] started a fresh paper record (reports/live.db).")
    else:
        rec.resume(kind="live", algorithm="paper")
    strat = TrendJoinLong(cfg, recorder=rec, persist_state=True, reset=reset)
    poll = int(cfg.schedule.poll_seconds)
    print(f"Engine started | broker={cfg.execution.broker} | data={cfg.data.provider} | "
          f"poll={poll}s | recording -> reports/{LIVE_DB} | Ctrl-C to stop")
    try:
        strat.reconcile_orders()   # adopt/confirm any orders left non-terminal by a prior run
    except Exception as exc:
        print(f"[engine] startup reconcile skipped: {exc}")

    ticks = 0
    fails = 0
    day_start_equity = None
    day_start_date = None
    try:
        while True:
            if market_is_open(cfg, strat.broker):
                # Trading path needs the account (daily-loss anchor + entries). Healthcheck it with
                # exponential backoff: if the broker is unreachable we idle and retry instead of crashing,
                # so a network blip doesn't take the loop down — the server-side bracket stop is the true
                # backstop while we're offline. The tick still counts so a bounded (max_ticks) run ends.
                try:
                    account = strat.broker.get_account()
                    if fails:
                        print(f"[engine] broker reachable again after {fails} failed check(s).")
                    fails = 0
                except Exception as exc:
                    fails += 1
                    backoff = min(300, poll * (2 ** min(fails, 6)))
                    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] broker unreachable "
                          f"({fails}) — {exc}; idling {backoff}s")
                    ticks += 1
                    if max_ticks is not None and ticks >= max_ticks:
                        break
                    time.sleep(backoff)
                    continue

                today = dt.date.today()
                if day_start_date != today:      # first tick of a new session -> anchor the daily-loss limit
                    day_start_equity = account.equity
                    day_start_date = today
                    print(f"[engine] day-start equity ${day_start_equity:,.0f} ({today})")
                ts = dt.datetime.now().strftime("%H:%M:%S")
                print(f"\n[{ts}] tick — reconcile, manage positions, then scan for entries")
                try:
                    strat.reconcile_orders()   # confirm open orders vs the broker before acting
                    strat.manage_positions()
                    strat.run_once(day_start_equity=day_start_equity)
                except Exception as exc:
                    print(f"  tick error: {exc}")
            else:
                print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] market closed — idle")
                # Metrics are only logged while trading (run_once), so keep the watchlist of
                # filtered companies reviewable off-hours by refreshing its snapshot into the
                # same live store (live.db) the dashboard reads.
                try:
                    strat.record_watchlist()
                except Exception as exc:
                    print(f"  watchlist refresh error: {exc}")

            # Per-stock charts are built on demand when a /stock page is opened (dashboard.chart_payload),
            # not here — so the trading loop stays cheap.
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            time.sleep(poll)
    except KeyboardInterrupt:
        print("\nEngine stopped.")
