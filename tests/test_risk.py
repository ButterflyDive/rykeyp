# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Risk: fixed-fraction sizing + the portfolio guards (`can_open`)."""

from src.broker.base import Position
from src.config import load_config
from src.risk import can_open, size_fixed_cash_fraction


def _cfg():
    return load_config("config.example.yaml")  # sizing from strategy.yaml: cash_fraction 0.40, no cap


def test_size_fixed_cash_fraction_rounds_up():
    cfg = _cfg()
    assert size_fixed_cash_fraction(10_000, 30, cfg) == 134  # ceil(0.40 * 10000 / 30) = ceil(133.3) = 134
    assert size_fixed_cash_fraction(10_000, 0, cfg) == 0     # bad price
    assert size_fixed_cash_fraction(0, 30, cfg) == 0         # no cash


def test_can_open_max_positions():
    cfg = _cfg()
    cfg.sizing.max_positions = 2
    pos = [Position("A", 1, 10, 10), Position("B", 1, 10, 10)]
    ok, reason = can_open(100_000, pos, cfg)
    assert not ok and "max_positions" in reason
    assert can_open(100_000, pos[:1], cfg)[0]               # one slot free -> allowed


def test_can_open_no_cap_when_max_positions_none():
    cfg = _cfg()
    assert cfg.sizing.max_positions is None                   # default: adaptive, no fixed cap
    # many tiny positions (well under max_exposure) -> never blocked on a position count
    pos = [Position(f"S{i}", 1, 10, 10) for i in range(50)]
    ok, reason = can_open(100_000, pos, cfg)
    assert ok, reason


def test_can_open_max_exposure():
    cfg = _cfg()
    cfg.sizing.max_positions = 100
    cfg.sizing.max_exposure = 1.0
    pos = [Position("A", 1000, 100, 100)]                   # market value 100_000 == equity -> at the cap
    ok, reason = can_open(100_000, pos, cfg)
    assert not ok and "exposure" in reason


def test_can_open_daily_loss_limit():
    cfg = _cfg()
    cfg.sizing.max_positions = 100
    cfg.sizing.daily_loss_limit = 0.03
    ok, reason = can_open(96_000, [], cfg, day_start_equity=100_000)   # -4% < -3% limit
    assert not ok and "daily loss" in reason.lower()
    assert can_open(98_000, [], cfg, day_start_equity=100_000)[0]      # only -2% -> still allowed
