# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Broker abstraction.

A ``Broker`` is the execution venue. Two implementations ship:
:class:`~src.broker.simulated.SimulatedBroker` (offline, stateful paper account) and
:class:`~src.broker.alpaca_broker.AlpacaBroker` (real Alpaca paper account).

Orders are submitted as brackets: an entry plus a protective stop and optional
take-profit, so risk is defined at submission time.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class Account:
    equity: float
    cash: float
    buying_power: float


@dataclass
class Position:
    symbol: str
    qty: float
    avg_entry_price: float
    current_price: float = 0.0

    @property
    def market_value(self) -> float:
        price = self.current_price or self.avg_entry_price
        return self.qty * price


@dataclass
class OrderResult:
    id: str
    symbol: str
    qty: float
    side: str
    status: str
    filled_avg_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    client_order_id: str | None = None   # bot-generated idempotency key (see order lifecycle design)
    filled_qty: float = 0.0


class Broker(ABC):
    @abstractmethod
    def get_account(self) -> Account: ...

    @abstractmethod
    def get_positions(self) -> list[Position]: ...

    @abstractmethod
    def is_market_open(self) -> bool: ...

    @abstractmethod
    def submit_order(
        self,
        symbol: str,
        qty: float,
        side: str = "buy",
        type: str = "market",
        limit_price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        time_in_force: str = "day",
        ref_price: float | None = None,
        client_order_id: str | None = None,
    ) -> OrderResult: ...

    @abstractmethod
    def close_position(self, symbol: str, ref_price: float | None = None) -> OrderResult | None: ...

    # Convenience shared by all implementations.
    def get_position(self, symbol: str) -> Position | None:
        for pos in self.get_positions():
            if pos.symbol == symbol:
                return pos
        return None

    def has_position(self, symbol: str) -> bool:
        return self.get_position(symbol) is not None

    # ----- order lifecycle (real brokers override; defaults are safe no-ops) -----
    def get_order(self, order_id: str | None = None,
                  client_order_id: str | None = None) -> OrderResult | None:
        """Fetch one order's current status by broker id or client_order_id. Default: unknown (None)."""
        return None

    def list_open_orders(self) -> list[OrderResult]:
        """Non-terminal orders resting at the broker. Default: none."""
        return []

    def cancel_order(self, order_id: str) -> bool:
        """Cancel an order by broker id. Default: no-op (nothing to cancel)."""
        return False
