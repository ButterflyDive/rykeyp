# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""`build_chart` turns provider bars + the recorded order log into the dashboard's per-stock chart
payload. Charts are built end-of-run (backtest) or on demand at `/chart` (live); a fake provider stands in
for either. Also checks `chart_payload` builds on demand when nothing is stored, and caches recorded runs.
"""

import datetime as dt
import types

import pandas as pd

from src import dashboard
from src.chart_recorder import build_chart, build_chart_series
from src.config import load_config
from src.recorder import LIVE_DB, Recorder
from src.store import Store


def _cfg(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    return cfg


def _session(closes, times, day="2024-03-04"):
    idx = pd.DatetimeIndex([pd.Timestamp(f"{day} {t}", tz="America/New_York") for t in times])
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame({"open": c.values, "high": c.values + 0.5, "low": c.values - 0.5,
                         "close": c.values, "volume": [100000] * len(closes)}, index=idx)


class _FakeProvider:
    def __init__(self, frame):
        self._df = frame

    def intraday_history(self, sym, start, end):
        return self._df


def _run(tmp_path, kind="live", db_file=None):
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg, db_file=db_file) if db_file else Recorder(cfg)
    rec.reset(kind=kind, algorithm="paper")
    return cfg, rec, rec.store.run_id


def _cfg_strategy(tmp_path):
    cfg = load_config("config.yaml")   # has strategy.yaml -> gap_and_go exits (intraday_gain/take_profit/soft_exit + hard_stop)
    cfg.reports.dir = str(tmp_path / "reports")
    return cfg


# --- build_chart ------------------------------------------------------------
def test_build_chart_bars_and_vwap(tmp_path):
    cfg, rec, rid = _run(tmp_path)
    prov = _FakeProvider(_session([100, 101, 102, 103], ["09:30", "09:35", "09:40", "09:45"]))
    p = build_chart(cfg, rec.store, rid, "AAPL", prov, dt.date(2024, 3, 4), dt.date(2024, 3, 4))
    assert p and len(p["bars"]) == 4 and p["overlays"].get("VWAP")


def test_build_chart_series_groupby_covers_every_session(tmp_path):
    """The groupby build must chart every session date's regular-hours bars (one entry per day)."""
    cfg = _cfg(tmp_path)
    frame = pd.concat([_session([100, 101, 102], ["09:30", "09:35", "15:55"], d)
                       for d in ("2024-03-04", "2024-03-05", "2024-03-06")])
    ser = build_chart_series(cfg, _FakeProvider(frame), "AAPL", dt.date(2024, 3, 4), dt.date(2024, 3, 6))
    bars, vwap, sessions, first_bar = ser
    assert len(sessions) == 3 and len(first_bar) == 3      # one per session date
    assert len(bars) == len(frame) and len(vwap) == len(frame)


def test_markers_status_and_real_time(tmp_path):
    from src.charts import lwc_time
    cfg, rec, rid = _run(tmp_path)
    rec.log_order("AAPL", "buy", 10, 102.0, "filled", ts="2024-03-04T09:40:00")     # 3rd bar
    rec.log_order("AAPL", "buy", 10, 102.0, "skipped", reason="cap", ts="2024-03-04")  # day-only stamp
    prov = _FakeProvider(_session([100, 101, 102, 103], ["09:30", "09:35", "09:40", "09:45"]))
    p = build_chart(cfg, rec.store, rid, "AAPL", prov, dt.date(2024, 3, 4), dt.date(2024, 3, 4))
    by = {m["status"]: m for m in p["markers"]}
    assert set(by) == {"filled", "skipped"}
    assert by["filled"]["time"] == lwc_time(pd.Timestamp("2024-03-04 09:40", tz="America/New_York"))
    assert by["filled"]["time"] == p["bars"][2]["time"]     # placed at its real time
    assert by["skipped"]["time"] == p["bars"][0]["time"]    # day-only stamp -> session open


# --- paper-live marker timezone regression ----------------------------------
def test_recorder_stamp_uses_market_timezone(tmp_path):
    """`_stamp()` (the default ts for live orders) must be in the market timezone (ET), not naive
    machine-local — otherwise a machine ahead of ET stamps the next calendar day and markers vanish."""
    from zoneinfo import ZoneInfo

    cfg, rec, _ = _run(tmp_path)
    parsed = dt.datetime.fromisoformat(rec._stamp())
    assert parsed.tzinfo is not None                                        # tz-aware, not naive local
    assert parsed.date() == dt.datetime.now(ZoneInfo(cfg.schedule.timezone)).date()


def test_marker_kept_on_session_date_dropped_on_next_day(tmp_path):
    """A buy stamped with an ET datetime on the session date is charted; the old bug stamped the *next*
    calendar day (machine ahead of ET), whose date isn't a charted session, so the marker was dropped."""
    cfg, rec, rid = _run(tmp_path)
    rec.log_order("AAPL", "buy", 10, 102.0, "filled", ts="2024-03-04T14:30:00-05:00")   # ET, on-session
    rec.log_order("MSFT", "buy", 10, 102.0, "filled", ts="2024-03-05T02:30:00")         # naive next-day (bug)
    prov = _FakeProvider(_session([100, 101, 102, 103], ["09:30", "09:35", "09:40", "09:45"]))  # 2024-03-04
    pa = build_chart(cfg, rec.store, rid, "AAPL", prov, dt.date(2024, 3, 4), dt.date(2024, 3, 4))
    pm = build_chart(cfg, rec.store, rid, "MSFT", prov, dt.date(2024, 3, 4), dt.date(2024, 3, 4))
    assert [m["side"] for m in pa["markers"]] == ["buy"]     # ET-dated order -> marker shown
    assert pm["markers"] == []                               # next-day-dated order -> marker dropped


# --- chart_payload on-demand ------------------------------------------------
def _acct():
    return types.SimpleNamespace(equity=100000.0, cash=100000.0, buying_power=100000.0)


def test_chart_payload_live_builds_on_demand(tmp_path, monkeypatch):
    cfg, rec, rid = _run(tmp_path, kind="live", db_file=LIVE_DB)
    rec.snapshot_equity(_acct(), [], ts="2024-03-04")
    rec.log_order("AAPL", "buy", 10, 101.0, "filled", ts="2024-03-04T09:35:00")
    prov = _FakeProvider(_session([100, 101, 102, 103], ["09:30", "09:35", "09:40", "09:45"]))
    monkeypatch.setattr("src.data.make_provider", lambda cfg: prov)

    cd = dashboard.chart_payload(cfg, "latest", "AAPL", db_file=LIVE_DB)
    assert cd.get("bars") and cd["overlays"].get("VWAP")
    # live path does not cache (rebuilds each request for fresh bars)
    assert Store(tmp_path / "reports" / LIVE_DB).chart(rid, "AAPL") is None


def test_build_chart_attaches_exit_context(tmp_path):
    """A held day gets sessions[date].exit with each exit's level, reached flag, and the fired reason."""
    cfg = _cfg_strategy(tmp_path)
    rec = Recorder(cfg)
    rec.reset(kind="backtest", algorithm="server")
    rid = rec.store.run_id
    rec.log_order("AAPL", "buy", 10, 100.0, "filled", reason="entry: gap-and-go", ts="2024-03-04T09:30:00")
    rec.log_order("AAPL", "sell", 10, 116.0, "closed", reason="entry-day +15% target", ts="2024-03-04T12:15:00")
    prov = _FakeProvider(_session([100, 110, 116, 112], ["09:30", "09:35", "12:15", "15:55"]))

    payload = build_chart(cfg, rec.store, rid, "AAPL", prov, dt.date(2024, 3, 4), dt.date(2024, 3, 4))
    ex = payload["sessions"]["2024-03-04"]["exit"]
    assert ex["held"] and ex["entry"] == 100.0 and ex["day"] == 1
    lv = {L["kind"]: L for L in ex["levels"]}
    assert lv["intraday_gain"]["level"] == 115.0 and lv["intraday_gain"]["reached"]     # 100*1.15, day close 116 >= 115
    assert lv["take_profit"]["level"] == 140.0 and not lv["take_profit"]["reached"]     # 100*1.40, never reached
    assert lv["hard_stop"]["level"] == 90.0 and not lv["hard_stop"]["reached"]          # 100*0.90
    assert ex["fired"] == "entry-day +15% target"


def test_build_chart_held_day_without_exit(tmp_path):
    """A middle day of a multi-day hold: held, all levels present, nothing fired."""
    cfg = _cfg_strategy(tmp_path)
    rec = Recorder(cfg)
    rec.reset(kind="backtest", algorithm="server")
    rid = rec.store.run_id
    rec.log_order("AAPL", "buy", 10, 100.0, "filled", reason="entry: gap-and-go", ts="2024-03-04")
    rec.log_order("AAPL", "sell", 10, 108.0, "closed", reason="soft exit: no new high in 3 days", ts="2024-03-06")
    frame = pd.concat([_session([100, 104, 103], ["09:30", "09:35", "15:55"], d)
                       for d in ("2024-03-04", "2024-03-05", "2024-03-06")])
    payload = build_chart(cfg, rec.store, rid, "AAPL", _FakeProvider(frame), dt.date(2024, 3, 4), dt.date(2024, 3, 6))
    mid = payload["sessions"]["2024-03-05"]["exit"]
    assert mid["held"] and mid["day"] == 2 and mid["fired"] is None
    kinds = {L["kind"] for L in mid["levels"]}
    assert "intraday_gain" not in kinds          # entry-day only -> absent on day 2
    assert {"hard_stop", "take_profit"} <= kinds


def test_chart_payload_recorded_builds_and_caches(tmp_path, monkeypatch):
    cfg, rec, rid = _run(tmp_path, kind="backtest")   # trader.db
    rec.snapshot_equity(_acct(), [], ts="2024-03-04")
    rec.log_order("AAPL", "buy", 10, 101.0, "filled", ts="2024-03-04T09:35:00")
    frame = _session([100, 101, 102, 103], ["09:30", "09:35", "09:40", "09:45"])

    class _FakeSim:
        def __init__(self, cfg, start, end, read_only=False, **kw):
            self.read_only = read_only
        def set_clock(self, d):
            pass
        def intraday_history(self, sym, start, end):
            return frame

    monkeypatch.setattr("src.data.sim_server.SimulatedServer", _FakeSim)

    assert Store(tmp_path / "reports" / "trader.db").chart(rid, "AAPL") is None   # nothing pre-built
    cd = dashboard.chart_payload(cfg, "latest", "AAPL")                           # builds on demand
    assert cd.get("bars")
    assert "thresholds" not in cd and "entry" not in cd                          # entry-context data dropped
    assert Store(tmp_path / "reports" / "trader.db").chart(rid, "AAPL") is not None  # and cached it


def test_stock_page_drops_entry_panel_and_adds_exit_block():
    t = dashboard._STOCK_TEMPLATE
    assert 'id="entry"' not in t and "renderEntry" not in t     # entry-context panel gone
    assert "Exit — held" in t and "s.exit" in t                 # exit section added to the crosshair tooltip
