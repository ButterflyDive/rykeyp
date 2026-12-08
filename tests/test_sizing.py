# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Position sizing (no network)."""

from src.config import _wrap
from src.risk import size_entry, size_even_slots, size_fixed_cash_fraction


def cfg(mode="even_slots", reserve=0.10, cash_fraction=0.33, max_positions=4):
    return _wrap({"sizing": {"mode": mode, "cash_reserve_pct": reserve, "cash_fraction": cash_fraction,
                             "max_positions": max_positions}})


def test_even_slots_first_entry_is_deployable_over_slots():
    # equity 100k, cash 100k, 0 held, price 50, 4 slots, 10% reserve
    # deployable = 90k, /4 = 22.5k -> 450 sh
    assert size_even_slots(100_000, 100_000, 0, 50.0, cfg()) == 450


def test_even_slots_fills_to_about_90_percent():
    c = cfg()
    equity, cash, price = 100_000.0, 100_000.0, 50.0
    invested = 0.0
    for held in range(4):                       # simulate filling all 4 slots in one pass
        qty = size_even_slots(equity, cash, held, price, c)
        cost = qty * price
        invested += cost
        cash -= cost
    frac = invested / equity
    assert 0.88 <= frac <= 0.90                  # ~90% deployed, ~10% reserve left
    assert cash >= 0.10 * equity - 1e-6          # reserve preserved


def test_even_slots_never_overspends_cash():
    # tiny cash: floor rounding must keep cost <= cash
    c = cfg()
    qty = size_even_slots(100_000, 300.0, 3, 97.0, c)   # deployable=200k... but capped by real cash below
    # more direct: low cash so deployable is small
    qty2 = size_even_slots(1000, 1000, 0, 97.0, c)      # deployable=900, /4=225, /97 -> 2 sh (194 <= 900)
    assert qty2 * 97.0 <= 1000


def test_dispatch_cash_fraction_mode_uses_legacy():
    c = cfg(mode="cash_fraction", cash_fraction=0.5)
    # legacy: ceil(0.5 * cash / price); equity/n_held ignored
    assert size_entry(100_000, 100_000, 2, 50.0, c) == size_fixed_cash_fraction(100_000, 50.0, c)


def test_no_position_cap_falls_back_to_cash_fraction():
    c = cfg(max_positions=None, cash_fraction=0.25)
    assert size_even_slots(100_000, 100_000, 0, 50.0, c) == size_fixed_cash_fraction(100_000, 50.0, c)
