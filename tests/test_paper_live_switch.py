# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""The paper<->live switch: one `execution.paper` flag selects endpoint + credentials,
and a base_url pinned to a standard URL must never silently override the flag."""

from src.broker.alpaca_broker import AlpacaBroker, LIVE_URL, PAPER_URL
from src.config import alpaca_creds, load_config


def _cfg(paper, alpaca):
    cfg = load_config("config.example.yaml")
    cfg.execution.broker = "alpaca"
    cfg.execution.paper = paper
    cfg.execution.alpaca = alpaca
    return cfg


# --- endpoint: the flag is authoritative -------------------------------------
def test_flag_decides_endpoint():
    assert AlpacaBroker._resolve_base(True, None) == PAPER_URL
    assert AlpacaBroker._resolve_base(False, None) == LIVE_URL


def test_base_url_pinned_to_standard_is_ignored():
    # The old footgun: base_url pinned to paper while paper=False must NOT keep us on paper.
    assert AlpacaBroker._resolve_base(False, PAPER_URL) == LIVE_URL
    assert AlpacaBroker._resolve_base(True, LIVE_URL) == PAPER_URL


def test_custom_endpoint_still_wins():
    assert AlpacaBroker._resolve_base(True, "http://localhost:9999") == "http://localhost:9999"


# --- credentials: the flag selects which key set ------------------------------
def test_nested_creds_selected_by_flag():
    alpaca = {"paper": {"key": "PKpaper", "secret": "spaper"},
              "live": {"key": "AKlive", "secret": "slive"}}
    assert alpaca_creds(_cfg(True, alpaca)) == ("PKpaper", "spaper")
    assert alpaca_creds(_cfg(False, alpaca)) == ("AKlive", "slive")


def test_flat_creds_still_work():
    alpaca = {"key": "PKflat", "secret": "sflat", "base_url": PAPER_URL}
    assert alpaca_creds(_cfg(True, alpaca)) == ("PKflat", "sflat")
    assert alpaca_creds(_cfg(False, alpaca)) == ("PKflat", "sflat")
