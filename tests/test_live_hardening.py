# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Regression tests for the paper->live hardening (PAPER-TO-LIVE.md §2).

Each test pins one of the five live-path gaps that were closed:
  P0  server-side bracket stop attached on entry
  P0  daily-loss circuit breaker enforced when the engine feeds day-start equity
  P1  fill confirmation — an unfilled order seeds no phantom position/state
  P1  exit state persists across a restart (soft-exit timer / entry_date survive)

Backtest parity (the changes don't alter the simulated run) is covered separately by
test_exit_parity.py + the --server backtest; these focus on the new live behavior.
"""

import datetime as dt

from src.broker.base import Account, OrderResult
from src.broker.simulated import SimulatedBroker
from src.config import load_config
from src.risk import can_open
from src.signals.entry import EntrySignal
from src import strategy
from src.strategy import TrendJoinLong


def _cfg(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    cfg.data.cache_dir = str(tmp_path / "cache")
    return cfg


class _RecStub:
    """No-op recorder; run_once only logs through it."""
    class _Store:
        def orders(self, *a, **k):
            return []
    store = _Store()

    def log_order(self, *a, **k):
        pass

    def log_metric(self, *a, **k):
        pass

    def snapshot_equity(self, *a, **k):
        pass


def _signal(price=10.0):
    return EntrySignal(symbol="FOO", triggered=True, entry_price=price,
                       entry_time=dt.datetime(2024, 7, 1, 9, 45),
                       current_price=price, vwap_last=price, gap=0.05,
                       reason="ok (gap-and-go)")


def _wire_one_signal(monkeypatch, sig):
    """Make run_once evaluate exactly one triggered symbol (FOO)."""
    monkeypatch.setattr(strategy, "qualified_symbols", lambda cfg, provider=None: ["FOO"])
    monkeypatch.setattr(strategy, "load_qualified_scores", lambda cfg: {})
    monkeypatch.setattr(strategy, "load_qualified_ranks", lambda cfg: {})


# --- bot-authoritative: entry has NO server-side stop -----------------------
def test_entry_has_no_server_side_stop(tmp_path, monkeypatch):
    """The bot owns every exit: entry is a plain buy with no server-side stop leg. (The hard stop
    fires from manage_positions each tick instead — covered by the exit-parity tests.)"""
    cfg = _cfg(tmp_path)
    sig = _signal(10.0)
    broker = SimulatedBroker(100_000.0, persist=False)   # in-memory, isolated (no shared sim_account.json)
    strat = TrendJoinLong(cfg, provider=object(), broker=broker, recorder=_RecStub())
    _wire_one_signal(monkeypatch, sig)
    monkeypatch.setattr(strat, "evaluate_symbol", lambda symbol: (sig, None))

    strat.run_once(verbose=False)

    pos = broker._state["positions"]["FOO"]
    assert pos["stop_loss"] is None           # no server-side protective leg
    assert broker.has_position("FOO")         # position was opened


# --- P0: daily-loss circuit breaker -----------------------------------------
def test_daily_loss_limit_blocks_when_down(tmp_path):
    cfg = _cfg(tmp_path)
    limit = cfg.sizing.daily_loss_limit
    start = 100_000.0
    down = start * (1 - limit) - 1     # just past the limit
    ok, reason = can_open(down, [], cfg, day_start_equity=start)
    assert not ok and "daily loss" in reason.lower()
    # Flat day is unaffected, and without a day anchor the branch is inert (backtest behavior).
    assert can_open(start * (1 - limit / 2), [], cfg, day_start_equity=start)[0]
    assert can_open(down, [], cfg)[0]


# --- P1: fill confirmation (no phantom position) ----------------------------
class _UnfilledBroker:
    def __init__(self):
        self._acct = Account(100_000.0, 100_000.0, 100_000.0)

    def get_account(self):
        return self._acct

    def get_positions(self):
        return []

    def has_position(self, symbol):
        return False

    def is_market_open(self):
        return True

    def submit_order(self, symbol, qty, side="buy", type="market", limit_price=None,
                     stop_loss=None, take_profit=None, time_in_force="day", ref_price=None):
        return OrderResult("id1", symbol, qty, side, "new", None, stop_loss, take_profit)

    def close_position(self, symbol, ref_price=None):
        return None


def test_unfilled_order_seeds_no_state(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    sig = _signal(10.0)
    strat = TrendJoinLong(cfg, provider=object(), broker=_UnfilledBroker(), recorder=_RecStub())
    _wire_one_signal(monkeypatch, sig)
    monkeypatch.setattr(strat, "evaluate_symbol", lambda symbol: (sig, None))

    actions = strat.run_once(verbose=False)

    assert "FOO" not in strat._state                       # no phantom exit tracking
    assert any(a["symbol"] == "FOO" and a["status"] == "new" for a in actions)


# --- P1: exit state persists across a restart -------------------------------
def test_exit_state_persists_across_restart(tmp_path):
    cfg = _cfg(tmp_path)
    entry_date = dt.date(2024, 7, 1)
    s1 = TrendJoinLong(cfg, provider=object(), broker=_UnfilledBroker(), recorder=_RecStub(),
                       persist_state=True, reset=True)
    s1._state["FOO"] = {"entry": 10.0, "entry_name": "gap_and_go", "entry_date": entry_date,
                        "peak": 12.0, "armed": True, "local_max": 12.0, "soft_start_day": 3}
    s1._save_state()

    # Fresh process (resume, not reset) reloads the timers + entry_date.
    s2 = TrendJoinLong(cfg, provider=object(), broker=_UnfilledBroker(), recorder=_RecStub(),
                       persist_state=True, reset=False)
    assert s2._state["FOO"]["entry_date"] == entry_date
    assert s2._state["FOO"]["soft_start_day"] == 3
    assert s2._state["FOO"]["local_max"] == 12.0

    # A --reset start ignores (and clears) the persisted file.
    s3 = TrendJoinLong(cfg, provider=object(), broker=_UnfilledBroker(), recorder=_RecStub(),
                       persist_state=True, reset=True)
    assert s3._state == {}
