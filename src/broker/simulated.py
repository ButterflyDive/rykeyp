# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Offline, stateful paper broker.

Runs with zero external accounts — fills orders immediately at the supplied
reference/limit price and persists cash + positions to ``<cache_dir>/sim_account.json``
so state survives across ``once``/``run`` invocations. Intended for development and
for trying the full pipeline before wiring up Alpaca. Positions are marked at cost
(no live quotes), so equity here is an approximation.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from .base import Account, Broker, OrderResult, Position


class SimulatedBroker(Broker):
    def __init__(self, starting_equity: float = 100_000.0, state_path: str | Path = "data/sim_account.json",
                 persist: bool = True):
        # persist=False -> in-memory only (no disk writes); used by the backtest, which fills hundreds
        # of orders and starts from a clean account each run.
        self._persist = persist
        self._path = Path(state_path)
        if persist:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._state = self._load(starting_equity)
            if not self._path.exists():  # persist from first launch so net worth survives restarts
                self._save()
        else:
            self._state = {"cash": float(starting_equity), "positions": {}, "realized_pnl": 0.0, "orders": []}
        # Optional symbol->price marks so the book can be valued at market (like the real Alpaca
        # account) instead of at cost. Empty => fall back to avg entry price.
        self._marks: dict[str, float] = {}

    def mark_prices(self, prices: dict) -> None:
        """Update the marks used to value open positions (mark-to-market). Symbols not supplied keep
        their previous mark; a position with no mark is valued at its average entry price."""
        for sym, px in (prices or {}).items():
            if px is not None:
                self._marks[sym] = float(px)

    def _mark(self, symbol: str, avg_entry: float) -> float:
        return self._marks.get(symbol, avg_entry)

    # ----- persistence ---------------------------------------------------
    def _load(self, starting_equity: float) -> dict:
        if self._path.exists():
            try:
                return json.loads(self._path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"cash": float(starting_equity), "positions": {}, "realized_pnl": 0.0, "orders": []}

    def _save(self) -> None:
        if not self._persist:
            return
        self._path.write_text(json.dumps(self._state, indent=2), encoding="utf-8")

    # ----- broker API ----------------------------------------------------
    def get_account(self) -> Account:
        # Value the book at the current marks (mark-to-market) when available, else at cost.
        positions_value = sum(p["qty"] * self._mark(sym, p["avg_entry_price"])
                              for sym, p in self._state["positions"].items())
        cash = self._state["cash"]
        equity = cash + positions_value
        return Account(equity=equity, cash=cash, buying_power=cash)

    def get_positions(self) -> list[Position]:
        return [
            Position(symbol=sym, qty=p["qty"], avg_entry_price=p["avg_entry_price"],
                     current_price=self._mark(sym, p["avg_entry_price"]))
            for sym, p in self._state["positions"].items()
        ]

    def is_market_open(self) -> bool:
        # The simulator has no calendar; the engine guards market hours separately.
        return True

    def submit_order(self, symbol, qty, side="buy", type="market", limit_price=None,
                     stop_loss=None, take_profit=None, time_in_force="day",
                     ref_price=None, client_order_id=None) -> OrderResult:
        qty = float(qty)
        fill = limit_price if limit_price is not None else ref_price
        if fill is None:
            raise ValueError("SimulatedBroker needs limit_price or ref_price to fill")
        fill = float(fill)

        if side == "buy":
            cost = qty * fill
            if cost > self._state["cash"] + 1e-6:
                return self._record(symbol, qty, side, "rejected", None, stop_loss, take_profit,
                                    client_order_id)
            self._state["cash"] -= cost
            pos = self._state["positions"].get(symbol)
            if pos:  # average up
                total_qty = pos["qty"] + qty
                pos["avg_entry_price"] = (pos["qty"] * pos["avg_entry_price"] + cost) / total_qty
                pos["qty"] = total_qty
            else:
                self._state["positions"][symbol] = {
                    "qty": qty, "avg_entry_price": fill,
                    "stop_loss": stop_loss, "take_profit": take_profit,
                }
            # Mark the position at its fill price so it's valued correctly *now* — never at a stale mark
            # left over from a previous time this symbol was held (which would inflate net worth on a
            # re-buy until the next mark_prices). The real broker always returns a current price.
            self._marks[symbol] = fill
        else:  # sell / reduce
            self._reduce(symbol, qty, fill)

        return self._record(symbol, qty, side, "filled", fill, stop_loss, take_profit, client_order_id)

    def get_order(self, order_id=None, client_order_id=None) -> OrderResult | None:
        """Look an order up in the in-memory log. Sim fills instantly, so a found order is terminal."""
        for o in reversed(self._state["orders"]):
            if (order_id and o.get("id") == order_id) or \
               (client_order_id and o.get("client_order_id") == client_order_id):
                return OrderResult(o["id"], o["symbol"], o["qty"], o["side"], o["status"],
                                   o.get("fill"), o.get("stop_loss"), o.get("take_profit"),
                                   o.get("client_order_id"),
                                   o["qty"] if o["status"] == "filled" else 0.0)
        return None

    def list_open_orders(self) -> list[OrderResult]:
        return []   # the simulator fills or rejects immediately — nothing ever rests open

    def cancel_order(self, order_id: str) -> bool:
        return False   # nothing to cancel

    def close_position(self, symbol, ref_price=None) -> OrderResult | None:
        pos = self._state["positions"].get(symbol)
        if not pos:
            return None
        fill = float(ref_price) if ref_price is not None else pos["avg_entry_price"]
        qty = pos["qty"]
        self._reduce(symbol, qty, fill)
        return self._record(symbol, qty, "sell", "filled", fill, None, None)

    def update_stop(self, symbol: str, stop_loss: float) -> None:
        """Ratchet the recorded stop upward only (chandelier trail)."""
        pos = self._state["positions"].get(symbol)
        if pos:
            current = pos.get("stop_loss")
            pos["stop_loss"] = max(current, float(stop_loss)) if current is not None else float(stop_loss)
            self._save()

    # ----- helpers -------------------------------------------------------
    def _reduce(self, symbol, qty, fill) -> None:
        pos = self._state["positions"].get(symbol)
        if not pos:
            return
        qty = min(float(qty), pos["qty"])
        self._state["cash"] += qty * fill
        self._state["realized_pnl"] += qty * (fill - pos["avg_entry_price"])
        pos["qty"] -= qty
        if pos["qty"] <= 1e-9:
            self._state["positions"].pop(symbol, None)
            self._marks.pop(symbol, None)   # closed -> drop its mark so a re-buy starts fresh

    def _record(self, symbol, qty, side, status, fill, stop_loss, take_profit,
                client_order_id=None) -> OrderResult:
        oid = uuid.uuid4().hex[:12]
        self._state["orders"].append({
            "id": oid, "client_order_id": client_order_id, "symbol": symbol, "qty": qty, "side": side,
            "status": status, "fill": fill, "stop_loss": stop_loss, "take_profit": take_profit,
            "ts": time.time(),
        })
        # keep the order log bounded
        self._state["orders"] = self._state["orders"][-500:]
        self._save()
        return OrderResult(oid, symbol, qty, side, status, fill, stop_loss, take_profit,
                           client_order_id, qty if status == "filled" else 0.0)
