# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Orphan-position safety net: a held position the machine has no record of opening still gets its
hard_stop / take_profit honored from the broker's OWN bought price + current mark, even when intraday
bars are unavailable. Recorded positions keep the existing bar-based mechanism untouched.
"""
from src.broker.base import Account, OrderResult, Position
from src.config import load_config
from src.strategy import TrendJoinLong


class _Prov:
    """A data provider that can't serve bars (delisted / feed gap / network) — raises on every call."""
    def intraday_bars(self, symbol, bar_minutes=5, **k):
        raise RuntimeError(f"feed cannot serve {symbol}")


class _Broker:
    def __init__(self, positions):
        # positions: {symbol: (qty, avg_entry_price, current_price)}
        self._pos = dict(positions)
        self.closed = []

    def get_account(self):
        return Account(100_000.0, 50_000.0, 100_000.0)

    def get_positions(self):
        return [Position(s, q, e, c) for s, (q, e, c) in self._pos.items()]

    def has_position(self, symbol):
        return symbol in self._pos

    def is_market_open(self):
        return True

    def submit_order(self, *a, **k):
        raise NotImplementedError

    def close_position(self, symbol, ref_price=None):
        q, e, c = self._pos.pop(symbol)
        self.closed.append(symbol)
        return OrderResult(f"c{symbol}", symbol, q, "sell", "filled", ref_price)


class _Rec:
    """Recorder stub with a controllable order log (its own `store`)."""
    def __init__(self, orders):
        self._orders = orders
        self.store = self
        self.logged = []

    def orders(self, run_id=None):
        return self._orders

    def log_order(self, *a, **k):
        self.logged.append((a, k))

    def log_metric(self, *a, **k):
        pass

    def snapshot_equity(self, *a, **k):
        pass


def _strat(orders, positions, tmp_path):
    cfg = load_config("config.example.yaml")           # hard_stop_pct 0.80, take_profit_pct 0.40
    cfg.reports.dir = str(tmp_path / "reports")
    broker = _Broker(positions)
    strat = TrendJoinLong(cfg, provider=_Prov(), broker=broker, recorder=_Rec(orders))
    return strat, broker


def test_orphan_at_stop_is_sold(tmp_path):
    # No buy record for ZZZ -> orphan; current 50 vs entry 100 (-50%) -> hard stop fires from broker price.
    strat, broker = _strat(orders=[], positions={"ZZZ": (10, 100.0, 50.0)}, tmp_path=tmp_path)
    strat.manage_positions(verbose=False)
    assert "ZZZ" in broker.closed


def test_orphan_at_target_is_sold(tmp_path):
    # Orphan; current 150 vs entry 100 (+50%) -> take profit fires from broker price.
    strat, broker = _strat(orders=[], positions={"ZZZ": (10, 100.0, 150.0)}, tmp_path=tmp_path)
    strat.manage_positions(verbose=False)
    assert "ZZZ" in broker.closed


def test_orphan_not_at_exit_is_held(tmp_path):
    # Orphan but flat (current == entry) -> neither stop nor target -> held.
    strat, broker = _strat(orders=[], positions={"ZZZ": (10, 100.0, 100.0)}, tmp_path=tmp_path)
    strat.manage_positions(verbose=False)
    assert "ZZZ" not in broker.closed


def test_recorded_position_is_untouched(tmp_path):
    # ZZZ HAS a machine buy record -> the orphan net does NOT apply; the bar-based mechanism (which failed
    # to fetch data here) leaves it alone, exactly as before. So a data blip can't force-close a tracked name.
    orders = [{"symbol": "ZZZ", "side": "buy", "status": "filled"}]
    strat, broker = _strat(orders=orders, positions={"ZZZ": (10, 100.0, 50.0)}, tmp_path=tmp_path)
    strat.manage_positions(verbose=False)
    assert "ZZZ" not in broker.closed


def test_skipped_buy_does_not_count_as_record(tmp_path):
    # A 'skipped' buy (signal logged, never filled) is NOT a real record -> the position is still an orphan.
    orders = [{"symbol": "ZZZ", "side": "buy", "status": "skipped"}]
    strat, broker = _strat(orders=orders, positions={"ZZZ": (10, 100.0, 50.0)}, tmp_path=tmp_path)
    strat.manage_positions(verbose=False)
    assert "ZZZ" in broker.closed
