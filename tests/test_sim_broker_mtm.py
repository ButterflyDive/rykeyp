"""SimulatedBroker mark-to-market (no network).

The simulated broker must value the open book at the latest marks — like the real Alpaca account —
so the live code's `snapshot_equity` produces a correct net-worth curve in test mode. Without a mark,
a position falls back to its average entry price (cost).
"""

from src.broker.simulated import SimulatedBroker


def broker():
    return SimulatedBroker(starting_equity=100_000.0, persist=False)


def test_cost_marked_until_priced():
    b = broker()
    b.submit_order("AAA", 10, side="buy", ref_price=100.0)   # spend 1000, cash 99000
    acct = b.get_account()
    assert acct.cash == 100_000.0 - 1000.0
    # no mark yet -> valued at cost -> equity unchanged from start
    assert acct.equity == 100_000.0
    assert b.get_positions()[0].current_price == 100.0


def test_mark_to_market_moves_equity():
    b = broker()
    b.submit_order("AAA", 10, side="buy", ref_price=100.0)
    b.mark_prices({"AAA": 130.0})                            # +30/share on 10 shares = +300
    acct = b.get_account()
    pos = b.get_positions()[0]
    assert pos.current_price == 130.0
    assert pos.market_value == 10 * 130.0
    assert acct.equity == 100_000.0 + 300.0                  # cash 99000 + 1300 mkt value
    # a drop below entry is reflected too
    b.mark_prices({"AAA": 80.0})
    assert b.get_account().equity == 100_000.0 - 200.0


def test_rebuy_uses_fill_not_stale_mark():
    """A symbol sold then re-bought must be valued at the NEW fill, never the stale mark from when it
    was last held (the bug that doubled net worth on a re-buy)."""
    b = broker()
    b.submit_order("AAA", 10, side="buy", ref_price=100.0)
    b.mark_prices({"AAA": 130.0})            # held high, marked at 130
    b.close_position("AAA", ref_price=130.0)  # sell it all
    assert b.get_positions() == []
    # months later it's cheap and re-bought at 50 — must value at 50, not the stale 130
    b.submit_order("AAA", 20, side="buy", ref_price=50.0)
    pos = b.get_positions()[0]
    assert pos.current_price == 50.0 and pos.market_value == 20 * 50.0
    # equity = remaining cash + 20*50 (no phantom 130 mark)
    acct = b.get_account()
    assert acct.equity == acct.cash + 20 * 50.0


def test_unknown_symbol_keeps_cost():
    b = broker()
    b.submit_order("AAA", 5, side="buy", ref_price=50.0)
    b.submit_order("BBB", 4, side="buy", ref_price=25.0)
    b.mark_prices({"AAA": 60.0})                             # only AAA priced
    marks = {p.symbol: p.current_price for p in b.get_positions()}
    assert marks["AAA"] == 60.0
    assert marks["BBB"] == 25.0                              # falls back to cost
