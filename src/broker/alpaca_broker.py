# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Alpaca paper-trading broker (the real autonomous execution path).

Talks to the Alpaca **Trading REST API** directly using only the Python standard
library (``urllib``) — so it needs **no third-party SDK** (`alpaca-py`) and runs on
any Python. Submits bracket orders (entry + stop-loss + optional take-profit).

Auth uses the documented headers ``APCA-API-KEY-ID`` / ``APCA-API-SECRET-KEY``
against the paper endpoint ``https://paper-api.alpaca.markets``.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .base import Account, Broker, OrderResult, Position

PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"


class AlpacaError(RuntimeError):
    """Raised on auth/network/API failures with an actionable message."""


class AlpacaBroker(Broker):
    def __init__(self, key: str, secret: str, paper: bool = True, base_url: str | None = None):
        self.paper = bool(paper)
        self._base = self._resolve_base(self.paper, base_url)
        self._headers = {
            "APCA-API-KEY-ID": key,
            "APCA-API-SECRET-KEY": secret,
            "Content-Type": "application/json",
        }
        if not self.paper:
            line = "=" * 60
            print(f"\n{line}\n*** ALPACA LIVE — REAL CASH — orders execute with real money ***"
                  f"\n*** endpoint: {self._base}\n{line}\n")

    @staticmethod
    def _resolve_base(paper: bool, base_url: str | None) -> str:
        """The ``paper`` flag is authoritative for the endpoint. A ``base_url`` that merely pins one of the
        two standard URLs is ignored (kills the silent-override footgun); only a genuinely *custom* host
        (e.g. a local mock server) overrides the flag."""
        default = PAPER_URL if paper else LIVE_URL
        if base_url:
            b = base_url.rstrip("/")
            if b not in (PAPER_URL, LIVE_URL):
                return b
        return default

    def _request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self._base + path, data=data, headers=self._headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            if exc.code in (401, 403):
                mode = "paper" if self.paper else "LIVE"
                raise AlpacaError(
                    f"Alpaca auth failed (HTTP {exc.code}). Check the {mode} API key/secret match the "
                    f"endpoint {self._base} (paper keys start PK…, live keys AK…). Server said: {detail}"
                ) from exc
            raise AlpacaError(f"Alpaca {method} {path} -> HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise AlpacaError(f"Alpaca request failed (network): {exc.reason}") from exc

    def get_account(self) -> Account:
        a = self._request("GET", "/v2/account")
        return Account(equity=float(a["equity"]), cash=float(a["cash"]),
                       buying_power=float(a["buying_power"]))

    def get_positions(self) -> list[Position]:
        rows = self._request("GET", "/v2/positions")
        return [
            Position(symbol=p["symbol"], qty=float(p["qty"]),
                     avg_entry_price=float(p["avg_entry_price"]),
                     current_price=float(p.get("current_price") or 0.0))
            for p in rows
        ]

    def is_market_open(self) -> bool:
        return bool(self._request("GET", "/v2/clock").get("is_open", False))

    @staticmethod
    def _order_result(o: dict) -> OrderResult:
        """Map an Alpaca order JSON object to an OrderResult (the shared shape for submit/get/list)."""
        filled_px = float(o["filled_avg_price"]) if o.get("filled_avg_price") else None
        return OrderResult(
            id=str(o.get("id", "")), symbol=o.get("symbol", ""),
            qty=float(o.get("qty") or 0), side=o.get("side", ""),
            status=str(o.get("status", "")), filled_avg_price=filled_px,
            client_order_id=o.get("client_order_id"),
            filled_qty=float(o.get("filled_qty") or 0),
        )

    def submit_order(self, symbol, qty, side="buy", type="market", limit_price=None,
                     stop_loss=None, take_profit=None, time_in_force="day",
                     ref_price=None, client_order_id=None) -> OrderResult:
        body: dict = {
            "symbol": symbol,
            "qty": str(qty),
            "side": side,
            "type": "limit" if (type == "limit" and limit_price is not None) else "market",
            "time_in_force": "day" if time_in_force == "day" else "gtc",
        }
        if body["type"] == "limit":
            body["limit_price"] = round(float(limit_price), 2)
        if client_order_id:
            body["client_order_id"] = client_order_id   # idempotency key (see order lifecycle design)

        # Optional protective legs -> bracket (both) or OTO (stop only). The bot-authoritative model
        # normally omits these (it fires exits itself), but the capability stays for flexibility.
        if stop_loss is not None and take_profit is not None:
            body["order_class"] = "bracket"
            body["stop_loss"] = {"stop_price": round(float(stop_loss), 2)}
            body["take_profit"] = {"limit_price": round(float(take_profit), 2)}
        elif stop_loss is not None:
            body["order_class"] = "oto"
            body["stop_loss"] = {"stop_price": round(float(stop_loss), 2)}

        try:
            o = self._request("POST", "/v2/orders", body)
        except AlpacaError as exc:
            print(f"[alpaca] submit_order({symbol}) failed: {exc}")
            return OrderResult("", symbol, float(qty), side, "rejected", None,
                               stop_loss, take_profit, client_order_id)

        res = self._order_result(o)
        res.stop_loss, res.take_profit = stop_loss, take_profit
        return res

    def get_order(self, order_id=None, client_order_id=None) -> OrderResult | None:
        try:
            if order_id:
                o = self._request("GET", f"/v2/orders/{order_id}")
            elif client_order_id:
                o = self._request("GET", f"/v2/orders:by_client_order_id?client_order_id={client_order_id}")
            else:
                return None
        except AlpacaError:
            return None   # 404 / transient -> "couldn't confirm"; the reconciler retries next tick
        return self._order_result(o) if o else None

    def list_open_orders(self) -> list[OrderResult]:
        try:
            rows = self._request("GET", "/v2/orders?status=open&limit=500&nested=false")
        except AlpacaError:
            return []
        return [self._order_result(o) for o in (rows or [])]

    def cancel_order(self, order_id: str) -> bool:
        try:
            self._request("DELETE", f"/v2/orders/{order_id}")
            return True
        except AlpacaError:
            return False

    def close_position(self, symbol, ref_price=None) -> OrderResult | None:
        try:
            o = self._request("DELETE", f"/v2/positions/{symbol}")
        except AlpacaError as exc:
            print(f"[alpaca] close_position({symbol}) failed: {exc}")
            return None
        return OrderResult(str(o.get("id", "")), symbol, float(o.get("qty", 0) or 0),
                           "sell", str(o.get("status", "")))

    def update_stop(self, symbol: str, stop_loss: float) -> None:
        # Alpaca holds the bracket stop server-side; trailing it means cancelling and
        # re-submitting the stop leg. Left as a no-op so the engine's call is harmless.
        pass
