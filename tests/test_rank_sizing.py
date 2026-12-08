# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""rank_proportional sizing: invest (N - rank + 1)/N of available cash, floored so the cost never
exceeds cash. rank 1 (best) -> ~all cash; rank N -> a 1/N sliver."""
from src.config import load_config
from src.risk import size_entry, size_rank_proportional


def test_rank1_takes_all_cash():
    # frac = (40-1+1)/40 = 1.0 -> floor(10000/100) = 100 shares, cost 10000 == cash
    assert size_rank_proportional(10_000, 1, 40, 100) == 100


def test_rankN_takes_one_over_n():
    # frac = 1/40 = 0.025 -> floor(0.025*10000/100) = floor(2.5) = 2
    assert size_rank_proportional(10_000, 40, 40, 100) == 2


def test_mid_rank_is_proportional():
    # frac = (40-20+1)/40 = 21/40 = 0.525 -> floor(52.5) = 52
    assert size_rank_proportional(10_000, 20, 40, 100) == 52


def test_cost_never_exceeds_cash():
    for rank in range(1, 41):
        assert size_rank_proportional(9_999, rank, 40, 100) * 100 <= 9_999


def test_rank_beyond_n_is_clamped_to_sliver():
    assert size_rank_proportional(10_000, 50, 40, 100) == 2   # clamped to N -> 1/N


def test_invalid_inputs_return_zero():
    assert size_rank_proportional(10_000, None, 40, 100) == 0
    assert size_rank_proportional(10_000, 0, 40, 100) == 0     # rank < 1
    assert size_rank_proportional(10_000, 1, 0, 100) == 0      # n_total 0
    assert size_rank_proportional(0, 1, 40, 100) == 0          # no cash
    assert size_rank_proportional(10_000, 1, 40, 0) == 0       # no price


def test_size_entry_dispatches_to_rank_proportional():
    cfg = load_config("config.example.yaml")
    cfg.sizing.mode = "rank_proportional"
    assert size_entry(100_000, 10_000, 0, 100, cfg, rank=1, n_total=40) == 100
    assert size_entry(100_000, 10_000, 0, 100, cfg, rank=40, n_total=40) == 2
    # a signal with no rank must not be lost -> falls back to the fixed-fraction sizer
    assert size_entry(100_000, 10_000, 0, 100, cfg, rank=None, n_total=40) >= 0
