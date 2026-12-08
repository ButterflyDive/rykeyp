"""Execution: broker abstraction + simulated / Alpaca implementations."""

from __future__ import annotations

from .base import Account, Broker, OrderResult, Position


def make_broker(cfg) -> Broker:
    """Build the configured broker. Falls back to the simulator if Alpaca keys
    are missing so the pipeline always runs."""
    if cfg.execution.broker == "alpaca":
        from ..config import alpaca_creds, alpaca_keys_present

        if not alpaca_keys_present(cfg):
            print("[broker] Alpaca selected but no real keys in config — using simulator.")
        else:
            from .alpaca_broker import AlpacaBroker

            a = cfg.execution.alpaca
            key, secret = alpaca_creds(cfg)
            return AlpacaBroker(key, secret, paper=bool(cfg.execution.paper),
                                base_url=a.get("base_url"))

    from .simulated import SimulatedBroker

    return SimulatedBroker(
        starting_equity=float(cfg.execution.starting_equity),
        state_path=f"{cfg.data.cache_dir}/sim_account.json",
    )


__all__ = ["Account", "Broker", "OrderResult", "Position", "make_broker"]
