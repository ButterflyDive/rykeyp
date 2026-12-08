# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""CLI entrypoint.

    python -m src.main screen                         # run ROCE + market-cap screen
    python -m src.main live-test --from 2024-07-01 --record   # code-live test over history
    python -m src.main once                           # one screen->signal->order pass
    python -m src.main run                            # autonomous market-hours loop (paper/cash)
    python -m src.main dashboard --serve              # live net-worth / orders / watchlist
"""

from __future__ import annotations

import argparse

from .config import alpaca_keys_present, load_config


def _add_config_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", default="config.yaml", help="path to config YAML")


def cmd_screen(args) -> None:
    from .screener.roce_screener import run_screen

    cfg = load_config(args.config)
    print(f"Screening universe (source={cfg.universe.source}) for "
          f"3-yr avg ROCE ≥ {cfg.roce.min:.0%} and market cap > ${cfg.screen.market_cap_min/1e9:.0f}B ...")
    run_screen(cfg)


def cmd_backfill(args) -> None:
    from .screener.backfill import run_backfill

    cfg = load_config(args.config)
    run_backfill(cfg, workers=args.workers)


def cmd_ingest(args) -> None:
    """Populate the shared read-only raw-history store (bars/fundamentals/volume/universe)."""
    from .screener.backfill import run_ingest

    cfg = load_config(args.config)
    run_ingest(cfg, universe=args.universe, fundamentals=args.fundamentals,
               screen=args.screen, bars=args.bars, do_all=args.all,
               start=getattr(args, "from"), end=args.to, workers=args.workers)


def cmd_live_test(args) -> None:
    """Code-live test: run the REAL live trading code over historical data (SimulatedServer +
    SimulatedBroker), point-in-time. Verify a strategy change here, then run it paper/cash with no
    code change — the machine never knows whether it's replaying history or trading real time."""
    cfg = load_config(args.config)
    if getattr(args, "legacy_data", False):
        # Experiment toggle: ignore the shared read-only store and use the local data/ cache with
        # write-back (the pre-store behavior). NOT frozen/reproducible — for comparison only.
        cfg.data["history_dir"] = None
        print("[live-test] --legacy-data: using the local data/ cache (write-back), NOT the shared "
              "read-only store. Results are not frozen and may change between runs.")
    start = getattr(args, "from")
    if getattr(args, "watch", False):
        _watch_live_test(cfg, args, start)
        return
    from .sim_common import print_run_report
    from .sim_runner import run_server_backtest

    print_run_report(run_server_backtest(cfg, start=start, end=args.to, record=args.record))
    if getattr(args, "serve", False):
        from .dashboard import serve_dashboard

        serve_dashboard(cfg, port=args.port, use_live=False)


def _watch_live_test(cfg, args, start) -> None:
    """Run the live-test (the live code over a simulated server/broker) in a background thread and serve
    the same dashboard the live bot uses, so the overview updates as days replay."""
    import threading

    from .backtest_control import BacktestControl
    from .dashboard import serve_dashboard
    from .sim_runner import run_server_backtest

    control = BacktestControl(delay=args.speed if args.speed is not None else 0.3)

    def _run() -> None:
        try:
            run_server_backtest(cfg, start=start, end=args.to, record=True, control=control)
        except Exception as exc:  # surface in the console; leave the dashboard up
            print(f"  live-test error: {type(exc).__name__}: {exc}")
        finally:
            control.done()

    threading.Thread(target=_run, daemon=True).start()
    print("Watching the live-test (live code, simulated server/broker) — controls on the page.")
    serve_dashboard(cfg, port=args.port, use_live=False, control=control)


def cmd_explain(args) -> None:
    """Explain why SYMBOL did/didn't trigger an entry on DATE (recomputed from cached bars)."""
    from .explain import explain_entry, format_explanation

    cfg = load_config(args.config)
    print(format_explanation(explain_entry(cfg, args.symbol, args.date)))


def cmd_once(args) -> None:
    from .strategy import TrendJoinLong

    cfg = load_config(args.config)
    _warn_if_simulated(cfg)
    strat = TrendJoinLong(cfg)
    print("Managing open positions ...")
    strat.manage_positions()
    print("Scanning for entries ...")
    actions = strat.run_once()
    if not actions:
        print("No actions this pass.")


def cmd_run(args) -> None:
    from .engine import run_engine

    cfg = load_config(args.config)
    _warn_if_simulated(cfg)
    run_engine(cfg, reset=getattr(args, "reset", False))


def cmd_account(args) -> None:
    """Read-only connectivity check — prints the broker account, places no orders."""
    from .broker import make_broker

    cfg = load_config(args.config)
    _warn_if_simulated(cfg)
    broker = make_broker(cfg)
    acct = broker.get_account()
    try:
        is_open = broker.is_market_open()
    except Exception:
        is_open = "unknown"

    print(f"\nBroker: {cfg.execution.broker}")
    print(f"  equity        : ${acct.equity:,.2f}")
    print(f"  cash          : ${acct.cash:,.2f}")
    print(f"  buying power  : ${acct.buying_power:,.2f}")
    print(f"  market open   : {is_open}")
    positions = broker.get_positions()
    print(f"  open positions: {len(positions)}")
    for p in positions:
        print(f"    {p.symbol:<6} {p.qty:>8} @ {p.avg_entry_price:.2f}")


def cmd_dashboard(args) -> None:
    """Net-worth / orders / positions / watchlist dashboard (local, auto-refreshing)."""
    from .dashboard import run_dashboard

    cfg = load_config(args.config)
    if getattr(args, "list_runs", False):
        _list_runs(cfg)
        return
    run_dashboard(cfg, serve=args.serve, demo=args.demo, port=args.port, live=args.live,
                  recorded=args.recorded, run_id=args.run)


def _list_runs(cfg) -> None:
    """Print all recorded runs (id, kind/algorithm, created, date range) for `dashboard --run <id>`."""
    from pathlib import Path

    from .recorder import DB_FILE
    from .store import Store

    s = Store(Path(cfg.reports.dir) / DB_FILE)
    runs = s.runs()
    if not runs:
        print("No recorded runs yet. Run a backtest with --record first.")
        return
    print(f"{'id':>4}  {'kind/algorithm':<18} {'created':<19} {'date range':<26} {'charts':>6}")
    for r in runs:
        rid = r.get("id")
        eq = s.equity(rid)
        rng = f"{eq[0]['ts']} -> {eq[-1]['ts']}" if eq else "(no equity)"
        ka = f"{r.get('kind')}/{r.get('algorithm') or '-'}"
        print(f"{rid:>4}  {ka[:18]:<18} {str(r.get('created_at'))[:19]:<19} {rng:<26} {len(s.charts(rid)):>6}")
    print("\nView one with:  .venv\\Scripts\\python -m src.main dashboard --serve --recorded --run <id>")


def cmd_promote(args) -> None:
    """Replace the live strategy with a verified one; archive the outgoing live under --name."""
    from .versioning import GitError, promote

    cfg = load_config(args.config)
    try:
        promote(cfg, name=args.name, from_ref=args.from_ref, notes=args.notes)
    except GitError as exc:
        raise SystemExit(f"promote failed: {exc}")


def cmd_rollback(args) -> None:
    """Point the live strategy back at a named archive (or any ref)."""
    from .versioning import GitError, rollback

    cfg = load_config(args.config)
    try:
        rollback(cfg, to=args.to)
    except GitError as exc:
        raise SystemExit(f"rollback failed: {exc}")


def cmd_strategy(args) -> None:
    """List strategy branches + archive tags, or create a new strategy branch."""
    from .versioning import GitError, list_versions, new_strategy

    try:
        if getattr(args, "new", None):
            new_strategy(args.new, base=args.base)
        else:
            list_versions()
    except GitError as exc:
        raise SystemExit(f"strategy failed: {exc}")


def _warn_if_simulated(cfg) -> None:
    if cfg.execution.broker == "alpaca" and not alpaca_keys_present(cfg):
        print("NOTE: broker=alpaca but no real keys found — running on the offline simulator.")
    elif cfg.execution.broker == "simulated":
        print("NOTE: using the offline simulator. Set execution.broker=alpaca (with keys) to paper-trade for real.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trend-join-long", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("screen", help="run the ROCE + market-cap screen")
    _add_config_arg(sp)
    sp.set_defaults(func=cmd_screen, _lock=True)

    lp = sub.add_parser("live-test",
                        help="code-live test: run the live trading code over history (SimulatedServer)")
    lp.add_argument("--from", dest="from", default=None, help="start date YYYY-MM-DD")
    lp.add_argument("--to", dest="to", default=None, help="end date YYYY-MM-DD (default today)")
    lp.add_argument("--record", action="store_true",
                    help="log equity/orders to reports/ for the dashboard")
    lp.add_argument("--legacy-data", dest="legacy_data", action="store_true",
                    help="ignore the shared read-only store; use the local data/ cache with write-back "
                         "(the pre-store behavior — for comparison only, not frozen/reproducible)")
    lp.add_argument("--watch", action="store_true",
                    help="watch the replay in the browser with Pause/Resume/speed controls")
    lp.add_argument("--serve", action="store_true",
                    help="open the dashboard on the recorded run after it finishes")
    lp.add_argument("--speed", type=float, default=None,
                    help="with --watch: seconds per simulated day (default 0.3; 0 = full speed)")
    lp.add_argument("--port", type=int, default=None, help="with --watch/--serve: dashboard port")
    _add_config_arg(lp)
    lp.set_defaults(func=cmd_live_test, _lock=True)

    op = sub.add_parser("once", help="one screen->signal->order evaluation pass")
    _add_config_arg(op)
    op.set_defaults(func=cmd_once, _lock=True)

    fp = sub.add_parser("backfill", help="fetch missing common-stock fundamentals (slow, resumable)")
    fp.add_argument("--workers", type=int, default=2,
                    help="concurrent fetches — keep low (default 2) to avoid Yahoo rate-limits")
    _add_config_arg(fp)
    fp.set_defaults(func=cmd_backfill, _lock=True)

    ip = sub.add_parser("ingest",
                        help="populate the shared read-only raw-history store (the sole writer)")
    ip.add_argument("--universe", action="store_true", help="refresh sp500/marketcap ticker lists")
    ip.add_argument("--fundamentals", action="store_true",
                    help="exhaustive missing-common-stock fundamentals sweep")
    ip.add_argument("--screen", action="store_true",
                    help="fundamentals + hourly volume for ROCE passers (+ writes the local pool)")
    ip.add_argument("--bars", action="store_true", help="intraday 5-min pickles for the qualified pool")
    ip.add_argument("--all", action="store_true", help="universe + fundamentals + screen + bars")
    ip.add_argument("--from", dest="from", default=None, help="bars window start YYYY-MM-DD")
    ip.add_argument("--to", dest="to", default=None, help="bars window end YYYY-MM-DD (default today)")
    ip.add_argument("--workers", type=int, default=2, help="concurrent fundamentals fetches (default 2)")
    _add_config_arg(ip)
    ip.set_defaults(func=cmd_ingest, _lock=True)

    xp = sub.add_parser("explain", help="why a symbol did/didn't trigger an entry on a date")
    xp.add_argument("symbol", help="ticker, e.g. NVDA")
    xp.add_argument("date", help="date YYYY-MM-DD")
    _add_config_arg(xp)
    xp.set_defaults(func=cmd_explain)

    rp = sub.add_parser("run", help="autonomous market-hours loop")
    rp.add_argument("--reset", action="store_true",
                    help="start a fresh paper record (reports/live.db); default resumes the existing one")
    _add_config_arg(rp)
    rp.set_defaults(func=cmd_run, _lock=True)

    ap = sub.add_parser("account", help="show broker account — read-only connectivity check")
    _add_config_arg(ap)
    ap.set_defaults(func=cmd_account)

    dp = sub.add_parser("dashboard", help="net-worth / orders / watchlist dashboard")
    dp.add_argument("--serve", action="store_true", help="serve an auto-refreshing localhost page")
    dp.add_argument("--demo", action="store_true", help="seed synthetic data first (no deps/network)")
    dp.add_argument("--live", action="store_true",
                    help="with --serve: refresh price/VWAP/volume live (needs data deps + feed)")
    dp.add_argument("--recorded", action="store_true",
                    help="show the recorded run (e.g. a backtest) instead of the live broker account")
    dp.add_argument("--port", type=int, default=None, help="port for --serve (default from config)")
    dp.add_argument("--run", type=int, default=None,
                    help="which recorded run id to show (default: latest); see --list-runs")
    dp.add_argument("--list-runs", dest="list_runs", action="store_true",
                    help="print all recorded runs (id, kind, date range) and exit")
    _add_config_arg(dp)
    dp.set_defaults(func=cmd_dashboard)

    pp = sub.add_parser("promote",
                        help="deploy a verified strategy to live; archive the old live under a name")
    pp.add_argument("--name", required=True,
                    help="name to archive the CURRENT live strategy under (recover it later by this name)")
    pp.add_argument("--from", dest="from_ref", default=None,
                    help="commit/branch to make live (default: current HEAD — the verified strategy)")
    pp.add_argument("--notes", default=None, help="why this promotion (recorded in the archive tag + log)")
    _add_config_arg(pp)
    pp.set_defaults(func=cmd_promote)

    rb = sub.add_parser("rollback", help="point live back at a named archive (or any ref)")
    rb.add_argument("--to", required=True, help="archive name (or ref) to restore as live")
    _add_config_arg(rb)
    rb.set_defaults(func=cmd_rollback)

    stp = sub.add_parser("strategy", help="list strategy branches + archives, or create a new one")
    stp.add_argument("--list", action="store_true", help="list strategy branches + archive tags (default)")
    stp.add_argument("--new", default=None, metavar="NAME", help="create a new strategy/<NAME> branch")
    stp.add_argument("--base", default="main", help="base branch for --new (default: main)")
    stp.set_defaults(func=cmd_strategy)

    return parser


def _force_utf8() -> None:
    """Make CLI output UTF-8 so Unicode (≥, →, …) never crashes on a cp1252 stdout
    (Windows console, or output redirected to a file)."""
    import sys

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def main(argv=None) -> None:
    _force_utf8()
    args = build_parser().parse_args(argv)
    if getattr(args, "_lock", False):
        # Cache-writing commands run one at a time (they share qualified_universe.json / the caches).
        from .config import load_config
        from .session_lock import SessionLockTimeout, cache_session_lock
        try:
            with cache_session_lock(load_config(getattr(args, "config", "config.yaml"))):
                args.func(args)
        except SessionLockTimeout as exc:
            raise SystemExit(f"[lock] {exc}")
    else:
        args.func(args)


if __name__ == "__main__":
    main()
