# free signals: https://194-242-56-10.sslip.io/m/gh
"""Manual sell (the dashboard 'Sell' button) — `_sell_position` liquidates a position, recovers cash,
and records a `closed` order to live.db. Uses the offline SimulatedBroker (no network, no real orders)."""

from src.broker import make_broker
from src.config import load_config
from src.dashboard import _sell_position
from src.recorder import LIVE_DB, Recorder


def _cfg(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.execution.broker = "simulated"
    cfg.data.cache_dir = str(tmp_path / "cache")
    cfg.reports.dir = str(tmp_path / "reports")
    return cfg


def test_manual_sell_liquidates_and_records(tmp_path):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg, db_file=LIVE_DB)
    rec.reset(kind="live", algorithm="paper")        # a live run to record the sell into

    broker = make_broker(cfg)                          # SimulatedBroker persists to cache_dir/sim_account.json
    broker.submit_order("AAA", 100, side="buy", type="limit", limit_price=10.0, ref_price=10.0)
    assert broker.get_position("AAA") is not None
    cash_after_buy = make_broker(cfg).get_account().cash

    res = _sell_position(cfg, "AAA", db_file=LIVE_DB)
    assert res["ok"] and res["symbol"] == "AAA" and res["qty"] == 100

    b2 = make_broker(cfg)
    assert b2.get_position("AAA") is None                       # position closed
    assert b2.get_account().cash > cash_after_buy               # cash recovered

    orders = rec.store.orders(rec.store.latest_run_id())
    sells = [o for o in orders
             if o["symbol"] == "AAA" and o["side"] == "sell" and o["status"] == "closed"]
    assert len(sells) == 1 and sells[0]["reason"] == "manual sell"


def test_manual_sell_no_position(tmp_path):
    cfg = _cfg(tmp_path)
    Recorder(cfg, db_file=LIVE_DB).reset(kind="live", algorithm="paper")
    res = _sell_position(cfg, "NOPE", db_file=LIVE_DB)
    assert res["ok"] is False and "no open position" in res["error"]
