"""Local dashboard — net worth, buy/sell orders, open positions, and a watchlist
of the parameters the user tracks (ROCE, trading volume, current price, VWAP).

`build_html(cfg)` renders a self-contained page (data embedded as JSON, the net-worth
chart via Chart.js from a CDN). `serve_dashboard` runs a stdlib http.server that
regenerates the page on every request and the page auto-refreshes — so it updates live
while the bot runs. Tables are sortable (click a column header). A stock's candlestick
chart (price + buy/sell markers + VWAP) is *not* shown inline — clicking a stock name in
a table opens a dedicated `/stock` page in a new browser tab. `seed_demo` writes synthetic
rows so the UI is viewable with zero deps.
"""

from __future__ import annotations

import json
import random
import threading
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .recorder import DB_FILE, LIVE_DB
from .store import Store


def _live_snapshot(cfg) -> dict | None:
    """Best-effort live broker account; None if the broker can't be reached."""
    try:
        from .broker import make_broker

        b = make_broker(cfg)
        acct = b.get_account()
        return {
            "source": cfg.execution.broker,
            "equity": acct.equity,
            "cash": acct.cash,
            "buying_power": acct.buying_power,
            "positions": [
                {
                    "symbol": p.symbol, "qty": p.qty, "avg_entry": p.avg_entry_price,
                    "current_price": p.current_price, "market_value": p.market_value,
                    "unrealized_pnl": (p.current_price - p.avg_entry_price) * p.qty
                    if p.current_price else 0.0,
                }
                for p in b.get_positions()
            ],
        }
    except Exception:
        return None


def _roce_key(m):
    try:
        return float(m.get("roce"))
    except (TypeError, ValueError):
        return -1.0


def _positions_by_symbol(pj):
    """``{symbol: (market_value, avg_entry)}`` from an equity row's ``positions_json``."""
    if not pj:
        return {}
    try:
        d = json.loads(pj)
    except Exception:
        return {}
    out = {}
    for p in (d.get("positions") or []):
        try:
            out[p.get("symbol")] = (float(p.get("market_value") or 0), p.get("avg_entry"))
        except (TypeError, ValueError):
            pass
    return out


def _contributors(equity: list[dict], orders: list[dict], store, rid) -> dict:
    """The main driver of each **>=10%** net-worth move, computed server-side so the payload stays small.

    Returns ``{ts: {symbol, amount, pct}}``. Positions are fetched **only** for the (few) timestamps
    involved in a big move — not every row — so this stays cheap on the polled `/data` path. For a move:
    a still-held name contributes its market-value change; a name sold that day contributes its realized
    P&L; the largest-magnitude one wins."""
    by_ts = {}
    for e in equity:                       # de-dupe to one row per ts (live code snapshots twice/tick)
        by_ts[e["ts"]] = e
    rows = [by_ts[k] for k in sorted(by_ts)]

    big = []                               # (prev_row, cur_row) pairs with a >=10% move
    prev = None
    for e in rows:
        peq = (prev or {}).get("equity")
        if prev and peq and abs(e.get("equity") - peq) / peq >= 0.10:
            big.append((prev, e))
        prev = e
    if not big:
        return {}

    need = {r["ts"] for pair in big for r in pair}
    pos_json = store.positions_at(rid, sorted(need))
    sells_by_ts: dict[str, list] = {}
    for o in orders:
        if o.get("side") == "sell" and o.get("status") in ("filled", "closed") and o.get("price") is not None:
            sells_by_ts.setdefault(str(o.get("ts")), []).append(o)

    out: dict = {}
    for prev, e in big:
        prevp = _positions_by_symbol(pos_json.get(prev["ts"]))
        curp = _positions_by_symbol(pos_json.get(e["ts"]))
        contrib = {}
        for sym, (mv, _ae) in curp.items():           # still held: price move
            if sym in prevp:
                contrib[sym] = contrib.get(sym, 0) + (mv - prevp[sym][0])
        for o in sells_by_ts.get(str(e["ts"]), []):    # sold today: realized P&L
            ae = prevp.get(o["symbol"], (0, None))[1]
            if ae is not None:
                try:
                    contrib[o["symbol"]] = contrib.get(o["symbol"], 0) + \
                        float(o["qty"]) * (float(o["price"]) - float(ae))
                except (TypeError, ValueError):
                    pass
        if contrib:
            sym = max(contrib, key=lambda k: abs(contrib[k]))
            out[e["ts"]] = {"symbol": sym, "amount": round(contrib[sym], 2),
                            "pct": round((e["equity"] - prev["equity"]) / prev["equity"], 4)}
    return out


def _runs_list(store: Store) -> list[dict]:
    """Compact run list for the dashboard's run-picker dropdown (one query, newest first)."""
    out = []
    for r in store.runs():
        rid = r.get("id")
        label = f"#{rid} · {r.get('kind') or ''}/{r.get('algorithm') or '-'} · {str(r.get('created_at'))[:16]}"
        out.append({"id": rid, "label": label})
    return out


def _load(cfg, use_live: bool = True, run_id=None, db_file: str = DB_FILE) -> dict:
    store = Store(Path(cfg.reports.dir) / db_file)
    rid = run_id if run_id is not None else store.latest_run_id()

    # Watchlist: prefer the recorded snapshot, else the latest metric per symbol.
    snapshot = store.watchlist(rid)
    if isinstance(snapshot, dict) and snapshot.get("rows"):
        watch_rows, watch_updated = snapshot["rows"], snapshot.get("updated")
    else:
        latest: dict[str, dict] = {}
        for m in store.metrics(rid):
            latest[m["symbol"]] = m
        watch_rows = sorted(latest.values(), key=_roce_key, reverse=True)
        watch_updated = None

    equity = store.equity(rid)             # lean rows (no positions_json) — keeps /data small + fast
    orders = store.orders(rid)
    # The net-worth "main contributor" for big (>=10%) moves is computed server-side, fetching positions
    # only for those few timestamps (not every row).
    contributors = _contributors(equity, orders, store, rid)

    return {
        "equity": equity,
        "orders": list(reversed(orders)),
        "contributors": contributors,
        "watch": watch_rows,
        "watch_updated": watch_updated,
        "positions_snapshot": store.latest_positions(rid),
        "baseline": store.baseline(rid),
        "live": _live_snapshot(cfg) if use_live else None,
        "generated": datetime.now().isoformat(timespec="seconds"),
        "broker": cfg.execution.broker,
        "run_id": rid,
        "runs": _runs_list(store),
    }


def _payload(cfg, use_live: bool = True, control=None, run_id=None, db_file: str = DB_FILE) -> dict:
    """The JSON the page renders from — served whole at first paint and polled via /data."""
    data = _load(cfg, use_live=use_live, run_id=run_id, db_file=db_file)
    if control is not None:
        data["replay"] = control.snapshot()
    return data


# ----- manual sell (the "Sell" button on the live dashboard) ---------------
_SELL_LOCK = threading.Lock()   # the dashboard serves requests on threads; serialize account mutations


def _sell_position(cfg, symbol: str, db_file: str = LIVE_DB, run_id=None) -> dict:
    """Liquidate a whole position on the live/paper account and record it, exactly like a strategy exit.

    Closes the position at the broker (recovering its cash), logs a ``closed`` sell order to ``db_file``
    (so it shows as a sell marker + closes a round-trip), and refreshes the equity snapshot so net worth /
    cash update. Returns ``{"ok": bool, ...}``. Serialized by ``_SELL_LOCK`` so a double-click can't
    double-sell. This mirrors ``manage_positions``'s exit path (strategy.py) but is driven from the UI."""
    from .broker import make_broker
    from .recorder import Recorder

    symbol = (symbol or "").upper()
    if not symbol:
        return {"ok": False, "error": "no symbol"}
    with _SELL_LOCK:
        try:
            broker = make_broker(cfg)
            pos = broker.get_position(symbol)
            if pos is None or not pos.qty:
                return {"ok": False, "error": f"no open position in {symbol}"}
            qty = pos.qty
            price = float(pos.current_price or pos.avg_entry_price or 0.0)
            res = broker.close_position(symbol, ref_price=price)
            if res is None:
                return {"ok": False, "error": f"broker refused to close {symbol}"}
            rec = Recorder(cfg, db_file=db_file)
            rec.store.run_id = run_id if run_id is not None else rec.store.latest_run_id()
            rec.log_order(symbol, "sell", qty, price, "closed", reason="manual sell")
            rec.snapshot_equity(broker.get_account(), broker.get_positions())
            return {"ok": True, "symbol": symbol, "qty": qty, "price": price,
                    "status": getattr(res, "status", "")}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ----- per-stock chart helpers (the /stock page + /chart endpoint) --------
def _store(cfg, db_file: str = DB_FILE) -> Store:
    return Store(Path(cfg.reports.dir) / db_file)


def _run_id(store: Store, run):
    """Resolve a run selector: None/""/"latest" -> latest run id, else int(run)."""
    if run in (None, "", "latest"):
        return store.latest_run_id()
    try:
        return int(run)
    except (TypeError, ValueError):
        return store.latest_run_id()


def chart_payload(cfg, run, symbol, db_file: str = DB_FILE) -> dict:
    """One stock's chart (bars/overlays/markers + per-session entry & exit context) — by run + symbol.
    Powers /chart + /stock.

    Charts are built **on demand**: a recorded run's charts are pre-built at end-of-run (and any missing
    one, e.g. during a `--watch`, is built here and cached); a live/paper run has none stored, so the
    chart is built fresh on each request from the live provider (real-time). Returns ``{}`` for an unknown
    symbol / empty run."""
    s = _store(cfg, db_file)
    rid = _run_id(s, run)
    if rid is None:
        return {}
    live = (db_file == LIVE_DB)
    payload = None if live else s.chart(rid, symbol)   # live: always rebuild for fresh bars
    if not payload:
        payload = _build_chart_on_demand(cfg, s, rid, symbol, live)
    return payload or {}


def _build_chart_on_demand(cfg, store: Store, rid, symbol: str, live: bool) -> dict | None:
    """Build one symbol's chart now (candles + VWAP + order markers). A recorded run rebuilds from the
    **local intraday cache** via a read-only ``SimulatedServer`` over the run's window and caches the result
    to the store; a live run uses the live provider over a recent window and is not cached (real-time)."""
    from .chart_recorder import build_chart

    eq = store.equity(rid)
    if not eq:
        return None
    if live:
        # Build over the WHOLE paper-live run — its first recorded timestamp (when paper-live started) to
        # the current ET session — the same full-window approach the live-test uses, so every trade's
        # session is charted and its buy/sell marker shows (not just the last few days). Markers come from
        # this run's live.db orders; the candlestick bars come from the live provider (Alpaca serves the
        # full range; yfinance only ~60 days of 5-min bars, so older candles/markers can't be drawn).
        from .data import make_provider

        start = datetime.fromisoformat(str(eq[0]["ts"])[:10]).date()
        try:
            from zoneinfo import ZoneInfo

            end = datetime.now(ZoneInfo(cfg.schedule.timezone)).date()
        except Exception:
            end = datetime.now().date()
        provider = make_provider(cfg)
    else:
        start = datetime.fromisoformat(str(eq[0]["ts"])[:10]).date()
        end = datetime.fromisoformat(str(eq[-1]["ts"])[:10]).date()
        from .data.sim_server import SimulatedServer
        provider = SimulatedServer(cfg, start, end, read_only=True)
        provider.set_clock(end)
    try:
        payload = build_chart(cfg, store, rid, symbol, provider, start, end)
    except Exception:
        return None
    if payload and not live:
        store.run_id = rid                                              # write to THIS run, not a fresh one
        store.write_chart(symbol, payload, ts=payload.get("updated"))   # cache recorded charts
    return payload


def _bar_date(epoch) -> str:
    """ISO date of a chart bar time — matches the frontend's `dateKey()` (UTC date of the bar)."""
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).date().isoformat()


def _truncate_chart(payload: dict, cutoff_date) -> dict:
    """Hide everything after ``cutoff_date`` so a watched replay reveals candles in time sequence.

    Keeps bars/markers/overlay points whose bar date is ``<= cutoff_date`` and sessions whose date
    key is ``<= cutoff_date``. Returns ``payload`` unchanged when there's no cutoff."""
    if not cutoff_date or not payload:
        return payload
    cut = str(cutoff_date)
    payload["bars"] = [b for b in payload.get("bars", []) if _bar_date(b["time"]) <= cut]
    payload["markers"] = [m for m in payload.get("markers", []) if _bar_date(m["time"]) <= cut]
    payload["overlays"] = {
        name: [p for p in pts if _bar_date(p["time"]) <= cut]
        for name, pts in (payload.get("overlays") or {}).items()
    }
    payload["sessions"] = {d: v for d, v in (payload.get("sessions") or {}).items() if d <= cut}
    return payload


def build_html(cfg, use_live: bool = True, control=None, run_id=None, db_file: str = DB_FILE) -> str:
    payload = json.dumps(_payload(cfg, use_live=use_live, control=control, run_id=run_id, db_file=db_file),
                         default=str)
    # A watched replay polls fast (smooth animation); a live account at the configured cadence; a
    # *recorded* run is static, so poll rarely (just enough to pick up a run switch).
    if control is not None:
        refresh = 2
    elif use_live:
        refresh = int(cfg.reports.refresh_seconds)
    else:
        refresh = 30
    return (
        _TEMPLATE
        .replace("__REFRESH__", str(refresh))
        .replace("__CONTROLS__", _CONTROLS_HTML if control is not None else "")
        .replace("__DATA__", payload)
    )


def write_html(cfg, open_browser: bool = True, use_live: bool = True, run_id=None,
               db_file: str = DB_FILE) -> Path:
    out = Path(cfg.reports.dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "dashboard.html"
    path.write_text(build_html(cfg, use_live=use_live, run_id=run_id, db_file=db_file), encoding="utf-8")
    print(f"Wrote {path}")
    if open_browser:
        try:
            webbrowser.open(path.as_uri())
        except Exception:
            pass
    return path


def _monitor_loop(cfg, stop, db_file: str = LIVE_DB, run_id=None) -> None:
    """Refresh the watchlist snapshot on an interval so the dashboard shows live
    price/VWAP/volume. Needs a data provider + deps; warns once if unavailable.

    Writes into the SAME store/run the dashboard reads (``db_file``, the displayed run),
    so the snapshot actually reaches the panel — a plain ``Recorder(cfg)`` would write to
    ``trader.db`` on a stray run and the watchlist would stay empty."""
    from .recorder import Recorder
    from .strategy import TrendJoinLong

    interval = max(int(cfg.reports.refresh_seconds), 15)  # respect broker rate limits
    rec = Recorder(cfg, db_file=db_file)
    strat = None
    warned = False
    while not stop.is_set():
        try:
            # Attach the snapshot to the run the dashboard is showing; skip until it exists so
            # we never spawn a stray run in the live store ahead of the engine.
            rid = run_id if run_id is not None else rec.store.latest_run_id()
            if rid is None:
                if not warned:
                    print("[monitor] no recorded run yet — start the engine (`run`) first.")
                    warned = True
            else:
                rec.store.run_id = rid
                if strat is None:
                    strat = TrendJoinLong(cfg, recorder=rec)
                if len(strat.record_watchlist()) == 0 and not warned:
                    print("[monitor] no qualified names cached yet — run `screen` first.")
                    warned = True
        except Exception as exc:
            if not warned:
                print(f"[monitor] watchlist refresh unavailable ({type(exc).__name__}: {exc}). "
                      "Live data needs deps installed + data.provider: alpaca.")
                warned = True
        stop.wait(interval)


def serve_dashboard(cfg, port: int | None = None, use_live: bool = True,
                    live_monitor: bool = False, control=None, run_id=None,
                    db_file: str = DB_FILE) -> None:
    port = int(port or cfg.reports.dashboard_port)

    def _eff_run(query):
        """Which run to show: the ``?run=`` override if given, else the served default (run_id)."""
        r = (parse_qs(query).get("run") or [None])[0]
        if r in (None, "", "latest"):
            return run_id
        try:
            return int(r)
        except (TypeError, ValueError):
            return run_id

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            if control is not None and parsed.path == "/control":
                self._control(parse_qs(parsed.query))
                return
            if parsed.path == "/data":  # the page polls this for in-place updates (no reload)
                self._json(_payload(cfg, use_live=use_live, control=control,
                                    run_id=_eff_run(parsed.query), db_file=db_file)); return
            if parsed.path == "/chart":  # one stock's payload — used by the /stock page
                q = parse_qs(parsed.query)
                payload = chart_payload(cfg, (q.get("run") or [None])[0],
                                        (q.get("symbol") or [""])[0], db_file=db_file)
                if control is not None:  # reveal candles only up to the replay's current day
                    snap = control.snapshot()
                    _truncate_chart(payload, snap.get("cur_date"))
                    payload["replay"] = snap
                self._json(payload); return
            if parsed.path == "/stock":  # the dedicated single-stock chart page (opened in a new tab)
                controls = _CONTROLS_HTML if control is not None else ""
                self._html(_STOCK_TEMPLATE.replace("__CONTROLS__", controls)); return
            self._page(_eff_run(parsed.query))   # "/" and "/grid" both serve the dashboard grid

        def do_POST(self):  # noqa: N802
            if urlparse(self.path).path == "/sell":
                self._sell(); return
            self.send_response(404); self.end_headers()

        def _sell(self):
            # Manual liquidation — only on the live/paper account view (never a recorded/demo run).
            if not use_live:
                self.send_response(403); self.end_headers(); return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            except Exception:
                body = {}
            self._json(_sell_position(cfg, str(body.get("symbol") or ""),
                                      db_file=db_file, run_id=run_id))

        def _page(self, eff_run=None):
            self._html(build_html(cfg, use_live=use_live, control=control, run_id=eff_run, db_file=db_file))

        def _html(self, html: str):
            body = html.encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, BrokenPipeError):
                pass  # browser closed/reloaded mid-response (page nav, run switch) — harmless

        def _json(self, obj):
            body = json.dumps(obj, default=str).encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, BrokenPipeError):
                pass  # browser closed/reloaded mid-response (polling abort) — harmless

        def _control(self, q):
            action = (q.get("action") or [""])[0]
            if action == "pause":
                control.pause()
            elif action == "resume":
                control.resume()
            elif action == "stop":
                control.stop()
            elif action == "speed":
                control.set_speed((q.get("value") or ["0.3"])[0])
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):  # silence per-request logging
            pass

    stop = None
    if live_monitor:
        import threading
        stop = threading.Event()
        threading.Thread(target=_monitor_loop, args=(cfg, stop, db_file, run_id),
                         daemon=True).start()
        print(f"[monitor] live watchlist refresh enabled (every {max(int(cfg.reports.refresh_seconds), 15)}s)")

    # ThreadingHTTPServer: the stdlib single-threaded HTTPServer wedges when a browser holds a
    # keep-alive connection or polls /data while loading /chart — new connections get refused. Threading
    # serves concurrent requests; the Store opens a fresh SQLite connection per call (WAL) so it's safe.
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://localhost:{port}"
    refresh = 2 if control is not None else int(cfg.reports.refresh_seconds)
    print(f"Dashboard live at {url}  (live-updates every {refresh}s, no reload — Ctrl-C to stop)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        if stop is not None:
            stop.set()
        httpd.server_close()


def run_dashboard(cfg, serve: bool = False, demo: bool = False, port: int | None = None,
                  live: bool = False, recorded: bool = False, run_id=None) -> None:
    if demo:
        seed_demo(cfg)
    # `recorded` forces the recorded backtest run (not the live broker account) into the cards.
    use_live = not demo and not recorded
    # The live account view reads the separate persistent paper store; recorded/demo keep trader.db.
    db_file = LIVE_DB if use_live else DB_FILE
    if serve:
        serve_dashboard(cfg, port=port, use_live=use_live, live_monitor=live and not demo,
                        run_id=run_id, db_file=db_file)
    else:
        write_html(cfg, use_live=use_live, run_id=run_id, db_file=db_file)


def _demo_epoch(day: datetime) -> int:
    """Midnight-UTC epoch seconds for a demo day — the daily candle slot Lightweight
    Charts renders (stdlib only, so the demo keeps its zero-deps promise)."""
    return int(day.replace(hour=0, minute=0, second=0, microsecond=0,
                           tzinfo=timezone.utc).timestamp())


def seed_demo(cfg) -> None:
    """Write a believable synthetic run (no network/deps) so the UI is viewable."""
    from .broker.base import Account, Position

    from .recorder import Recorder

    d = Path(cfg.reports.dir)
    d.mkdir(parents=True, exist_ok=True)

    rec = Recorder(cfg)
    rec.reset(kind="demo", algorithm="demo")  # a fresh run so the demo doesn't mix with prior data
    random.seed(7)
    syms = ["NVDA", "AAPL", "MSFT", "COST", "V", "UNH"]
    roce = {"NVDA": 0.42, "AAPL": 0.55, "MSFT": 0.31, "COST": 0.25, "V": 0.28, "UNH": 0.21}
    price = {s: random.uniform(120, 500) for s in syms}
    base = datetime.now() - timedelta(days=29)
    cash = 100_000.0
    holding: dict[str, tuple[int, float]] = {}
    bars: dict[str, list[dict]] = {s: [] for s in syms}    # per-symbol OHLC candles
    marks: dict[str, list[dict]] = {s: [] for s in syms}   # per-symbol buy/sell markers

    for i in range(30):
        ts = (base + timedelta(days=i)).isoformat(timespec="seconds")
        tepoch = _demo_epoch(base + timedelta(days=i))
        for s in syms:
            o = price[s]
            price[s] *= 1 + random.uniform(-0.02, 0.025)
            c = price[s]
            hi = max(o, c) * (1 + random.uniform(0.0, 0.012))
            lo = min(o, c) * (1 - random.uniform(0.0, 0.012))
            bars[s].append({"time": tepoch, "open": o, "high": hi, "low": lo, "close": c})
        if i in (2, 9, 17):  # buys
            s = syms[i % len(syms)]
            if s not in holding:
                qty = max(1, int((cash * 0.15) / price[s]))
                holding[s] = (qty, price[s])
                cash -= qty * price[s]
                rec.log_order(s, "buy", qty, price[s], "filled", reason="entry",
                              stop=price[s] * 0.94, ts=ts)
                marks[s].append({"time": tepoch, "side": "buy", "price": price[s], "qty": qty})
        if i in (12, 22) and holding:  # sells
            s = next(iter(holding))
            qty, _ = holding.pop(s)
            cash += qty * price[s]
            rec.log_order(s, "sell", qty, price[s], "closed", reason="near VWAP", ts=ts)
            marks[s].append({"time": tepoch, "side": "sell", "price": price[s], "qty": qty})
        positions = [Position(s, q, e, price[s]) for s, (q, e) in holding.items()]
        equity = cash + sum(p.market_value for p in positions)
        rec.snapshot_equity(Account(equity, cash, cash), positions, ts=ts)

    latest: dict[str, dict] = {}  # per-symbol latest metric values, reused for the latest chart session
    for s in syms:  # latest watchlist metrics
        triggered = s == "NVDA"
        # keep the demo coherent with the entry gates: the triggered name has an above-threshold gap;
        # others span the threshold so both not-taken reasons (gap fail / VWAP-cross fail) are shown.
        latest[s] = {"gap": random.uniform(0.035, 0.06) if triggered else random.uniform(0.0, 0.06),
                     "premarket_volume": random.randint(15_000, 90_000),
                     "firsthour_volume": random.randint(400_000, 2_500_000), "triggered": triggered}
        rec.log_metric(
            s, roce=roce[s], current_price=price[s], vwap=price[s] * random.uniform(0.97, 1.01),
            premarket_volume=latest[s]["premarket_volume"],
            firsthour_volume=latest[s]["firsthour_volume"],
            gap=latest[s]["gap"], uptrend=True, eligible=True, triggered=triggered,
        )

    def _bar_date(epoch) -> str:  # match the chart tooltip's dateKey() (UTC date of the bar)
        return datetime.fromtimestamp(epoch, tz=timezone.utc).date().isoformat()

    for s in syms:  # per-stock candlestick charts: OHLC + a VWAP-style overlay + buy/sell markers
        win, vwap = 10, []
        for j in range(win - 1, len(bars[s])):
            avg = sum(b["close"] for b in bars[s][j - win + 1:j + 1]) / win
            vwap.append({"time": bars[s][j]["time"], "value": avg})
        # per-day entry context so hovering a candle shows that session's gap / volume / triggered
        buy_days = {_bar_date(m["time"]) for m in marks[s] if m["side"] == "buy"}
        sessions = {_bar_date(b["time"]): {
            "gap": random.uniform(0.0, 0.06),
            "premarket_volume": random.randint(15_000, 90_000),
            "firsthour_volume": random.randint(400_000, 2_500_000),
            "triggered": _bar_date(b["time"]) in buy_days,
        } for b in bars[s]}
        sessions[_bar_date(bars[s][-1]["time"])] = latest[s]  # latest day matches the watchlist row
        rec.snapshot_chart(s, bars[s], marks[s], overlays={"VWAP": vwap}, sessions=sessions)

    print(f"Seeded demo data in {d}/")


# Replay control bar — injected into the page only when a backtest is being watched.
_CONTROLS_HTML = """
  <div class="panel controls">
    <button onclick="ctl('pause')">&#10073;&#10073; Pause</button>
    <button onclick="ctl('resume')">&#9654; Resume</button>
    <button onclick="ctl('stop')">&#9632; Stop</button>
    <label>Step delay
      <input id="speed" type="range" min="0" max="1.5" step="0.05" oninput="speed(this.value)">
      <span id="speedVal" class="mono"></span>
    </label>
    <span id="replayState" class="tag"></span>
  </div>"""


# Dedicated single-stock page — opened in a new tab from a stock-name link in any table.
# Reads ?symbol=&run= from the URL, fetches /chart, and draws candles + buy/sell + overlays (VWAP).
_STOCK_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Stock chart</title>
<script src="https://unpkg.com/lightweight-charts@4.2.3/dist/lightweight-charts.standalone.production.js"></script>
<style>
  body { font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; margin: 0;
         background: #0f1115; color: #e7e9ee; }
  .wrap { max-width: 1100px; margin: 0 auto; padding: 20px; }
  a.back { color: #6ea8fe; text-decoration: none; font-size: 13px; }
  h1 { font-size: 22px; font-weight: 600; margin: 8px 0 4px; }
  .meta { color: #98a2b3; font-size: 13px; margin-bottom: 14px; display: flex; flex-wrap: wrap; gap: 18px; }
  .meta b { color: #e7e9ee; font-variant-numeric: tabular-nums; }
  .panel { background: #181b22; border: 1px solid #262a33; border-radius: 12px; padding: 12px; }
  .panel h3 { font-size: 13px; font-weight: 600; margin: 2px 4px 12px; color: #c7ccd6; }
  .ctx { margin-bottom: 16px; }
  .ctx .summary { font-size: 13px; color: #c7ccd6; margin: 0 4px 12px; }
  .ctx .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
  .ctx .cell { background: #14171d; border: 1px solid #23262e; border-radius: 8px; padding: 9px 11px; }
  .ctx .cell .lbl { color: #98a2b3; font-size: 11px; text-transform: uppercase; letter-spacing: .03em; }
  .ctx .cell .val { font-size: 16px; font-weight: 600; margin-top: 3px; font-variant-numeric: tabular-nums; }
  .tag { font-size: 11px; padding: 1px 7px; border-radius: 999px; border: 1px solid #2c3441; color: #9aa4b2; white-space: nowrap; }
  .tag.on { color: #3ecf8e; border-color: #1f5e44; }
  .tag.off { color: #f0616d; border-color: #5e1f2a; }
  #chart { width: 100%; height: 520px; position: relative; }
  .tip { position: absolute; display: none; pointer-events: none; z-index: 5; min-width: 150px;
         background: #0b0d11; border: 1px solid #2c3441; border-radius: 8px; padding: 8px 10px;
         font-size: 12px; line-height: 1.5; color: #c7ccd6; box-shadow: 0 4px 16px rgba(0,0,0,.45); }
  .tip .t { color: #98a2b3; margin-bottom: 4px; font-variant-numeric: tabular-nums; }
  .tip .row { display: flex; justify-content: space-between; gap: 16px; font-variant-numeric: tabular-nums; }
  .tip .row span:first-child { color: #98a2b3; }
  .tip b { color: #e7e9ee; font-weight: 600; }
  .tip .up { color: #3ecf8e; } .tip .down { color: #f0616d; }
  .tip hr { border: none; border-top: 1px solid #23262e; margin: 5px 0; }
  .legend { display: flex; gap: 16px; margin: 10px 2px 0; color: #98a2b3; font-size: 12px; flex-wrap: wrap; }
  .legend span { display: flex; align-items: center; gap: 6px; }
  .sw { width: 11px; height: 11px; border-radius: 3px; display: inline-block; }
  .empty { color: #6b7280; padding: 48px; text-align: center; }
  .controls { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; margin-bottom: 16px; }
  .controls button { background: #222732; color: #e7e9ee; border: 1px solid #2c3441;
    border-radius: 8px; padding: 6px 13px; font-size: 13px; cursor: pointer; }
  .controls button:hover { background: #2a3140; }
  .controls label { color: #98a2b3; font-size: 13px; display: flex; align-items: center; gap: 7px; }
  .mono { font-variant-numeric: tabular-nums; color: #c7ccd6; min-width: 38px; }
</style>
</head>
<body>
<div class="wrap">
  <a class="back" href="/grid">&larr; dashboard</a>
  <h1 id="title">&mdash;</h1>
  <div class="meta" id="meta"></div>
__CONTROLS__
  <div class="panel"><div id="chart"></div><div class="legend" id="legend"></div></div>
</div>
<script>
const P = new URLSearchParams(location.search);
const SYM = (P.get("symbol") || "").toUpperCase();
const RUN = P.get("run") || "latest";
const num = (v) => (v === null || v === undefined || v === "" || v === "None") ? null : Number(v);
const px = (v) => v === null ? "—" : Number(v).toFixed(2);
const pct = (v) => v === null ? "—" : (Number(v) * 100).toFixed(2) + "%";
const vol = (v) => v === null ? "—" : Number(v).toLocaleString();
const truthy = (v) => v === true || String(v) === "True";
const PAL = ["#e0a13c", "#6ea8fe", "#b48ef0", "#46c1c1"];
document.getElementById("title").textContent = SYM || "(no symbol)";
document.title = SYM ? (SYM + " — chart") : "Stock chart";

let chart = null, candles = null, overlays = {}, sig = null, inited = false;
let lastCd = null, tip = null, chartEl = null;
// UTC date of a bar time — matches the ET-shifted convention the backend keys `sessions` by.
const dateKey = (t) => new Date(t * 1000).toISOString().slice(0, 10);

function ensureChart() {
  if (chart) return;
  const el = document.getElementById("chart"); el.innerHTML = "";
  chartEl = el;
  chart = LightweightCharts.createChart(el, {
    width: el.clientWidth || 900, height: 520,
    layout: { background: { color: "transparent" }, textColor: "#98a2b3" },
    grid: { vertLines: { color: "#20242c" }, horzLines: { color: "#20242c" } },
    timeScale: { timeVisible: true, secondsVisible: false, borderColor: "#2c3441" },
    rightPriceScale: { borderColor: "#2c3441" },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
  });
  candles = chart.addCandlestickSeries({
    upColor: "#3ecf8e", downColor: "#f0616d", borderUpColor: "#3ecf8e",
    borderDownColor: "#f0616d", wickUpColor: "#3ecf8e", wickDownColor: "#f0616d",
  });
  tip = document.createElement("div"); tip.className = "tip"; el.appendChild(tip);
  chart.subscribeCrosshairMove(onCrosshair);
  window.addEventListener("resize", () => { try { chart.applyOptions({ width: el.clientWidth }); } catch (_) {} });
}

// Floating tooltip: the hovered bar's OHLC + VWAP (read live from the series) plus that session's
// recorded entry context (overnight gap, volumes, triggered) looked up by the bar's date.
function onCrosshair(param) {
  if (!tip) return;
  if (!param.point || param.time === undefined || param.point.x < 0 || param.point.y < 0) {
    tip.style.display = "none"; return;
  }
  const c = param.seriesData.get(candles);
  if (!c) { tip.style.display = "none"; return; }
  const o = num(c.open), h = num(c.high), l = num(c.low), cl = num(c.close);
  const up = (cl !== null && o !== null && cl >= o);
  const vw = overlays["VWAP"] ? (param.seriesData.get(overlays["VWAP"]) || {}).value : undefined;
  const s = (lastCd && lastCd.sessions || {})[dateKey(param.time)];
  const when = new Date(param.time * 1000).toISOString().slice(0, 16).replace("T", " ");
  const row = (k, v) => `<div class="row"><span>${k}</span><b>${v}</b></div>`;
  let html = `<div class="t">${when}</div>` +
    row("O", px(o)) + row("H", px(h)) + row("L", px(l)) +
    `<div class="row"><span>C</span><b class="${up ? "up" : "down"}">${px(cl)}</b></div>`;
  if (vw !== undefined) html += row("VWAP", px(num(vw)));
  if (s) {
    const trig = truthy(s.triggered)
      ? '<span class="tag on">yes</span>' : '<span class="tag off">no</span>';
    html += "<hr>" + row("Gap", pct(num(s.gap))) +
      row("Premkt vol", vol(num(s.premarket_volume))) +
      row("1h vol", vol(num(s.firsthour_volume))) +
      `<div class="row"><span>Triggered</span>${trig}</div>`;
  }
  // Exit context — only on days a position was held: each active exit's level + whether the day's closes
  // reached it, and which exit fired. Surfaces "reached but didn't fire" cases.
  const xc = s && s.exit;
  if (xc && xc.held) {
    html += `<hr><div class="t">Exit — held (entry ${px(num(xc.entry))} · day ${xc.day})</div>`;
    (xc.levels || []).forEach(L => {
      if (L.note !== undefined) { html += `<div class="row"><span>${L.kind}</span><b>${L.note}</b></div>`; return; }
      const near = (!L.reached && L.dir === "up" && xc.high != null) ? ` · high ${px(num(xc.high))}` : "";
      const tag = L.reached ? '<span class="tag on">✓</span>' : '<span class="tag off">✗</span>';
      html += `<div class="row"><span>${L.kind} ${px(num(L.level))}${near}</span>${tag}</div>`;
    });
    html += xc.fired
      ? `<div class="row"><span>Fired</span><b class="up">${xc.fired}</b></div>`
      : `<div class="row"><span>Fired</span><span class="tag off">no exit</span></div>`;
  }
  tip.innerHTML = html;
  tip.style.display = "block";
  // place near the cursor, clamped so it never spills past the chart edges
  const w = tip.offsetWidth, hgt = tip.offsetHeight, cw = chartEl.clientWidth, ch = chartEl.clientHeight;
  let x = param.point.x + 16; if (x + w > cw) x = param.point.x - w - 16;
  let y = param.point.y + 16; if (y + hgt > ch) y = Math.max(0, param.point.y - hgt - 16);
  tip.style.left = Math.max(0, x) + "px";
  tip.style.top = y + "px";
}

function render(cd) {
  lastCd = cd;
  if (!cd || !cd.bars || !cd.bars.length) {
    if (!inited) document.getElementById("chart").innerHTML =
      '<div class="empty">No chart data for ' + (SYM || "this stock") + ' in run ' + RUN + '.</div>';
    return;
  }
  // re-render when the data OR the revealed replay window changes (bars grow as the backtest advances)
  const rkey = (cd.updated || "") + "|" + ((cd.replay && cd.replay.cur_date) || "") + "|" + cd.bars.length;
  if (inited && rkey === sig) return;   // unchanged -> leave the view alone
  ensureChart();
  candles.setData(cd.bars.map(b => ({ time: b.time, open: num(b.open), high: num(b.high),
    low: num(b.low), close: num(b.close) })));

  const names = Object.keys(cd.overlays || {});
  Object.keys(overlays).forEach(n => {
    if (names.indexOf(n) < 0) { try { chart.removeSeries(overlays[n]); } catch (_) {} delete overlays[n]; }
  });
  names.forEach((n, i) => {
    const pts = (cd.overlays[n] || []).filter(p => num(p.value) !== null).map(p => ({ time: p.time, value: num(p.value) }));
    if (!overlays[n]) overlays[n] = chart.addLineSeries({
      color: PAL[i % PAL.length], lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
    overlays[n].setData(pts);
  });

  const times = cd.bars.map(b => b.time);
  const snap = (t) => times.length ? times.reduce((a, c) => Math.abs(c - t) < Math.abs(a - t) ? c : a, times[0]) : t;
  // Conducted orders (filled/closed) are green/red arrows; skipped (shadow) signals are a grey circle +
  // SKIP tag — a distinct colour AND shape, so a conducted and a skipped order that land on the same bar
  // stay distinguishable instead of hiding each other.
  candles.setMarkers((cd.markers || []).map(m => {
    const buy = m.side === "buy", skip = m.status === "skipped";
    return {
      time: snap(m.time), position: buy ? "belowBar" : "aboveBar",
      color: skip ? "#9aa0a6" : (buy ? "#3ecf8e" : "#f0616d"),
      shape: skip ? "circle" : (buy ? "arrowUp" : "arrowDown"),
      text: (skip ? "SKIP " : "") + (buy ? "BUY" : "SELL") + (m.qty ? (" " + m.qty) : ""),
    };
  }).sort((a, b) => a.time - b.time));

  if (!inited) { chart.timeScale().fitContent(); inited = true; }
  else if (cd.replay) { chart.timeScale().fitContent(); }   // keep the growing replay in view
  sig = rkey;

  const bars = cd.bars, last = bars[bars.length - 1];
  const fmt = (t) => new Date(t * 1000).toISOString().slice(0, 10);
  const done = (cd.markers || []).filter(m => m.status !== "skipped");
  const buys = done.filter(m => m.side === "buy").length;
  const sells = done.filter(m => m.side === "sell").length;
  const skips = (cd.markers || []).filter(m => m.status === "skipped").length;
  document.getElementById("meta").innerHTML =
    `<div>last close <b>${px(num(last.close))}</b></div>` +
    `<div>bars <b>${bars.length}</b></div>` +
    `<div>range <b>${fmt(bars[0].time)} → ${fmt(last.time)}</b></div>` +
    `<div>buys <b>${buys}</b> · sells <b>${sells}</b> · skipped <b>${skips}</b></div>` +
    `<div>run <b>${RUN}</b></div>`;
  document.getElementById("legend").innerHTML =
    `<span><span class="sw" style="background:#3ecf8e"></span>up</span>` +
    `<span><span class="sw" style="background:#f0616d"></span>down</span>` +
    `<span><span class="sw" style="background:#9aa0a6"></span>skipped</span>` +
    names.map((n, i) => `<span><span class="sw" style="background:${PAL[i % PAL.length]}"></span>${n}</span>`).join("");
}

// ----- replay controls (present only when watching a backtest; drive the WHOLE backtest) -----
let _fastPoll = false;
function ctl(a) { fetch("/control?action=" + a); }
function speed(v) {
  fetch("/control?action=speed&value=" + v);
  const el = document.getElementById("speedVal"); if (el) el.textContent = Number(v).toFixed(2) + "s";
}
function replayStatus(cd) {
  const r = cd && cd.replay; if (!r) return;
  _fastPoll = (r.state === "running");
  const el = document.getElementById("replayState");
  if (el) el.textContent = r.state + (r.total ? ` · day ${r.cur}/${r.total}` : "")
    + (r.cur_date ? ` · ${r.cur_date}` : "");
  const sp = document.getElementById("speed");
  if (sp && document.activeElement !== sp) sp.value = r.delay;
  const sv = document.getElementById("speedVal");
  if (sv) sv.textContent = Number(r.delay).toFixed(2) + "s";
}

async function tick() {
  try {
    const r = await fetch("/chart?run=" + encodeURIComponent(RUN) + "&symbol=" + encodeURIComponent(SYM),
                          { cache: "no-store" });
    if (r.ok) { const cd = await r.json(); render(cd); replayStatus(cd); }
  } catch (e) { /* server gone — keep last view */ }
  // poll fast while a replay is actively running so candles reveal smoothly; otherwise relax to 4s
  setTimeout(tick, _fastPoll ? 1000 : 4000);
}
tick();
</script>
</body>
</html>"""


_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Trend-Join-Long — dashboard</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/hammer.js/2.0.8/hammer.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-zoom@2.0.1/dist/chartjs-plugin-zoom.min.js"></script>
<style>
  :root { color-scheme: light dark; }
  body { font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; margin: 0;
         background: #0f1115; color: #e7e9ee; }
  .wrap { max-width: 1100px; margin: 0 auto; padding: 24px; }
  h1 { font-size: 20px; font-weight: 600; margin: 0 0 2px; }
  .sub { color: #98a2b3; font-size: 13px; margin-bottom: 20px; }
  .cards { display: flex; flex-wrap: wrap; gap: 14px; margin-bottom: 22px; }
  .card { background: #181b22; border: 1px solid #262a33; border-radius: 12px;
          padding: 14px 18px; min-width: 170px; }
  .card .k { color: #98a2b3; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
  .card .v { font-size: 24px; font-weight: 600; margin-top: 4px; }
  .pos { color: #3ecf8e; } .neg { color: #f0616d; }
  .panel { background: #181b22; border: 1px solid #262a33; border-radius: 12px;
           padding: 16px 18px; margin-bottom: 20px; }
  .panel h2 { font-size: 14px; font-weight: 600; margin: 0 0 12px; color: #c7ccd6; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: right; padding: 7px 10px; border-bottom: 1px solid #23262e; white-space: nowrap; }
  th:first-child, td:first-child { text-align: left; }
  th { color: #98a2b3; font-weight: 500; }
  th.sortable { cursor: pointer; user-select: none; }
  th.sortable:hover { color: #c7ccd6; }
  .tbar { display: flex; justify-content: flex-end; margin-bottom: 6px; }
  .reset { background: #222732; color: #e7e9ee; border: 1px solid #2c3441; border-radius: 7px;
           padding: 3px 11px; font-size: 12px; cursor: pointer; }
  .reset:hover:not(:disabled) { background: #2a3140; }
  .reset:disabled { opacity: .45; cursor: default; }
  tr.filterrow th { padding: 2px 6px 7px; font-weight: 400; }
  .filt { width: 100%; box-sizing: border-box; background: #0f1115; color: #e7e9ee;
          border: 1px solid #2c3441; border-radius: 6px; padding: 3px 6px; font-size: 12px; font-family: inherit; }
  .filt::placeholder { color: #5a626e; }
  .filt:focus { outline: none; border-color: #6ea8fe; }
  td a { color: #6ea8fe; text-decoration: none; }
  td a:hover { text-decoration: underline; }
  .buy { color: #3ecf8e; } .sell { color: #f0616d; }
  .tag { font-size: 11px; padding: 1px 7px; border-radius: 999px; border: 1px solid #2c3441; color: #9aa4b2; }
  .tag.on { color: #3ecf8e; border-color: #1f5e44; }
  .empty { color: #6b7280; font-size: 13px; padding: 8px 0; }
  .controls { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
  .controls button { background: #222732; color: #e7e9ee; border: 1px solid #2c3441;
    border-radius: 8px; padding: 6px 13px; font-size: 13px; cursor: pointer; }
  .controls button:hover { background: #2a3140; }
  .controls label { color: #98a2b3; font-size: 13px; display: flex; align-items: center; gap: 7px; }
  .mono { font-variant-numeric: tabular-nums; color: #c7ccd6; min-width: 38px; }
  .scroll { max-height: 360px; overflow-y: auto; border: 1px solid #23262e; border-radius: 8px; }
  .scroll table thead { position: sticky; top: 0; z-index: 1; }
  .scroll table thead th { background: #181b22; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Trend-Join-Long dashboard</h1>
  <div class="sub" id="sub"></div>
  <div class="sub" id="runbar" style="display:none">Run:
    <select id="runPicker" onchange="location.href='/?run='+this.value"
            style="background:#0f1115;color:#e7e9ee;border:1px solid #2c3441;border-radius:6px;padding:3px 6px;font-size:12px"></select>
  </div>
__CONTROLS__
  <div class="cards" id="cards"></div>

  <div class="panel">
    <h2>Net worth
      <span class="tag" style="float:right;font-weight:400">drag to pan · wheel to zoom ·
        <button class="reset" onclick="if(_equity)_equity.resetZoom()">Reset zoom</button></span>
    </h2>
    <canvas id="equity" height="90"></canvas>
  </div>

  <div class="panel">
    <h2>Open positions <span class="tag" style="float:right;font-weight:400">click a symbol for its chart</span></h2>
    <div id="positions"></div>
  </div>

  <div class="panel">
    <h2>Buy &amp; sell orders <span class="tag" style="float:right;font-weight:400">filled / closed — scroll for history · click a symbol for its chart</span></h2>
    <div id="orders" class="scroll"></div>
  </div>

  <div class="panel">
    <h2>Skipped signals <span class="tag" style="float:right;font-weight:400">not taken (guard / cash) — scroll for more · also shown on each stock's chart</span></h2>
    <div id="skipped" class="scroll"></div>
  </div>

  <div class="panel">
    <h2>Watchlist — ROCE / price / VWAP / volume <span id="watchUpdated" class="tag" style="float:right;font-weight:400"></span></h2>
    <div id="watch"></div>
  </div>
</div>

<script>
let DATA = __DATA__;
if (window.ChartZoom) { try { Chart.register(window.ChartZoom); } catch (_) {} }
const REFRESH_MS = (Number("__REFRESH__") || 2) * 1000;
const num = (v) => (v === null || v === undefined || v === "" || v === "None") ? null : Number(v);
const money = (v) => v === null ? "—" : "$" + Number(v).toLocaleString(undefined, {maximumFractionDigits: 0});
const pct = (v) => v === null ? "—" : (Number(v) * 100).toFixed(1) + "%";
const vol = (v) => v === null ? "—" : Number(v).toLocaleString();
const px = (v) => v === null ? "—" : Number(v).toFixed(2);
// a stock name links to its own chart page (for the run being viewed), opened in a new browser tab
const symLink = (s) => `<a href="/stock?symbol=${encodeURIComponent(s)}&run=${DATA.run_id == null ? "latest" : DATA.run_id}" target="_blank" rel="noopener" title="Open ${s} chart">${s}</a>`;

function positions() {
  if (DATA.live && DATA.live.positions) return DATA.live.positions;
  return (DATA.positions_snapshot && DATA.positions_snapshot.positions) || [];
}

function cards() {
  const eq = DATA.equity || [];
  const last = eq.length ? eq[eq.length - 1] : null;
  const pos = positions();
  const posVal = pos.reduce((a, p) => a + (num(p.market_value) || 0), 0);
  const equity = DATA.live ? num(DATA.live.equity) : (last ? num(last.equity) : null);
  const cash = DATA.live ? num(DATA.live.cash) : (last ? num(last.cash) : null);
  // day P&L: latest equity minus first equity recorded on the latest date
  let day = null;
  if (eq.length) {
    const lastDay = String(last.ts).slice(0, 10);
    const first = eq.find(e => String(e.ts).slice(0, 10) === lastDay);
    if (first) day = num(last.equity) - num(first.equity);
  }
  const upnl = pos.reduce((a, p) => a + (num(p.unrealized_pnl) || 0), 0);
  const sign = (v) => v === null ? "" : (v >= 0 ? "pos" : "neg");
  const signed = (v) => v === null ? "—" : (v >= 0 ? "+" : "") + money(v);
  const C = [
    ["Net worth", money(equity), ""],
    ["Cash", money(cash), ""],
    ["Positions value", money(posVal), ""],
    ["Day P&L", signed(day), sign(day)],
    ["Open unrealized P&L", signed(upnl), sign(upnl)],
  ];
  document.getElementById("cards").innerHTML = C.map(
    ([k, v, c]) => `<div class="card"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`
  ).join("");
  document.getElementById("sub").textContent =
    `broker: ${DATA.broker} · ${DATA.live ? "live account" : "from recorded snapshot"} · generated ${DATA.generated}`;
}

let _equity = null, _eqMeta = [];
function equityChart() {
  // de-dupe to one point per timestamp (the live code snapshots twice per tick): keep the last
  const byTs = {};
  (DATA.equity || []).forEach(e => { byTs[e.ts] = e; });
  const pts = Object.keys(byTs).sort().map(ts => byTs[ts]);
  const labels = pts.map(e => String(e.ts).replace("T", " "));
  const series = pts.map(e => num(e.equity));

  // per-point tooltip metadata: the orders at that ts + the >=10%-move contributor (computed server-side)
  const contrib = DATA.contributors || {};
  // Attach each executed order to the NEAREST equity point in time. A live order's fill ts almost never
  // equals an equity-snapshot ts to the second (unlike the backtest, whose clock stamps both identically),
  // so the old exact `o.ts === pt.ts` match hid every live buy/sell marker on the net-worth plot.
  const ptEpoch = pts.map(e => Date.parse(String(e.ts)));
  const nearestIdx = (ts) => {
    const t = Date.parse(String(ts));
    if (!isFinite(t) || !ptEpoch.length) return -1;
    let lo = 0, hi = ptEpoch.length - 1;
    while (lo <= hi) { const m = (lo + hi) >> 1; if (ptEpoch[m] < t) lo = m + 1; else hi = m - 1; }
    let best = -1, bestD = Infinity;
    for (const j of [hi, lo]) if (j >= 0 && j < ptEpoch.length) {
      const d = Math.abs(ptEpoch[j] - t); if (d < bestD) { bestD = d; best = j; }
    }
    return best;
  };

  _eqMeta = pts.map((pt) => {
    const c = contrib[pt.ts];
    return { orders: [], contributor: c ? { symbol: c.symbol, amount: num(c.amount), pct: num(c.pct) } : null };
  });
  const buys = new Array(pts.length).fill(null);
  const sells = new Array(pts.length).fill(null);
  (DATA.orders || [])
    .filter(o => (o.status === "filled" || o.status === "closed") && o.price != null)  // executed only
    .forEach(o => {
      const i = nearestIdx(o.ts);
      if (i < 0) return;
      _eqMeta[i].orders.push({ symbol: o.symbol, side: o.side, qty: o.qty, price: num(o.price) });
      if (o.side === "buy") buys[i] = series[i]; else sells[i] = series[i];
    });

  // optional buy-and-hold benchmark line, aligned to the labels by ts
  const bmap = {}; ((DATA.baseline && DATA.baseline.series) || []).forEach(b => { bmap[b.ts] = num(b.value); });
  const hasBase = !!(DATA.baseline && DATA.baseline.series && DATA.baseline.series.length);
  const baseSeries = pts.map(e => (bmap[e.ts] !== undefined ? bmap[e.ts] : null));
  const baseLabel = (DATA.baseline && DATA.baseline.label) || "Buy & hold (top 3)";

  const mk = (data, color) => ({ data, showLine: false, pointRadius: 5, pointStyle: "triangle",
    pointBackgroundColor: color, pointBorderColor: color });
  const datasets = [
    { label: "Net worth", data: series, borderColor: "#6ea8fe", backgroundColor: "rgba(110,168,254,.12)",
      fill: true, tension: .25, pointRadius: 0, borderWidth: 2 },
    { label: "Buy", ...mk(buys, "#3ecf8e") },
    { label: "Sell", ...mk(sells, "#f0616d") },
  ];
  if (hasBase) datasets.push({ label: baseLabel, data: baseSeries, borderColor: "#e0a13c",
    borderDash: [6, 4], fill: false, tension: .25, pointRadius: 0, borderWidth: 2, spanGaps: true });

  if (_equity) {                      // update in place (no flash, no full rebuild)
    _equity.data.labels = labels;
    datasets.forEach((ds, k) => {
      if (_equity.data.datasets[k]) _equity.data.datasets[k].data = ds.data;
      else _equity.data.datasets[k] = ds;
    });
    _equity.update("none");
    return;
  }

  const tipLabel = (ctx) => {
    const i = ctx.dataIndex, lbl = ctx.dataset.label;
    if (lbl === "Buy" || lbl === "Sell") {
      const side = lbl.toLowerCase();
      const mine = ((_eqMeta[i] || {}).orders || []).filter(o => o.side === side);
      return mine.length ? mine.map(o => `${side.toUpperCase()} ${o.symbol} ${o.qty} @ ${px(o.price)}`) : null;
    }
    return `${lbl}: ${money(ctx.parsed.y)}`;
  };
  const tipAfter = (items) => {
    if (!items.length) return "";
    const c = (_eqMeta[items[0].dataIndex] || {}).contributor;
    if (!c) return "";
    const sp = c.pct >= 0 ? "+" : "", sa = c.amount >= 0 ? "+" : "";
    return `Δ ${sp}${(c.pct * 100).toFixed(1)}% — mainly ${c.symbol} (${sa}${money(c.amount)})`;
  };

  _equity = new Chart(document.getElementById("equity"), {
    type: "line",
    data: { labels, datasets },
    options: { responsive: true, animation: false,
      plugins: {
        legend: { display: true, labels: { color: "#98a2b3", boxWidth: 12, font: { size: 11 } } },
        tooltip: { callbacks: { label: tipLabel, afterBody: tipAfter } },
        zoom: { pan: { enabled: true, mode: "x" },
                zoom: { wheel: { enabled: true }, pinch: { enabled: true }, mode: "x" } },
      },
      scales: { x: { ticks: { color: "#6b7280", maxTicksLimit: 8 }, grid: { color: "#20242c" } },
                y: { ticks: { color: "#6b7280" }, grid: { color: "#20242c" } } } }
  });
}

// ----- sortable + filterable tables ------------------------------------------------
// Click a header to sort high→low; click again to reverse. Type in a column's filter box to
// narrow rows (substring, or a numeric comparator like ">100"/"<=50"). Reset clears both.
// Sort + filter are remembered per table id and re-applied after each /data refresh.
const _sort = {};     // elId -> { idx, dir: "desc"|"asc" }
const _filter = {};   // elId -> { [colIdx]: "text" }
function _sortVal(text) {
  const t = String(text).replace(/[,$%+]/g, "").replace(/—/g, "").trim();
  if (t === "") return { n: false, v: "" };
  const n = parseFloat(t);
  return isNaN(n) ? { n: false, v: t.toLowerCase() } : { n: true, v: n };
}
function _isActive(el) {
  const ft = _filter[el] || {};
  return !!_sort[el] || Object.keys(ft).some(k => ft[k] !== "");
}
function _applySort(el) {
  const st = _sort[el];
  const tbl = document.querySelector("#" + el + " table");
  const body = tbl && tbl.tBodies[0];
  if (!st || !body || body.rows.length < 2) return;
  const rows = Array.from(body.rows);
  rows.sort((a, b) => {
    const x = _sortVal((a.cells[st.idx] || {}).textContent || "");
    const y = _sortVal((b.cells[st.idx] || {}).textContent || "");
    let r;
    if (x.n && y.n) r = x.v - y.v;
    else r = x.v < y.v ? -1 : (x.v > y.v ? 1 : 0);
    return st.dir === "asc" ? r : -r;
  });
  rows.forEach(tr => body.appendChild(tr));
}
function _matchFilter(cellText, query) {
  query = String(query).trim();
  if (query === "") return true;
  const m = query.match(/^(>=|<=|>|<|=) *(.+)$/);   // numeric comparator, e.g. ">0.03"
  if (m) {
    const cv = _sortVal(cellText);
    const qn = parseFloat(m[2].replace(/[,$%+]/g, ""));
    if (cv.n && !isNaN(qn)) {
      switch (m[1]) {
        case ">":  return cv.v > qn;
        case "<":  return cv.v < qn;
        case ">=": return cv.v >= qn;
        case "<=": return cv.v <= qn;
        case "=":  return cv.v === qn;
      }
    }
  }
  return String(cellText).toLowerCase().includes(query.toLowerCase());
}
function _applyFilter(el) {
  const ft = _filter[el] || {};
  const tbl = document.querySelector("#" + el + " table");
  const body = tbl && tbl.tBodies[0];
  if (!body) return;
  const active = Object.keys(ft).filter(k => ft[k] !== "");
  for (const tr of Array.from(body.rows)) {
    const show = active.every(idx => _matchFilter((tr.cells[idx] || {}).textContent || "", ft[idx]));
    tr.style.display = show ? "" : "none";
  }
}
function _sortBy(el, idx) {
  const st = _sort[el];
  _sort[el] = (st && st.idx === idx && st.dir === "desc") ? { idx, dir: "asc" } : { idx, dir: "desc" };
  render();   // rebuild (refreshes the header arrow) then _applySort/_applyFilter re-apply
}
function _filterBy(el, idx, val) {
  if (!_filter[el]) _filter[el] = {};
  if (val === "") delete _filter[el][idx]; else _filter[el][idx] = val;
  _applyFilter(el);   // show/hide only — no rebuild, so typing stays smooth
  const btn = document.querySelector("#" + el + " .reset");
  if (btn) btn.disabled = !_isActive(el);
}
function _resetTable(el) {
  delete _sort[el];
  delete _filter[el];
  render();
}

function table(el, cols, rows, render, empty) {
  const node = document.getElementById(el);
  if (!rows.length) { node.innerHTML = `<div class="empty">${empty || "No data yet."}</div>`; return; }
  const st = _sort[el], ft = _filter[el] || {};
  // remember which filter box is focused (+ caret) so the 2s background refresh doesn't interrupt typing
  const ae = document.activeElement;
  const foc = (ae && ae.classList && ae.classList.contains("filt") && node.contains(ae))
    ? { idx: ae.dataset.idx, start: ae.selectionStart, end: ae.selectionEnd } : null;
  const head = "<tr>" + cols.map((c, i) => {
    const arrow = (st && st.idx === i) ? (st.dir === "desc" ? " ▼" : " ▲") : "";
    return `<th class="sortable" onclick="_sortBy('${el}',${i})">${c}${arrow}</th>`;
  }).join("") + "</tr>";
  const filt = "<tr class='filterrow'>" + cols.map((c, i) => {
    const v = (ft[i] || "").replace(/"/g, "&quot;");
    return `<th><input class="filt" data-idx="${i}" placeholder="filter" value="${v}"`
         + ` oninput="_filterBy('${el}',${i},this.value)"></th>`;
  }).join("") + "</tr>";
  node.innerHTML =
    `<div class="tbar"><button class="reset" onclick="_resetTable('${el}')"${_isActive(el) ? "" : " disabled"}>Reset</button></div>`
    + `<table><thead>${head}${filt}</thead><tbody>${rows.map(render).join("")}</tbody></table>`;
  _applySort(el);
  _applyFilter(el);
  if (foc) {   // restore focus + caret after the rebuild
    const inp = node.querySelector(`.filt[data-idx="${foc.idx}"]`);
    if (inp) { inp.focus(); try { inp.setSelectionRange(foc.start, foc.end); } catch (_) {} }
  }
}

// Real trades and skipped (shadow) signals share columns + a row renderer. The "Stop" column is unused
// by the current strategy, so it shows the trade's running peak (Local max) + the soft-exit arm level.
const ORDER_COLS = ["Time", "Symbol", "Side", "Qty", "Price", "Local max", "Soft exit", "Reason", "Status"];
function _orderRow(o) {
  const cls = o.side === "buy" ? "buy" : "sell";
  return `<tr>
    <td>${String(o.ts).replace("T", " ")}</td><td>${symLink(o.symbol)}</td>
    <td class="${cls}">${(o.side || "").toUpperCase()}</td><td>${o.qty}</td>
    <td>${px(num(o.price))}</td><td>${px(num(o.stop))}</td><td>${px(num(o.take_profit))}</td>
    <td>${o.reason || ""}</td><td>${o.status || ""}</td></tr>`;
}
function ordersTable() {  // executed trades only — filled/closed (not pending, not skipped)
  table("orders", ORDER_COLS, (DATA.orders || []).filter(o => o.status === "filled" || o.status === "closed"),
    _orderRow, "No orders yet.");
}
function skippedTable() {  // not-taken shadow signals, in their own scrollable table (also shown per-stock)
  table("skipped", ORDER_COLS, (DATA.orders || []).filter(o => o.status === "skipped"),
    _orderRow, "No skipped signals.");
}

function positionsTable() {
  const live = !!DATA.live;   // the Sell button only makes sense on the live/paper account
  const cols = ["Symbol", "Qty", "Avg entry", "Price", "Mkt value", "Unrealized P&L"];
  if (live) cols.push("");    // action column (Sell)
  table("positions", cols,
    positions(), p => {
      const u = num(p.unrealized_pnl);
      const c = u === null ? "" : (u >= 0 ? "pos" : "neg");
      const sell = live
        ? `<td><button class="reset sell" onclick="sellPosition('${p.symbol}')">Sell</button></td>` : "";
      return `<tr><td>${symLink(p.symbol)}</td><td>${p.qty}</td><td>${px(num(p.avg_entry))}</td>
        <td>${px(num(p.current_price))}</td><td>${money(num(p.market_value))}</td>
        <td class="${c}">${u === null ? "—" : (u >= 0 ? "+" : "") + px(u)}</td>${sell}</tr>`;
    }, "No open positions — place a trade, or run with --demo.");
}

// Manual liquidation: close an entire position at market to recover its cash. Places a REAL order on the
// account, so confirm first; the next /data poll drops the closed position and shows the recovered cash.
function sellPosition(sym) {
  if (!confirm("Sell your ENTIRE " + sym + " position at market?\\nThis places a real order on the account.")) return;
  fetch("/sell", {method: "POST", headers: {"Content-Type": "application/json"},
                  body: JSON.stringify({symbol: sym})})
    .then(r => r.json())
    .then(j => { if (!j.ok) alert("Sell failed: " + (j.error || "unknown")); else refresh(); })
    .catch(e => alert("Sell request failed: " + e));
}

// Live change of a watched value since the previous /data poll (signed + colored; — on first poll).
let _prevWatch = {};
function _delta(prev, now) {
  if (prev === null || prev === undefined || now === null) return "—";
  const d = now - prev;
  if (Math.abs(d) < 0.005) return '<span style="color:#98a2b3">0.00</span>';
  return `<span class="${d > 0 ? "pos" : "neg"}">${(d > 0 ? "+" : "") + d.toFixed(2)}</span>`;
}
function watchTable() {
  const upd = document.getElementById("watchUpdated");
  if (upd) upd.textContent = DATA.watch_updated ? ("updated " + String(DATA.watch_updated).replace("T", " ")) : "";
  table("watch", ["Rank", "Symbol", "ROCE", "Price", "VWAP", "Premkt vol", "1h vol", "Gap", "Uptrend", "Eligible", "Triggered", "Δ Price", "Δ VWAP"],
    DATA.watch || [], m => {
      const tag = (v) => { const on = (v === true || String(v) === "True"); return `<span class="tag ${on ? "on" : ""}">${on ? "yes" : "no"}</span>`; };
      const rank = (m.rank === null || m.rank === undefined || m.rank === "") ? "—" : m.rank;
      const prev = _prevWatch[m.symbol] || {};
      return `<tr>
        <td>${rank}</td><td>${symLink(m.symbol)}</td><td>${pct(num(m.roce))}</td><td>${px(num(m.current_price))}</td>
        <td>${px(num(m.vwap))}</td><td>${vol(num(m.premarket_volume))}</td><td>${vol(num(m.firsthour_volume))}</td>
        <td>${pct(num(m.gap))}</td><td>${tag(m.uptrend)}</td><td>${tag(m.eligible)}</td><td>${tag(m.triggered)}</td>
        <td>${_delta(prev.price, num(m.current_price))}</td><td>${_delta(prev.vwap, num(m.vwap))}</td></tr>`;
    }, "No qualified names yet — run screen first (and --live needs a data feed).");
}

// ----- replay controls (only present when watching a backtest) -----
function ctl(a) { fetch("/control?action=" + a); }
function speed(v) {
  fetch("/control?action=speed&value=" + v);
  const el = document.getElementById("speedVal"); if (el) el.textContent = Number(v).toFixed(2) + "s";
}
function replayStatus() {
  const r = DATA.replay; if (!r) return;
  const el = document.getElementById("replayState");
  if (el) el.textContent = r.state + (r.total ? ` · day ${r.cur}/${r.total}` : "");
  const sp = document.getElementById("speed");
  if (sp && document.activeElement !== sp) sp.value = r.delay;
  const sv = document.getElementById("speedVal");
  if (sv) sv.textContent = Number(r.delay).toFixed(2) + "s";
}

function runPicker() {
  const bar = document.getElementById("runbar"), sel = document.getElementById("runPicker");
  const runs = DATA.runs || [];
  if (!bar || !sel || !runs.length) { if (bar) bar.style.display = "none"; return; }
  bar.style.display = "";
  const sig = runs.map(r => r.id).join(",");          // rebuild options only when the set changes
  if (sel.dataset.sig !== sig) {
    sel.innerHTML = runs.map(r => `<option value="${r.id}">${r.label}</option>`).join("");
    sel.dataset.sig = sig;
  }
  if (DATA.run_id != null) sel.value = String(DATA.run_id);
}

function render() {
  runPicker(); cards(); equityChart(); positionsTable(); ordersTable(); skippedTable(); watchTable(); replayStatus();
}
async function refresh() {
  try {
    const r = await fetch("/data?run=" + (DATA.run_id == null ? "" : DATA.run_id), { cache: "no-store" });
    if (r.ok) {
      // snapshot the current price/VWAP per symbol so watchTable can show the live delta vs this poll
      const prev = {};
      (DATA.watch || []).forEach(m => { prev[m.symbol] = { price: num(m.current_price), vwap: num(m.vwap) }; });
      _prevWatch = prev;
      DATA = await r.json(); render();
    }
  } catch (e) { /* server gone or static file:// page — keep the last data */ }
}
render();
setInterval(refresh, REFRESH_MS);
</script>
</body>
</html>"""
