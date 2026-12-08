"""Risk: position sizing + portfolio guards.

Sizing and the portfolio guards belong to the trading algorithm, so they live in ``strategy.yaml``'s
``sizing:`` block (overlaid onto ``cfg.sizing`` at load time). ``size_entry`` dispatches to the configured
sizer; ``can_open`` is the pre-trade portfolio gate (max positions / exposure / daily-loss breaker).
"""

from __future__ import annotations

import math


def size_fixed_cash_fraction(cash: float, price: float, cfg) -> int:
    """Whole shares for a fixed fraction of available cash, rounded UP.

    ``qty = ceil(sizing.cash_fraction · cash / price)`` — e.g. 40% of the leftover cash per signal. The
    caller enforces affordability (the cumulative cash guard), so a rounded-up order that can't fit is
    skipped."""
    if price <= 0 or cash <= 0:
        return 0
    return math.ceil(float(cfg.sizing.cash_fraction) * cash / price)


def size_even_slots(equity: float, cash: float, n_held: int, price: float, cfg) -> int:
    """Even-split-to-slots sizing: keep a ``sizing.cash_reserve_pct`` cash buffer and spread the rest
    evenly across the still-open position slots, so a full book is ~fully invested and each position is
    equal-weight (~1/max_positions of the deployable cash). Whole shares, rounded DOWN so the cost never
    exceeds available cash. Falls back to the fixed-fraction sizer if there's no position cap to split by."""
    if price <= 0 or equity <= 0 or cash <= 0:
        return 0
    slots = cfg.sizing.max_positions
    if not slots:                       # no cap -> "even split across slots" is undefined
        return size_fixed_cash_fraction(cash, price, cfg)
    reserve = float(getattr(cfg.sizing, "cash_reserve_pct", 0.0)) * equity
    deployable = max(0.0, cash - reserve)
    remaining = max(1, int(slots) - int(n_held))
    return max(int((deployable / remaining) / price), 0)


def size_rank_proportional(cash: float, rank, n_total, price: float) -> int:
    """Conviction sizing: invest ``(N - rank + 1)/N`` of the available cash, where ``rank`` is 1-based
    (1 = best) and ``N = n_total`` ranked names — so rank 1 deploys ~all remaining cash and rank N a ``1/N``
    sliver. Shares are FLOORED so the cost never exceeds ``cash``."""
    if price <= 0 or cash <= 0 or not n_total or rank is None or int(rank) < 1:
        return 0
    n_total = int(n_total)
    frac = (n_total - min(int(rank), n_total) + 1) / float(n_total)
    return max(int(frac * cash / price), 0)


def size_entry(equity: float, cash: float, n_held: int, price: float, cfg,
               rank=None, n_total=None) -> int:
    """Dispatch to the configured entry sizer (``sizing.mode``): ``rank_proportional`` sizes by the signal's
    rank; ``even_slots`` deploys idle cash across open slots; ``cash_fraction`` is the fixed-fraction sizer.
    ``rank``/``n_total`` are used only by ``rank_proportional``."""
    mode = str(getattr(cfg.sizing, "mode", "cash_fraction"))
    if mode == "rank_proportional":
        if rank is None or not n_total:      # no rank available -> fall back so a signal isn't lost
            return size_fixed_cash_fraction(cash, price, cfg)
        return size_rank_proportional(cash, rank, n_total, price)
    if mode == "even_slots":
        return size_even_slots(equity, cash, n_held, price, cfg)
    return size_fixed_cash_fraction(cash, price, cfg)


def can_open(equity: float, positions, cfg, day_start_equity: float | None = None):
    """Portfolio-level gate before opening a new position. Returns ``(ok, reason)``.

    ``sizing.max_positions: null`` means *no fixed cap* — the number of positions is adaptive, bounded only
    by available cash (each entry sizes to a fraction of the leftover cash and the caller's cash guard skips
    a name it can't afford). Set a finite integer to re-impose a cap."""
    max_pos = cfg.sizing.max_positions
    if max_pos is not None and len(positions) >= max_pos:
        return False, f"max_positions ({max_pos}) reached"

    gross = sum(p.market_value for p in positions)
    if gross >= cfg.sizing.max_exposure * equity:
        return False, "max_exposure reached"

    if day_start_equity and equity < day_start_equity * (1 - cfg.sizing.daily_loss_limit):
        return False, f"daily loss limit ({cfg.sizing.daily_loss_limit:.0%}) hit — halting new entries"

    return True, "ok"
