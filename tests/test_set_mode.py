# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""set_mode.py flips ONLY the top-level trade-mode keys, never the nested alpaca block."""

import importlib.util
from pathlib import Path

_MOD_PATH = Path(__file__).resolve().parents[1] / "scripts" / "set_mode.py"
_spec = importlib.util.spec_from_file_location("set_mode", _MOD_PATH)
set_mode = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(set_mode)

SAMPLE = """\
execution:
  broker: simulated        # simulated | alpaca
  paper: true              # THE switch
  alpaca:
    paper:
      key: "PK..."
      secret: "s1"
    live:
      key: "AK..."
      secret: "s2"

data:
  provider: yfinance       # yfinance | alpaca
"""


def _apply(mode):
    lines = SAMPLE.splitlines(keepends=True)
    paper = "true" if mode == "paper" else "false"
    assert set_mode._flip(lines, "execution", "broker", "alpaca")
    assert set_mode._flip(lines, "execution", "paper", paper)
    assert set_mode._flip(lines, "data", "provider", "alpaca")
    return "".join(lines)


def test_cash_sets_top_level_paper_false_only():
    out = _apply("cash")
    assert "  broker: alpaca" in out
    assert "  paper: false" in out          # top-level, 2-space
    assert "  provider: alpaca" in out
    # the NESTED alpaca.paper: key (4-space) and its key/secret are untouched
    assert "    paper:\n" in out
    assert '      key: "PK..."' in out
    assert '      secret: "s2"' in out


def test_paper_sets_top_level_paper_true():
    out = _apply("paper")
    assert "  paper: true" in out
    assert "  broker: alpaca" in out


def test_inline_comment_preserved():
    out = _apply("cash")
    assert "  paper: false              # THE switch" in out


def test_missing_key_returns_false():
    lines = "execution:\n  broker: simulated\n".splitlines(keepends=True)
    assert set_mode._flip(lines, "execution", "nonexistent", "x") is False
