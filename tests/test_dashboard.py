# free signals: https://194-242-56-10.sslip.io/m/gh
"""Dashboard smoke tests — the HTML renders from recorded data, with and without
seeded content. No browser, no network (use_live=False avoids the broker)."""

from src import dashboard
from src.config import load_config


def _cfg(tmp_path):
    cfg = load_config("config.example.yaml")
    cfg.reports.dir = str(tmp_path / "reports")
    return cfg


def test_truncate_chart_hides_future_bars():
    payload = {
        "bars": [{"time": _epoch("2024-03-04"), "close": 1}, {"time": _epoch("2024-03-05"), "close": 2},
                 {"time": _epoch("2024-03-06"), "close": 3}],
        "markers": [{"time": _epoch("2024-03-04"), "side": "buy"}, {"time": _epoch("2024-03-06"), "side": "sell"}],
        "overlays": {"VWAP": [{"time": _epoch("2024-03-04"), "value": 1}, {"time": _epoch("2024-03-06"), "value": 3}]},
        "sessions": {"2024-03-04": {}, "2024-03-05": {}, "2024-03-06": {}},
    }
    out = dashboard._truncate_chart(payload, "2024-03-05")
    assert len(out["bars"]) == 2                              # 03-04 + 03-05, not 03-06
    assert [m["side"] for m in out["markers"]] == ["buy"]     # 03-06 sell dropped
    assert len(out["overlays"]["VWAP"]) == 1
    assert set(out["sessions"]) == {"2024-03-04", "2024-03-05"}
    # no cutoff -> unchanged
    assert dashboard._truncate_chart({"bars": [{"time": 1}]}, None)["bars"] == [{"time": 1}]


def _epoch(date_str):
    import datetime as _dt
    return int(_dt.datetime.fromisoformat(date_str).replace(tzinfo=_dt.timezone.utc).timestamp())


def test_stock_page_controls_injected_only_when_watching():
    # the /stock template carries a placeholder; the handler fills it with the replay bar (or nothing)
    assert "__CONTROLS__" in dashboard._STOCK_TEMPLATE
    watched = dashboard._STOCK_TEMPLATE.replace("__CONTROLS__", dashboard._CONTROLS_HTML)
    assert "ctl('pause')" in watched and "ctl('resume')" in watched
    plain = dashboard._STOCK_TEMPLATE.replace("__CONTROLS__", "")
    assert "ctl('pause')" not in plain


def test_demo_build_html_has_panels_and_data(tmp_path):
    cfg = _cfg(tmp_path)
    dashboard.seed_demo(cfg)
    html = dashboard.build_html(cfg, use_live=False)

    for token in ["Net worth", "Open positions", "Buy &amp; sell orders", "Watchlist"]:
        assert token in html
    assert 'id="equity"' in html                 # equity chart canvas
    assert "cdnjs.cloudflare.com/ajax/libs/Chart.js" in html
    assert "NVDA" in html                         # seeded symbol embedded in DATA
    assert "let DATA = {" in html


def test_build_html_with_no_data(tmp_path):
    cfg = _cfg(tmp_path)  # nothing recorded yet
    html = dashboard.build_html(cfg, use_live=False)
    assert "Trend-Join-Long dashboard" in html    # still renders
    assert "let DATA = {" in html


def test_empty_watchlist_falls_back_to_metrics(tmp_path):
    from src.recorder import Recorder
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    rec.log_metric("AAPL", roce=0.3, current_price=100, vwap=99,
                   uptrend=True, eligible=True, triggered=False)
    rec.snapshot_watchlist([])  # empty live snapshot must NOT shadow metrics
    data = dashboard._load(cfg, use_live=False)
    assert [r["symbol"] for r in data["watch"]] == ["AAPL"]


def test_seed_demo_starts_fresh_run(tmp_path):
    from src.recorder import Recorder
    cfg = _cfg(tmp_path)
    Recorder(cfg).snapshot_watchlist([{"symbol": "ZZZ", "rank": 1, "roce": 0.99}])  # a prior run
    dashboard.seed_demo(cfg)                                                          # new demo run
    syms = [r["symbol"] for r in dashboard._load(cfg, use_live=False)["watch"]]
    assert "ZZZ" not in syms and "NVDA" in syms   # latest run is the demo; the stale row is gone


def test_recorded_view_skips_live_broker_account(tmp_path):
    cfg = _cfg(tmp_path)
    dashboard.seed_demo(cfg)
    data = dashboard._load(cfg, use_live=False)
    assert data["live"] is None           # cards fall back to the recorded backtest equity


def test_tables_sortable_and_symbols_link_to_stock_page(tmp_path):
    cfg = _cfg(tmp_path)
    dashboard.seed_demo(cfg)
    html = dashboard.build_html(cfg, use_live=False)
    # sortable headers: click to sort high->low, then toggle (request 4)
    assert "_sortBy(" in html and 'class="sortable"' in html and "function _applySort" in html
    # stock names link to the per-stock page, opened in a new tab (request 1)
    assert "/stock?symbol=" in html and 'target="_blank"' in html
    # the old all-graphs grid + Results panel are gone (requests 2 & 3)
    assert 'id="chartsGrid"' not in html
    assert 'id="results"' not in html
    assert "selectStock(" not in html


def test_orders_filled_closed_scrollable_and_skipped_table_and_chart(tmp_path):
    cfg = _cfg(tmp_path)
    dashboard.seed_demo(cfg)
    html = dashboard.build_html(cfg, use_live=False)
    # the always-empty Stop column is replaced by Local max + Soft exit
    assert '"Local max", "Soft exit"' in html and '"Price", "Stop"' not in html
    # the orders table shows executed trades only (filled/closed), not pending or skipped
    assert '"filled" || o.status === "closed"' in html
    # both the orders and skipped tables are scrollable full-history windows
    assert '<div id="orders" class="scroll">' in html and '<div id="skipped" class="scroll">' in html
    # the skipped-signals table is present (separate table) AND rendered each refresh
    assert "function skippedTable(" in html and "ordersTable(); skippedTable();" in html
    # the per-stock chart distinguishes skipped (grey circle + SKIP) from conducted (green/red arrows)
    assert 'm.status === "skipped"' in dashboard._STOCK_TEMPLATE
    assert 'shape: skip ? "circle"' in dashboard._STOCK_TEMPLATE and "SKIP " in dashboard._STOCK_TEMPLATE


def test_watchlist_has_rank_column(tmp_path):
    from src.recorder import Recorder
    cfg = _cfg(tmp_path)
    Recorder(cfg).snapshot_watchlist([{"symbol": "AAPL", "rank": 1, "roce": 0.3}])
    html = dashboard.build_html(cfg, use_live=False)
    assert '["Rank", "Symbol", "ROCE"' in html   # Rank is the leading watchlist column


def test_stock_page_renders_candles_via_chart_endpoint():
    page = dashboard._STOCK_TEMPLATE
    assert "lightweight-charts" in page                       # TradingView candlestick lib
    assert "addCandlestickSeries" in page and "setMarkers" in page
    assert "/chart?run=" in page and "URLSearchParams" in page  # fetches ?symbol=&run=


def test_chart_payload_by_symbol(tmp_path):
    from src.recorder import Recorder
    cfg = _cfg(tmp_path)
    rec = Recorder(cfg)
    rec.reset(kind="charts", algorithm="vwap_gap")
    rec.snapshot_chart(
        "AAPL",
        [{"time": 1709558400, "open": 99.0, "high": 100.5, "low": 98.5, "close": 100.0}],
        [{"time": 1709558400, "side": "buy", "price": 100.0, "qty": 5}],
        overlays={"VWAP": [{"time": 1709558400, "value": 99.5}]},
    )
    cd = dashboard.chart_payload(cfg, "latest", "AAPL")
    assert cd["symbol"] == "AAPL" and cd["bars"] and cd["overlays"].get("VWAP")
    assert dashboard.chart_payload(cfg, "latest", "ZZZ") == {}     # unknown symbol -> empty


def test_seed_demo_writes_per_stock_charts(tmp_path):
    cfg = _cfg(tmp_path)
    dashboard.seed_demo(cfg)
    cd = dashboard.chart_payload(cfg, "latest", "NVDA")
    assert cd["bars"] and {"time", "open", "high", "low", "close"} <= set(cd["bars"][0])
    assert cd["overlays"].get("VWAP")             # demo shows a VWAP-style overlay


def test_page_polls_data_instead_of_full_reload(tmp_path):
    cfg = _cfg(tmp_path)
    html = dashboard.build_html(cfg, use_live=False)
    assert 'http-equiv="refresh"' not in html     # no full-page reload (was the scroll-jank cause)
    assert 'fetch("/data' in html                 # polls the JSON endpoint (with the run id) in place
    assert "setInterval(refresh" in html


def test_payload_has_the_render_data(tmp_path):
    cfg = _cfg(tmp_path)
    dashboard.seed_demo(cfg)
    p = dashboard._payload(cfg, use_live=False)    # what the /data endpoint returns
    assert {"equity", "orders", "watch", "positions_snapshot"} <= set(p)
    assert "results" not in p and "charts" not in p   # moved to the CSV / per-stock page


def test_control_bar_present_only_when_watching(tmp_path):
    from src.backtest_control import BacktestControl
    cfg = _cfg(tmp_path)
    assert "ctl('pause')" not in dashboard.build_html(cfg, use_live=False)
    watched = dashboard.build_html(cfg, use_live=False, control=BacktestControl(delay=0.1))
    assert "ctl('pause')" in watched      # Pause/Resume/Stop bar injected
    assert '"replay"' in watched          # replay state embedded for the page to read
