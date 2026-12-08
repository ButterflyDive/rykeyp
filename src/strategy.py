# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""TrendJoinLong — orchestrates the funnel into broker orders.

One evaluation pass (`run_once`):
  1. start from the qualified universe (ROCE + liquidity, ranked by ROCE / market cap);
  2. evaluate the gap + VWAP-cross entry on each (no trend / EMA filter);
  3. size each fresh trigger at ``ceil(sizing.cash_fraction · leftover cash / price)`` shares
     (10% of cash, rounded up) and submit a plain buy — or skip + log it if unaffordable.

`manage_positions` exits a position the instant price crosses back below the session
VWAP — no stop-loss, no target.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid

from .broker import make_broker
from .config import cache_dir, owning_entry, resolve_exits, strategy_entries
from .data import make_provider
from .recorder import Recorder
from .risk import can_open, size_entry
from .screener.roce_screener import (
    load_qualified_ranks,
    load_qualified_scores,
    qualified_symbols,
)
from .signals.entry import entry_reason, evaluate_entry
from .signals.exits import ExitSignal, new_position_state, resolve_strategy_exit
from .signals.sessions import regular_session


def _prev_close(daily, session_date) -> float | None:
    prior = daily[[ts.date() < session_date for ts in daily.index]]
    if len(prior):
        return float(prior["close"].iloc[-1])
    return float(daily["close"].iloc[-2]) if len(daily) >= 2 else None


# Order-ledger state machine: map Alpaca's raw statuses onto the bot's five states + terminal flag.
_TERMINAL_FILLED = {"filled"}
_TERMINAL_DEAD = {"canceled", "cancelled", "expired", "rejected", "replaced", "done_for_day"}


def _ledger_state(status):
    """(bot_state, terminal_int) for a raw broker status. Unknown/in-flight -> WORKING, non-terminal."""
    s = (status or "").lower()
    if s in _TERMINAL_FILLED:
        return "FILLED", 1
    if s in _TERMINAL_DEAD:
        return "DEAD", 1
    return "WORKING", 0


class TrendJoinLong:
    def __init__(self, cfg, provider=None, broker=None, recorder=None,
                 persist_state=False, reset=False):
        self.cfg = cfg
        self.provider = provider or make_provider(cfg)
        self.broker = broker or make_broker(cfg)
        self.recorder = recorder or Recorder(cfg)
        # Per-held-symbol exit tracking (entry, peak, local_max, soft-exit timer) — the same fields the
        # backtest carries per position, so soft_exit / peak execute identically live. `_day_index` is a
        # trading-day counter (bumped when the session date advances) for soft_exit's multi-day timer.
        self._day_index = 0
        self._last_session_date = None
        # Live only (engine sets persist_state=True): mirror `_state` to disk so soft-exit timers,
        # `entry_date` and peak/local-max survive a process restart instead of resetting. Off in the
        # backtest (default) so the simulated run does no disk I/O and stays pure / reproducible.
        self._persist_state = persist_state
        # Resolve the state file only in live mode — a backtest / unit-test cfg may not carry a data block.
        self._state_path = (cache_dir(cfg) / "live_state.json") if persist_state else None
        if persist_state and reset:
            self._clear_state_file()
        self._state: dict[str, dict] = self._load_state() if (persist_state and not reset) else {}

    # ----- live exit-state persistence (all no-ops in backtest) ----------
    def _save_state(self) -> None:
        """Mirror `_state` to `{cache_dir}/live_state.json` (live only). Called after each pass so a
        restart reloads soft-exit timers / entry_date rather than resetting them."""
        if not self._persist_state:
            return
        try:
            data = {}
            for sym, st in self._state.items():
                d = dict(st)
                ed = d.get("entry_date")
                d["entry_date"] = ed.isoformat() if hasattr(ed, "isoformat") else ed
                data[sym] = d
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps(data, indent=2))
        except Exception as exc:
            print(f"[strategy] could not persist live state: {exc}")

    def _load_state(self) -> dict:
        """Reload persisted `_state`, parsing `entry_date` back to a date. Missing/corrupt file -> {}."""
        try:
            if not self._state_path.exists():
                return {}
            data = json.loads(self._state_path.read_text())
        except Exception as exc:
            print(f"[strategy] could not load live state: {exc}")
            return {}
        for st in data.values():
            ed = st.get("entry_date")
            if isinstance(ed, str):
                try:
                    st["entry_date"] = dt.date.fromisoformat(ed)
                except ValueError:
                    st["entry_date"] = None
        return data

    def _clear_state_file(self) -> None:
        try:
            self._state_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _entry_date_for(self, symbol):
        """Best-effort entry date from a position's recorded buy timestamp — so a position seeded after a
        restart (no persisted state) keeps intraday_gain / soft-exit timing instead of a null entry_date."""
        try:
            buys = [o for o in self.recorder.store.orders()
                    if o.get("symbol") == symbol and o.get("side") == "buy"]
            ts = buys[-1].get("ts") if buys else None
            if ts:
                return dt.date.fromisoformat(str(ts)[:10])
        except Exception:
            pass
        return None

    # ----- live order ledger + confirmation (all no-ops in backtest) ----------
    def _ledger_apply(self, coid, res) -> None:
        """Update a ledger row from a fresh OrderResult (state / status / fills / terminal)."""
        state, terminal = _ledger_state(res.status)
        self.recorder.store.ledger_update(
            coid, broker_order_id=res.id, state=state, broker_status=res.status,
            filled_qty=getattr(res, "filled_qty", 0.0) or 0.0,
            filled_avg_price=res.filled_avg_price, terminal=terminal)

    def _open_buy_symbols(self) -> set:
        """Symbols with a non-terminal buy order in the ledger — so we never double-send an entry."""
        return {r["symbol"] for r in self.recorder.store.ledger_open() if r["side"] == "buy"}

    def _pending_buy_notional(self) -> float:
        """Cash committed to still-open (non-terminal) BUY orders in the ledger — the value of buys that
        have been sent but not yet filled. Subtracted from settled cash so a new entry can't re-spend cash
        an unfilled live order will consume. 0 in the backtest (the sim broker fills instantly, no ledger)."""
        try:
            return sum(float(r.get("qty") or 0) * float(r.get("limit_price") or 0)
                       for r in self.recorder.store.ledger_open() if r.get("side") == "buy")
        except Exception:
            return 0.0

    def _record_confirmed_fill(self, row, res) -> None:
        """A previously-pending live BUY just confirmed FILLED — mirror it into the ``orders`` table as a
        ``filled`` order. Live entries fill asynchronously, so at submission time ``run_once`` only logged a
        ``pending_new`` row; without this the fill lives only in the ledger and the chart (which marks
        ``filled``/``closed`` orders) shows no buy marker, and the position looks like an orphan. Logging the
        fill here fixes both. Sells aren't handled here — exits are logged ``closed`` at exit time."""
        qty = getattr(res, "filled_qty", 0.0) or row.get("qty") or 0
        px = res.filled_avg_price or row.get("limit_price")
        intent = row.get("intent") or ""
        reason = intent.split(":", 1)[1].strip() if ":" in intent else intent   # "entry:entry: x" -> "entry: x"
        self.recorder.log_order(row["symbol"], "buy", qty, px, "filled", reason=reason)

    def _place_entry(self, symbol, qty, price, reason):
        """Submit an entry buy. LIVE: record it in the ledger with an idempotency key and skip if a working
        order for the symbol already exists (no double-send); an ambiguous submit is resolved by lookup.
        BACKTEST (persist_state=False): a plain submit, byte-for-byte as before."""
        if not self._persist_state:
            return self.broker.submit_order(symbol, qty, side="buy", type="limit",
                                            limit_price=price, ref_price=price)
        if symbol in self._open_buy_symbols():
            return None   # already have a working entry order -> don't stack a duplicate
        coid = uuid.uuid4().hex
        self.recorder.store.ledger_put(client_order_id=coid, symbol=symbol, side="buy",
                                       intent=f"entry:{reason}", qty=qty, limit_price=price,
                                       state="SUBMITTED")
        try:
            res = self.broker.submit_order(symbol, qty, side="buy", type="limit",
                                           limit_price=price, ref_price=price, client_order_id=coid)
        except Exception as exc:                      # ambiguous — did it actually land?
            res = self.broker.get_order(client_order_id=coid)
            if res is None:
                self.recorder.store.ledger_update(coid, state="DEAD", broker_status="submit_error",
                                                  terminal=1, note=f"submit failed: {exc}")
                return None
        self._ledger_apply(coid, res)
        return res

    def _record_exit_order(self, symbol, qty, price, reason, res) -> None:
        """Ledger an exit order (LIVE only). Exits are market closes, so they usually return filled."""
        if not self._persist_state or res is None:
            return
        state, terminal = _ledger_state(res.status)
        self.recorder.store.ledger_put(
            client_order_id=uuid.uuid4().hex, broker_order_id=res.id, symbol=symbol, side="sell",
            intent=f"exit:{reason}", qty=qty, limit_price=price, state=state, broker_status=res.status,
            filled_qty=getattr(res, "filled_qty", 0.0) or 0.0, filled_avg_price=res.filled_avg_price,
            terminal=terminal)

    def reconcile_orders(self) -> None:
        """Poll every non-terminal ledger order and refresh its state from the broker. LIVE only; called at
        the top of each engine tick + on startup so 'the world changed while we weren't looking' is caught."""
        if not self._persist_state:
            return
        for row in self.recorder.store.ledger_open():
            coid = row["client_order_id"]
            res = self.broker.get_order(order_id=row.get("broker_order_id"), client_order_id=coid)
            if res is None:
                continue
            self._ledger_apply(coid, res)
            # A pending BUY that just confirmed FILLED: record it in the orders table so it shows as a buy
            # marker (async live fills otherwise only ever update the ledger). Runs once — the ledger row is
            # now terminal and won't be polled again.
            if res.status == "filled" and row["side"] == "buy":
                self._record_confirmed_fill(row, res)

    # ----- eligibility + signal -----------------------------------------
    def eligible_symbols(self, symbols=None, verbose=False) -> list[str]:
        """The tradable set is just the qualified universe (no trend filter)."""
        if symbols is not None:
            return list(symbols)
        return qualified_symbols(self.cfg, provider=self.provider)

    def evaluate_symbol(self, symbol: str):
        """Return ``(entry_signal_or_None, daily_df)`` for one name (no trend gate)."""
        daily = self.provider.daily_bars(symbol)
        if daily is None or len(daily) == 0:
            return None, daily
        intraday = self.provider.intraday_bars(symbol, bar_minutes=int(self.cfg.data.bar_minutes))
        if intraday is None or len(intraday) == 0:
            return None, daily
        session_date = max(b.date() for b in intraday.index)
        prev_close = _prev_close(daily, session_date)
        return evaluate_entry(symbol, intraday, prev_close, self.cfg), daily

    # ----- live / once execution ----------------------------------------
    def run_once(self, day_start_equity=None, verbose=True) -> list[dict]:
        cfg, broker, rec = self.cfg, self.broker, self.recorder
        account = broker.get_account()
        positions = broker.get_positions()
        held = {p.symbol for p in positions}
        actions: list[dict] = []

        eligible = qualified_symbols(cfg, provider=self.provider)
        roce_map = load_qualified_scores(cfg)
        rank_map = load_qualified_ranks(cfg)
        n_ranked = len(rank_map)          # N for rank_proportional sizing (total ranked names)
        if verbose:
            print(f"Equity ${account.equity:,.0f} | cash ${account.cash:,.0f} | "
                  f"{len(positions)} open | scanning {len(eligible)} ranked names")

        for symbol in eligible:
            if symbol in held:
                continue
            try:
                sig, daily = self.evaluate_symbol(symbol)
            except Exception as exc:
                if verbose:
                    print(f"  {symbol}: eval error: {exc}")
                continue

            self._record_metric(symbol, sig, daily, roce_map.get(symbol), rank_map.get(symbol))
            if sig is None or not sig.triggered:
                continue

            account = broker.get_account()  # refresh cash + positions after any prior buys this pass
            # Cash-never-negative lock: size and gate against SETTLED cash minus the notional of buys that
            # are still outstanding (not yet filled). Live limit fills lag, so Alpaca's `cash` doesn't drop
            # when an order is accepted — without this, N buys in one pass each pass a per-order check yet
            # collectively overdraw. A just-submitted live buy is already in the ledger (pending); for the
            # sim broker it filled instantly so `cash` already dropped and the ledger is empty. Either way
            # `avail` is the true remaining cash, so the sum of committed buys can never exceed settled cash.
            avail = max(0.0, account.cash - self._pending_buy_notional())
            # portfolio guards: max_positions / max_exposure, plus the daily-loss circuit breaker when the
            # engine passes the day's opening equity (None in a one-shot / backtest -> that branch is inert).
            ok, reason = can_open(account.equity, broker.get_positions(), cfg,
                                  day_start_equity=day_start_equity)
            if not ok:
                rec.log_order(symbol, "buy", 0, sig.entry_price, "skipped", reason=reason)
                actions.append({"symbol": symbol, "status": "skipped", "detail": reason})
                continue
            qty = size_entry(account.equity, avail, len(broker.get_positions()),
                             sig.entry_price, cfg, rank=rank_map.get(symbol), n_total=n_ranked)
            if qty <= 0 or qty * sig.entry_price > avail:
                # would overdraw available cash — record the signal, don't submit (cash stays >= 0)
                rec.log_order(symbol, "buy", max(qty, 0), sig.entry_price, "skipped",
                              reason="insufficient cash")
                actions.append({"symbol": symbol, "status": "skipped", "detail": "insufficient cash"})
                continue

            # Plain limit buy — NO server-side stop. In the bot-authoritative model the bot owns every exit:
            # the `hard_stop` scan runs each tick in manage_positions and fires the -hard_stop% exit itself
            # (see docs/ORDER-LIFECYCLE-DESIGN.md). The reconciler re-checks exits on restart to cover downtime.
            ereason = entry_reason(sig)
            res = self._place_entry(symbol, qty, sig.entry_price, ereason)
            if res is None:   # live: a working entry order already exists -> don't double-send
                actions.append({"symbol": symbol, "status": "pending",
                                "detail": "open order already exists — not re-sending"})
                continue

            # Fill confirmation: only treat the symbol as held / seed exit state once the order actually
            # filled (or a position exists). Otherwise it's pending — record it and move on, so we never
            # manage a phantom position. (Backtest fills instantly -> status "filled" -> same as before.)
            if not (res.status == "filled" or broker.has_position(symbol)):
                rec.log_order(symbol, "buy", qty, sig.entry_price, res.status, reason=ereason)
                actions.append({"symbol": symbol, "status": res.status,
                                "detail": f"order {res.status} — not filled, no position seeded"})
                if verbose:
                    print(f"  PENDING {symbol}: order {res.status} (not filled)")
                continue

            entry_px = res.filled_avg_price or sig.entry_price
            held.add(symbol)
            # Seed per-position exit tracking so soft_exit/peak/intraday_gain can run (same shape as the
            # backtest). `entry_date` is the entry bar's session date (not now()) so it stays clock-correct
            # in the server backtest.
            self._state[symbol] = {"entry": entry_px, "entry_name": owning_entry(cfg, sig),
                                   "entry_date": sig.entry_time.date() if sig.entry_time is not None else None,
                                   **new_position_state(entry_px)}
            detail = f"{qty} sh @ {entry_px:.2f} (~{cfg.sizing.cash_fraction:.0%} of cash) — {ereason}"
            rec.log_order(symbol, "buy", qty, sig.entry_price, res.status, reason=ereason)
            actions.append({"symbol": symbol, "status": res.status, "detail": detail})
            if verbose:
                print(f"  ENTER {symbol}: {detail} [{res.status}]")

            # Same-day exit check: a position can exit on its own entry day (e.g. intraday_gain's +15%, or a
            # fast reversal). Live catches this on later intraday ticks; the once-per-day backtest never
            # re-checks the entry day, so do it now over the entry day's bars AFTER the entry. Same shared
            # routine, so backtest == live: live only has bars up to now (no premature exit), the backtest
            # server serves the whole entry day (catches the move).
            pos = next((p for p in broker.get_positions() if p.symbol == symbol), None)
            if pos is not None:
                try:
                    same_day = self.provider.intraday_bars(symbol, bar_minutes=int(cfg.data.bar_minutes))
                    ex = self._strategy_exit(pos, same_day, after=sig.entry_time)
                except Exception:
                    ex = None
                if ex is not None and ex.should_exit:
                    cres = broker.close_position(symbol, ref_price=ex.price)
                    self._record_exit_order(symbol, qty, ex.price, ex.reason, cres)
                    self._state.pop(symbol, None)
                    held.discard(symbol)
                    rec.log_order(symbol, "sell", qty, ex.price, "closed", reason=ex.reason)
                    actions.append({"symbol": symbol, "status": "closed", "detail": ex.reason})
                    if verbose:
                        print(f"  EXIT (same day) {symbol}: {ex.reason}")

        rec.snapshot_equity(broker.get_account(), broker.get_positions())
        self._save_state()
        return actions

    def _record_metric(self, symbol, sig, daily, roce, rank=None) -> None:
        if sig is not None:
            self.recorder.log_metric(
                symbol, roce=roce, rank=rank, current_price=sig.current_price, vwap=sig.vwap_last,
                premarket_volume=sig.premarket_volume, firsthour_volume=sig.firsthour_volume,
                gap=sig.gap, uptrend=True, eligible=True, triggered=sig.triggered)
        else:
            cur = float(daily["close"].iloc[-1]) if daily is not None and len(daily) else None
            self.recorder.log_metric(symbol, roce=roce, rank=rank, current_price=cur,
                                     uptrend=True, eligible=True, triggered=False)

    def _observe_date(self, d) -> None:
        """Advance the trading-day counter when the session date moves forward (soft_exit counts
        trading days). The absolute value is irrelevant — only day-to-day differences matter."""
        if d is None:
            return
        if self._last_session_date is None:
            self._last_session_date = d
        elif d > self._last_session_date:
            self._day_index += 1
            self._last_session_date = d

    def manage_positions(self, verbose=True) -> list[dict]:
        """Manage each open position through its full exit set (the same routine the backtest uses)."""
        cfg, broker, rec = self.cfg, self.broker, self.recorder
        actions: list[dict] = []

        held = {p.symbol for p in broker.get_positions()}
        for sym in list(self._state):          # drop tracking for anything no longer held
            if sym not in held:
                self._state.pop(sym, None)

        recorded = self._recorded_buy_symbols()
        for pos in broker.get_positions():
            ex = None
            try:
                intraday = self.provider.intraday_bars(pos.symbol, bar_minutes=int(cfg.data.bar_minutes))
                if intraday is not None and len(intraday):
                    self._observe_date(max(b.date() for b in intraday.index))
                ex = self._strategy_exit(pos, intraday)   # the position's full exit set (entry + common stop)
            except Exception as exc:
                if verbose:
                    print(f"  {pos.symbol}: exit-eval error: {exc}")
            # Orphan safety net: a position the machine has no record of opening (predates a reset / another
            # session / manual) still gets its stop+target honored from the broker's own bought price + mark,
            # even when intraday bars are unavailable — so it can't be stranded in a slot. Recorded positions
            # keep the bar-based mechanism above (backtest positions are all recorded, so nothing changes there).
            if ex is None and pos.symbol not in recorded:
                ex = self._price_exit(pos)
            if ex is not None and ex.should_exit:
                cres = broker.close_position(pos.symbol, ref_price=ex.price)
                self._record_exit_order(pos.symbol, pos.qty, ex.price, ex.reason, cres)
                self._state.pop(pos.symbol, None)
                rec.log_order(pos.symbol, "sell", pos.qty, ex.price, "closed", reason=ex.reason)
                actions.append({"symbol": pos.symbol, "status": "closed", "detail": ex.reason})
                if verbose:
                    print(f"  EXIT {pos.symbol}: {ex.reason}")

        rec.snapshot_equity(broker.get_account(), broker.get_positions())
        self._save_state()
        return actions

    def _owning_entry_for(self, symbol):
        """Which strategy entry opened this symbol — read from its latest recorded buy `reason`
        (`entry: <path>`). Falls back to the first enabled entry for an ambiguous/unknown reason."""
        try:
            buys = [o for o in self.recorder.store.orders()
                    if o.get("symbol") == symbol and o.get("side") == "buy"]
        except Exception:
            buys = []
        reason = (buys[-1].get("reason") or "") if buys else ""
        path = reason.split("entry:", 1)[1].strip() if "entry:" in reason else ""
        if path in ("gap-and-go",):
            return "gap_and_go"
        ents = strategy_entries(self.cfg)            # unknown -> first enabled entry
        return ents[0][0] if ents else None

    def _recorded_buy_symbols(self) -> set:
        """Symbols this run's order log shows the machine actually bought (status != 'skipped'). A held
        position NOT in this set is an *orphan* — opened before a reset, in another session, or manually."""
        try:
            return {o.get("symbol") for o in self.recorder.store.orders()
                    if o.get("side") == "buy" and o.get("status") != "skipped"}
        except Exception:
            return set()

    def _price_exit(self, pos):
        """Price-only exit for an orphan position, from the broker's OWN numbers (no bars needed):
        ``pos.avg_entry_price`` (the server's bought price) and ``pos.current_price`` (the server's mark),
        both straight off the broker's position record. Honors hard_stop / take_profit so a position the
        data feed can't serve is never stranded. Returns an ``ExitSignal`` or ``None``."""
        entry = float(getattr(pos, "avg_entry_price", 0.0) or 0.0)
        px = float(getattr(pos, "current_price", 0.0) or 0.0)
        if entry <= 0 or px <= 0:
            return None
        specs = resolve_exits(self.cfg, self._owning_entry_for(pos.symbol))
        hard_pct = float((specs.get("hard_stop") or {}).get("pct", 0.80))
        if hard_pct > 0 and px <= hard_pct * entry:
            return ExitSignal(symbol=pos.symbol, should_exit=True, price=px,
                              reason=f"hard stop (broker price): at/below {hard_pct:.0%} of entry")
        tp_pct = float((specs.get("take_profit") or {}).get("pct", 0.0) or 0.0)
        if tp_pct > 0 and px >= (1 + tp_pct) * entry:
            return ExitSignal(symbol=pos.symbol, should_exit=True, price=px,
                              reason=f"take profit (broker price): at/above +{tp_pct:.0%}")
        return None

    def _strategy_exit(self, pos, intraday, after=None):
        """Decide this position's exit via the shared `resolve_strategy_exit` — the *same* routine the
        backtest uses — so take_profit / soft_exit / peak / hard_stop / vwap_cross all run identically
        live, earliest trigger wins. The per-position `state` (peak / local-max / soft-exit timer) is
        carried in `self._state`; a position with no tracking (e.g. opened before a restart) is seeded
        on the fly from its recorded owning entry. ``after`` (a bar timestamp) restricts the scan to bars
        strictly after it — used for the same-day check right after an entry (skip the entry bar / earlier)."""
        cfg = self.cfg
        state = self._state.get(pos.symbol)
        if state is None:
            # Opened before this process started (e.g. no persisted state): recover the entry day from the
            # recorded buy timestamp so entry-day timing (intraday_gain / soft-exit counter) stays correct;
            # falls back to None only if the order log has no usable timestamp.
            state = {"entry": pos.avg_entry_price, "entry_name": self._owning_entry_for(pos.symbol),
                     "entry_date": self._entry_date_for(pos.symbol),
                     **new_position_state(pos.avg_entry_price)}
            self._state[pos.symbol] = state
        reg = regular_session(intraday)
        if reg is None or len(reg) == 0:
            return None
        specs = resolve_exits(cfg, state.get("entry_name"))
        res = resolve_strategy_exit(cfg, specs, reg, after, state, self._day_index)
        if res is None:
            return None
        _ts, price, reason = res
        return ExitSignal(pos.symbol, True, price, float("nan"), float("nan"), reason)

    def record_watchlist(self, verbose=False) -> list[dict]:
        """Refresh price / session-VWAP / premarket & first-hour volume for the cached
        qualified set, independent of trading, and write a ``watchlist.json`` snapshot the
        dashboard reads live. Uses the cached screen — never re-runs the slow fundamental
        screen — so it is cheap enough to call on a short interval."""
        cfg = self.cfg
        symbols = qualified_symbols(cfg, provider=self.provider, refresh_if_stale=False)
        roce_map = load_qualified_scores(cfg)
        rank_map = load_qualified_ranks(cfg)
        rows: list[dict] = []
        for symbol in symbols:
            try:
                daily = self.provider.daily_bars(symbol)
                intraday = self.provider.intraday_bars(symbol, bar_minutes=int(cfg.data.bar_minutes))
                sdate = (max(b.date() for b in intraday.index)
                         if intraday is not None and len(intraday) else None)
                prev_close = _prev_close(daily, sdate) if sdate else None
                sig = evaluate_entry(symbol, intraday, prev_close, cfg)
            except Exception as exc:
                if verbose:
                    print(f"  {symbol}: watchlist refresh failed: {exc}")
                # keep the filtered-in name on the watchlist even when its data fetch fails
                rows.append({"symbol": symbol, "rank": rank_map.get(symbol),
                             "roce": roce_map.get(symbol), "uptrend": True, "eligible": True,
                             "triggered": False})
                continue
            rows.append({
                "symbol": symbol, "rank": rank_map.get(symbol), "roce": roce_map.get(symbol),
                "current_price": sig.current_price, "vwap": sig.vwap_last,
                "premarket_volume": sig.premarket_volume, "firsthour_volume": sig.firsthour_volume,
                "gap": sig.gap, "uptrend": True, "eligible": True,
                "triggered": sig.triggered,
            })
        self.recorder.snapshot_watchlist(rows)
        return rows
