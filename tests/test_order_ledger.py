"""Order-lifecycle ledger + reconciliation (live path). Drives the real strategy with persist_state=True
against a controllable fake broker and a real Store, asserting the ledger records/confirms orders,
prevents double-sends, reconciles working orders to terminal, and adopts an ambiguous submit.

Backtest parity (this machinery is inert when persist_state=False) is covered by the --server backtest
and test_exit_parity.py.
"""

import datetime as dt
from pathlib import Path

from src import strategy
from src.broker.base import Account, OrderResult, Position
from src.config import load_config
from src.signals.entry import EntrySignal
from src.store import Store
from src.strategy import TrendJoinLong


class FakeBroker:
    """Configurable broker: choose the submit status, whether it creates a position, and whether the
    submit call raises *after* the order lands (to exercise the ambiguous-submit path)."""

    def __init__(self, submit_status="filled", creates_position=True, submit_raises=False):
        self.submit_status = submit_status
        self.creates_position = creates_position
        self.submit_raises = submit_raises
        self._positions = {}
        self._orders = {}
        self.submit_calls = 0

    def get_account(self):
        return Account(100_000.0, 100_000.0, 100_000.0)

    def get_positions(self):
        return [Position(s, p["qty"], p["px"]) for s, p in self._positions.items()]

    def has_position(self, symbol):
        return symbol in self._positions

    def is_market_open(self):
        return True

    def submit_order(self, symbol, qty, side="buy", type="market", limit_price=None, stop_loss=None,
                     take_profit=None, time_in_force="day", ref_price=None, client_order_id=None):
        self.submit_calls += 1
        oid = f"o{self.submit_calls}"
        filled = self.submit_status == "filled"
        res = OrderResult(oid, symbol, qty, side, self.submit_status,
                          limit_price if filled else None, None, None,
                          client_order_id, qty if filled else 0.0)
        self._orders[oid] = res
        if client_order_id:
            self._orders[client_order_id] = res         # same object, reachable by either id
        if filled and self.creates_position and side == "buy":
            self._positions[symbol] = {"qty": qty, "px": limit_price}
        if self.submit_raises:                           # landed, but the caller never heard back
            raise RuntimeError("network timeout after landing")
        return res

    def get_order(self, order_id=None, client_order_id=None):
        return self._orders.get(order_id) or self._orders.get(client_order_id)

    def list_open_orders(self):
        return [o for o in self._orders.values() if o.status in ("new", "accepted", "partially_filled")]

    def close_position(self, symbol, ref_price=None):
        p = self._positions.pop(symbol, None)
        if not p:
            return None
        return OrderResult(f"c{symbol}", symbol, p["qty"], "sell", "filled", ref_price, None, None,
                           None, p["qty"])


class _LiveRec:
    """Recorder stub backed by a real Store (only the ledger + no-op logging are exercised)."""
    def __init__(self, store):
        self.store = store

    def log_order(self, *a, **k):
        pass

    def log_metric(self, *a, **k):
        pass

    def snapshot_equity(self, *a, **k):
        pass


def _signal(price=10.0):
    return EntrySignal(symbol="FOO", triggered=True, entry_price=price,
                       entry_time=dt.datetime(2024, 7, 1, 9, 45),
                       current_price=price, vwap_last=price, gap=0.05, reason="ok (gap-and-go)")


def _live_strat(tmp_path, broker, monkeypatch, sig=None):
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    cfg.data.cache_dir = str(tmp_path / "cache")
    store = Store(Path(cfg.reports.dir) / "live.db")
    store.start_run(kind="live", algorithm="paper")
    strat = TrendJoinLong(cfg, provider=object(), broker=broker, recorder=_LiveRec(store),
                          persist_state=True, reset=True)
    monkeypatch.setattr(strategy, "qualified_symbols", lambda cfg, provider=None: ["FOO"])
    monkeypatch.setattr(strategy, "load_qualified_scores", lambda cfg: {})
    monkeypatch.setattr(strategy, "load_qualified_ranks", lambda cfg: {})
    monkeypatch.setattr(strat, "evaluate_symbol", lambda symbol: (sig or _signal(), None))
    return strat, store


def test_entry_records_and_confirms_filled(tmp_path, monkeypatch):
    strat, store = _live_strat(tmp_path, FakeBroker(submit_status="filled"), monkeypatch)
    strat.run_once(verbose=False)
    rows = store.ledger_for_symbol("FOO")
    assert len(rows) == 1
    r = rows[0]
    assert r["side"] == "buy" and r["state"] == "FILLED" and r["terminal"] == 1
    assert r["client_order_id"] and r["broker_order_id"]
    assert r["intent"].startswith("entry:")


def test_no_double_send_while_order_open(tmp_path, monkeypatch):
    b = FakeBroker(submit_status="new", creates_position=False)   # unfilled -> stays WORKING
    strat, store = _live_strat(tmp_path, b, monkeypatch)
    strat.run_once(verbose=False)     # submits once, ledger WORKING
    strat.run_once(verbose=False)     # must NOT re-send the same symbol
    assert b.submit_calls == 1
    assert len(store.ledger_for_symbol("FOO")) == 1
    assert store.ledger_open()        # still working


def test_reconcile_moves_working_to_filled(tmp_path, monkeypatch):
    b = FakeBroker(submit_status="new", creates_position=False)
    strat, store = _live_strat(tmp_path, b, monkeypatch)
    strat.run_once(verbose=False)
    assert store.ledger_open()        # WORKING
    # the order fills at the broker between ticks:
    coid = store.ledger_for_symbol("FOO")[0]["client_order_id"]
    b._orders[coid].status = "filled"
    b._orders[coid].filled_qty = b._orders[coid].qty
    strat.reconcile_orders()
    r = store.ledger_for_symbol("FOO")[0]
    assert r["state"] == "FILLED" and r["terminal"] == 1
    assert not store.ledger_open()


def test_reconcile_records_confirmed_fill_as_order(tmp_path, monkeypatch):
    """An async live BUY that fills between ticks must be written to the orders table as a 'filled' order
    (not left as only a ledger update), so the chart shows a buy marker and it's not treated as an orphan."""
    from src.recorder import LIVE_DB, Recorder

    b = FakeBroker(submit_status="new", creates_position=False)
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    cfg.data.cache_dir = str(tmp_path / "cache")
    rec = Recorder(cfg, db_file=LIVE_DB)
    rec.reset(kind="live", algorithm="paper")
    strat = TrendJoinLong(cfg, provider=object(), broker=b, recorder=rec, persist_state=True, reset=True)
    monkeypatch.setattr(strategy, "qualified_symbols", lambda cfg, provider=None: ["FOO"])
    monkeypatch.setattr(strategy, "load_qualified_scores", lambda cfg: {})
    monkeypatch.setattr(strategy, "load_qualified_ranks", lambda cfg: {})
    monkeypatch.setattr(strat, "evaluate_symbol", lambda symbol: (_signal(), None))

    strat.run_once(verbose=False)                       # submits 'new' -> no filled order yet
    rid = rec.store.latest_run_id()
    assert not [o for o in rec.store.orders(rid) if o["status"] == "filled"]
    # the order fills at the broker between ticks:
    coid = rec.store.ledger_for_symbol("FOO")[0]["client_order_id"]
    b._orders[coid].status = "filled"
    b._orders[coid].filled_qty = b._orders[coid].qty
    strat.reconcile_orders()
    filled = [o for o in rec.store.orders(rid) if o["side"] == "buy" and o["status"] == "filled"]
    assert len(filled) == 1 and filled[0]["symbol"] == "FOO"


def test_cash_guard_never_overdraws_across_a_pass(tmp_path, monkeypatch):
    """Many triggers in ONE pass must not collectively commit more cash than the account holds. A live-style
    broker accepts orders but doesn't fill/debit cash (async), so without the cumulative cash guard the
    per-order check would let several buys each 'fit' yet overdraw. The guard subtracts still-pending buys."""
    b = FakeBroker(submit_status="new", creates_position=False)   # accepted but unfilled; cash stays 100k
    strat, store = _live_strat(tmp_path, b, monkeypatch)
    strat.cfg.sizing.mode = "cash_fraction"
    strat.cfg.sizing.cash_fraction = 1.0                          # first buy wants ~all cash -> a sharp test
    monkeypatch.setattr(strategy, "qualified_symbols", lambda cfg, provider=None: ["A", "B", "C"])

    def _ev(symbol):
        return EntrySignal(symbol=symbol, triggered=True, entry_price=100.0,
                           entry_time=dt.datetime(2024, 7, 1, 9, 45), current_price=100.0,
                           vwap_last=100.0, gap=0.05, reason="ok (gap-and-go)"), None
    monkeypatch.setattr(strat, "evaluate_symbol", _ev)

    strat.run_once(verbose=False)
    committed = sum(float(r["qty"]) * float(r["limit_price"])
                    for r in store.ledger_open() if r["side"] == "buy")
    assert committed <= 100_000 + 1e-6                            # never exceeds settled cash -> cash >= 0
    assert len([r for r in store.ledger_open() if r["side"] == "buy"]) == 1   # the rest are skipped


def test_exit_order_is_ledgered(tmp_path, monkeypatch):
    strat, store = _live_strat(tmp_path, FakeBroker(), monkeypatch)
    res = OrderResult("cFOO", "FOO", 10, "sell", "filled", 9.0, None, None, None, 10.0)
    strat._record_exit_order("FOO", 10, 9.0, "hard stop", res)
    sells = [r for r in store.ledger_for_symbol("FOO") if r["side"] == "sell"]
    assert len(sells) == 1
    assert sells[0]["intent"] == "exit:hard stop" and sells[0]["state"] == "FILLED"


def test_ambiguous_submit_is_adopted(tmp_path, monkeypatch):
    # Order lands at the broker but the submit call raises (timeout). The bot must adopt it via
    # get_order(client_order_id), not resubmit.
    b = FakeBroker(submit_status="filled", submit_raises=True)
    strat, store = _live_strat(tmp_path, b, monkeypatch)
    strat.run_once(verbose=False)
    assert b.submit_calls == 1
    r = store.ledger_for_symbol("FOO")[0]
    assert r["state"] == "FILLED" and r["terminal"] == 1
