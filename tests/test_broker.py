"""Order-lifecycle tests for the SimulatedBroker — the entry/exit accounting the
live path relies on (qty, cash, equity, realized P&L, stop ratchet)."""

import pytest

from src.broker.simulated import SimulatedBroker


def _broker(tmp_path):
    return SimulatedBroker(starting_equity=100_000, state_path=tmp_path / "sim.json")


def test_buy_creates_position_and_debits_cash(tmp_path):
    b = _broker(tmp_path)
    res = b.submit_order("AAPL", 100, side="buy", type="limit", limit_price=50,
                         ref_price=50, stop_loss=45, take_profit=60)
    assert res.status == "filled"
    pos = b.get_position("AAPL")
    assert pos.qty == 100 and pos.avg_entry_price == 50

    acct = b.get_account()
    assert acct.cash == pytest.approx(100_000 - 100 * 50)  # 95,000 spent
    assert acct.equity == pytest.approx(100_000)           # cash + position at cost


def test_close_realizes_pnl(tmp_path):
    b = _broker(tmp_path)
    b.submit_order("AAPL", 100, side="buy", type="limit", limit_price=50, ref_price=50)
    res = b.close_position("AAPL", ref_price=60)

    assert res.status == "filled"
    assert b.get_position("AAPL") is None
    acct = b.get_account()
    assert acct.cash == pytest.approx(101_000)    # 95,000 + 100*60
    assert acct.equity == pytest.approx(101_000)  # +$1,000 realized


def test_rejects_order_over_cash(tmp_path):
    b = _broker(tmp_path)
    res = b.submit_order("AAPL", 10_000, side="buy", type="limit",
                         limit_price=50, ref_price=50)  # $500k > $100k cash
    assert res.status == "rejected"
    assert b.get_position("AAPL") is None
    assert b.get_account().cash == pytest.approx(100_000)


def test_update_stop_ratchets_up_only(tmp_path):
    b = _broker(tmp_path)
    b.submit_order("AAPL", 10, side="buy", type="limit", limit_price=50,
                   ref_price=50, stop_loss=45)
    b.update_stop("AAPL", 48)
    assert b._state["positions"]["AAPL"]["stop_loss"] == 48
    b.update_stop("AAPL", 46)  # lower -> ignored
    assert b._state["positions"]["AAPL"]["stop_loss"] == 48


def test_state_persists_across_restart(tmp_path):
    path = tmp_path / "sim.json"
    b1 = SimulatedBroker(starting_equity=100_000, state_path=path)
    assert path.exists()  # persisted on creation, not just after a trade
    b1.submit_order("AAPL", 10, side="buy", type="limit", limit_price=50, ref_price=50)

    # "restart": a fresh broker on the same path reloads the persisted state
    b2 = SimulatedBroker(starting_equity=999, state_path=path)  # starting_equity ignored once the file exists
    assert b2.get_position("AAPL").qty == 10
    assert b2.get_account().cash == pytest.approx(100_000 - 10 * 50)
