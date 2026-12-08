# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Flip the trading mode in ``config/config.yaml`` — used by the paper/cash launchers.

    python scripts/set_mode.py paper   # Alpaca PAPER account (fake money)
    python scripts/set_mode.py cash    # Alpaca LIVE account  (REAL money!)

It edits three values in place, preserving comments and every other line:
  execution.broker  -> alpaca
  execution.paper   -> true (paper) | false (cash)
  data.provider     -> alpaca   (real-time bars for live trading)

Only the *top-level* section's direct child is touched, so the nested
``execution.alpaca.paper:`` key set is never confused with ``execution.paper``.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path


def _resolve_config() -> Path:
    for p in (Path("config") / "config.yaml", Path("config.yaml")):
        if p.exists():
            return p
    raise SystemExit(
        "config/config.yaml not found. Copy config/config.example.yaml to "
        "config/config.yaml and add your Alpaca keys first."
    )


def _flip(lines: list[str], section: str, key: str, value: str) -> bool:
    """Set ``key: value`` on the direct (2-space) child of top-level ``section:``,
    keeping any inline comment. Returns True if the line was found and updated."""
    current = None
    for i, raw in enumerate(lines):
        line = raw.rstrip("\n")
        # a top-level section header has no leading whitespace and ends with ':'
        if line and not line[0].isspace():
            head = line.split("#", 1)[0].strip()
            current = head[:-1].strip() if head.endswith(":") else None
            continue
        if current != section:
            continue
        m = re.match(r"^(  )([A-Za-z_][\w]*):(.*)$", line)  # exactly 2-space indent = direct child
        if m and m.group(2) == key:
            trailing = re.search(r"(\s+#.*)$", m.group(3))
            comment = trailing.group(1) if trailing else ""
            lines[i] = f"  {key}: {value}{comment}\n"
            return True
    return False


def main(argv=None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    mode = (argv[0] if argv else "").lower()
    if mode not in ("paper", "cash"):
        raise SystemExit("usage: python scripts/set_mode.py paper|cash")

    paper = "true" if mode == "paper" else "false"
    path = _resolve_config()
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)

    ok = {
        "broker": _flip(lines, "execution", "broker", "alpaca"),
        "paper": _flip(lines, "execution", "paper", paper),
        "provider": _flip(lines, "data", "provider", "alpaca"),
    }
    missing = [k for k, v in ok.items() if not v]
    if missing:
        raise SystemExit(
            f"[set_mode] could not find these keys in {path}: {', '.join(missing)}. "
            "Check the file against config/config.example.yaml."
        )

    path.write_text("".join(lines), encoding="utf-8")
    print(f"[set_mode] {path} set to {mode.upper()} "
          f"(execution.broker=alpaca, execution.paper={paper}, data.provider=alpaca)")
    if mode == "cash":
        print("[set_mode] *** REAL-MONEY mode: orders will hit your funded Alpaca LIVE account. ***")


if __name__ == "__main__":
    main()
