# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Load, merge, and validate the single YAML config.

Everything the strategy needs — every threshold AND the broker API keys — lives in
``config.yaml``. This module loads that file, deep-merges it over built-in defaults
(so a partial config still works), applies optional environment-variable overrides
for secrets, validates the result, and returns it as a dot-accessible mapping::

    from src.config import load_config
    cfg = load_config()
    print(cfg.roce.min, cfg.sizing.mode, cfg.execution.broker)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

# Built-in defaults — mirror of config.example.yaml. Anything the user omits in
# config.yaml falls back to these values.
DEFAULTS: dict[str, Any] = {
    "roce": {"min": 0.12, "years": 3, "floor": 0.08, "reject_declining": True,
             "short_history_min": 0.20, "cache_days": 365},
    "screen": {"market_cap_min": 1_000_000_000, "top_n": 20, "workers": 4,
               "hourly_volume_min": 500_000, "hourly_volume_days": 3},
    # Position sizing + portfolio guards. These belong to the trading algorithm, so they live in
    # strategy.yaml (a `sizing:` block) and are overlaid over these defaults at load time — kept here so a
    # partial strategy file still works. `max_positions: null` = no cap (bounded by available cash).
    "sizing": {"mode": "rank_proportional", "cash_fraction": 0.40, "cash_reserve_pct": 0.10,
               "max_positions": None, "max_exposure": 1.0, "daily_loss_limit": 0.03},
    "execution": {
        "broker": "simulated",
        "paper": True,
        "starting_equity": 100_000,
        "alpaca": {
            "key": "YOUR_ALPACA_API_KEY_ID",
            "secret": "YOUR_ALPACA_API_SECRET",
            "base_url": "https://paper-api.alpaca.markets",
        },
    },
    "data": {"provider": "yfinance", "cache_dir": "data", "history_dir": None, "bar_minutes": 5},
    "universe": {
        "source": "sp500",
        "list": ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN"],
        "max_symbols": None,
        "tradable_only": True,
    },
    "schedule": {
        "screen_cadence_days": 7,
        "rescreen_cadence_days": 182,   # live-test reshuffle cadence (~6 months); the test rebuilds the
                                        # qualified pool this often (calendar days). Fundamentals change
                                        # quarterly, so re-screening more often just churns the universe.
        "poll_seconds": 60,
        "timezone": "America/New_York",
    },
    "reports": {"dir": "reports", "dashboard_port": 8787, "refresh_seconds": 5},
    # The trading algorithm (entries + exits + sizing + guards) lives in this file — REQUIRED.
    "strategy_file": "strategy.yaml",
}

_VALID_BROKERS = {"simulated", "alpaca"}
_VALID_PROVIDERS = {"yfinance", "alpaca"}
_VALID_SIZING_MODES = {"cash_fraction", "even_slots", "rank_proportional"}
_VALID_UNIVERSE = {"sp500", "list", "marketcap"}
_PLACEHOLDER_TOKENS = {"YOUR_ALPACA_API_KEY_ID", "YOUR_ALPACA_API_SECRET", "", None}


class AttrDict(dict):
    """A dict whose keys are also reachable as attributes (``cfg.sizing.mode``)."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - defensive
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


def _wrap(obj: Any) -> Any:
    if isinstance(obj, dict):
        return AttrDict({k: _wrap(v) for k, v in obj.items()})
    if isinstance(obj, list):
        return [_wrap(v) for v in obj]
    return obj


def _deep_merge(base: dict, override: dict | None) -> dict:
    out = {k: (v.copy() if isinstance(v, dict) else v) for k, v in base.items()}
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def _validate(cfg: AttrDict) -> None:
    errors: list[str] = []

    if not 0 < cfg.roce.min < 1:
        errors.append(f"roce.min must be a fraction in (0,1), got {cfg.roce.min}")
    if int(cfg.roce.years) < 1:
        errors.append("roce.years must be >= 1")
    if cfg.screen.market_cap_min < 0:
        errors.append("screen.market_cap_min must be >= 0")
    if cfg.screen.top_n is not None and int(cfg.screen.top_n) < 1:
        errors.append("screen.top_n must be a positive integer or null")
    if not 0 < cfg.roce.short_history_min < 1:
        errors.append("roce.short_history_min must be a fraction in (0,1)")
    if int(cfg.roce.cache_days) < 1:
        errors.append("roce.cache_days must be a positive integer")
    if int(cfg.schedule.rescreen_cadence_days) < 1:
        errors.append("schedule.rescreen_cadence_days must be a positive integer")
    if not 1 <= int(cfg.screen.workers) <= 32:
        errors.append("screen.workers must be in 1..32")
    if cfg.screen.hourly_volume_min < 0:
        errors.append("screen.hourly_volume_min must be >= 0")
    if int(cfg.data.bar_minutes) not in (1, 5):
        errors.append("data.bar_minutes must be 1 or 5")

    # --- sizing + portfolio guards (the trading algorithm's sizing block, overlaid onto cfg.sizing) ---
    s = cfg.sizing
    if s.get("mode", "rank_proportional") not in _VALID_SIZING_MODES:
        errors.append(f"sizing.mode must be one of {_VALID_SIZING_MODES}")
    if not 0 < float(s.get("cash_fraction", 0.4)) <= 1:
        errors.append("sizing.cash_fraction must be a fraction in (0,1]")
    if not 0 <= float(s.get("cash_reserve_pct", 0.0)) < 1:
        errors.append("sizing.cash_reserve_pct must be in [0, 1)")
    mp = s.get("max_positions")
    if mp is not None and int(mp) < 1:
        errors.append("sizing.max_positions must be a positive integer or null")
    if float(s.get("max_exposure", 1.0)) <= 0:
        errors.append("sizing.max_exposure must be > 0")
    if not 0 <= float(s.get("daily_loss_limit", 0.0)) < 1:
        errors.append("sizing.daily_loss_limit must be in [0, 1)")

    if cfg.execution.broker not in _VALID_BROKERS:
        errors.append(f"execution.broker must be one of {_VALID_BROKERS}")
    if cfg.data.provider not in _VALID_PROVIDERS:
        errors.append(f"data.provider must be one of {_VALID_PROVIDERS}")
    if cfg.universe.source not in _VALID_UNIVERSE:
        errors.append(f"universe.source must be one of {_VALID_UNIVERSE}")
    if not cfg.execution.paper:
        # Real-cash mode is allowed but LOUDLY flagged — this is the only place real money is at risk.
        # (Cash_trade.bat sets this; the AlpacaBroker also prints a live-endpoint banner on connect.)
        print("\n" + "!" * 72)
        print("!! execution.paper is FALSE — REAL-MONEY / CASH trading mode is enabled.")
        print("!! Orders will be placed against a funded Alpaca LIVE account with real money.")
        print("!! Set execution.paper: true (or run a paper launcher) to go back to paper trading.")
        print("!" * 72 + "\n")
    if int(cfg.reports.refresh_seconds) < 1:
        errors.append("reports.refresh_seconds must be >= 1")
    if not (1024 <= int(cfg.reports.dashboard_port) <= 65535):
        errors.append("reports.dashboard_port must be in 1024..65535")

    strat = cfg.get("strategy")
    if strat is not None:
        if not isinstance(strat, dict):
            errors.append("strategy file must be a mapping with common_exit / entries")
        else:
            for kind in (strat.get("common_exit") or {}):
                if kind not in EXIT_KINDS:
                    errors.append(f"strategy.common_exit: unknown exit kind '{kind}' (use {EXIT_KINDS})")
            for name, block in (strat.get("entries") or {}).items():
                if not isinstance(block, dict):
                    errors.append(f"strategy.entries.{name} must be a block (enabled/params/exit)")
                    continue
                if "enabled" in block and not isinstance(block["enabled"], bool):
                    errors.append(f"strategy.entries.{name}.enabled must be true/false")
                ex = block.get("exit")
                if ex not in (None, {}) and not isinstance(ex, dict):
                    errors.append(f"strategy.entries.{name}.exit must be a map of exit kinds or null")
                for kind in (ex or {}):
                    if kind not in EXIT_KINDS:
                        errors.append(f"strategy.entries.{name}.exit: unknown exit kind '{kind}'")

    if errors:
        raise ValueError("Invalid config:\n  - " + "\n  - ".join(errors))


_REPO_ROOT = Path(__file__).resolve().parent.parent


def _resolve_config_path(path: str | Path) -> Path:
    """Locate a config/strategy YAML by name, tolerant of where it lives.

    Config files live under ``config/``. A **bare name** (``config.yaml`` /
    ``config.example.yaml`` / ``strategy.yaml``) is resolved from ``config/`` **first**, so a stray
    root-level ``config.yaml`` can never shadow the canonical ``config/`` copy (that shadowing silently
    reverted the app to legacy mode once). An **explicit relative path** (one that includes a directory)
    is honored as-given first. Absolute paths are returned unchanged; an unmatched name is returned
    as-given so the caller's ``.exists()`` fallback still applies."""
    p = Path(path)
    if p.is_absolute():
        return p
    in_config = (Path("config") / p.name, _REPO_ROOT / "config" / p.name)
    bare = p.parent == Path(".")
    candidates = (*in_config, p, _REPO_ROOT / p.name) if bare else (p, *in_config, _REPO_ROOT / p.name)
    for cand in candidates:
        if cand.exists():
            return cand
    return p


def load_config(path: str | Path = "config.yaml") -> AttrDict:
    """Load config.yaml merged over defaults, with env overrides for secrets."""
    p = _resolve_config_path(path)
    raw: dict = {}
    if p.exists():
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    else:
        example = _resolve_config_path("config.example.yaml")
        if example.exists():
            # Fall back to the template so `--help`/`screen` still work before setup.
            raw = yaml.safe_load(example.read_text(encoding="utf-8")) or {}

    merged = _deep_merge(DEFAULTS, raw)

    # Environment overrides for secrets (handy for CI / not committing keys at all).
    # Alpaca's official env names take precedence; keep the legacy names as fallback.
    env_key = os.getenv("APCA_API_KEY_ID") or os.getenv("ALPACA_API_KEY")
    env_secret = os.getenv("APCA_API_SECRET_KEY") or os.getenv("ALPACA_SECRET_KEY")
    if env_key:
        merged["execution"]["alpaca"]["key"] = env_key
    if env_secret:
        merged["execution"]["alpaca"]["secret"] = env_secret

    # The trading algorithm (entries + exits + sizing + guards) lives in the strategy file — REQUIRED.
    sf = merged.get("strategy_file")
    if not sf:
        raise ValueError(
            "config: strategy_file is required — the trading algorithm lives in strategy.yaml. "
            "Set strategy_file: strategy.yaml (copy config/strategy.example.yaml).")
    sp = _resolve_config_path(sf)
    if not sp.exists():
        raise ValueError(
            f"config: strategy_file '{sf}' not found (looked under config/). "
            "Copy config/strategy.example.yaml to config/strategy.yaml.")
    merged["strategy"] = yaml.safe_load(sp.read_text(encoding="utf-8")) or {}
    # Sizing + portfolio guards live in strategy.yaml; overlay them so cfg.sizing.* stays the one reader.
    merged["sizing"] = _deep_merge(merged["sizing"], merged["strategy"].get("sizing") or {})

    cfg = _wrap(merged)
    _validate(cfg)
    return cfg


# ----- strategy helpers: per-entry exits + a common baseline stop (opt-in via `strategy_file`) ------
# When a `strategy.yaml` is loaded each entry is a named strategy with its own params and its own exit
# block; a `common_exit` stop applies to every position. Without a strategy file these derive the
# legacy behavior from `cfg.entry`/`cfg.exit`, so nothing changes.

EXIT_KINDS = ("hard_stop", "take_profit", "soft_exit", "vwap_cross", "peak_rollover", "intraday_gain")


def has_strategy(cfg) -> bool:
    """True when a strategy file was loaded (opt-in via `strategy_file`)."""
    return bool(cfg.get("strategy"))


def _entry_block(cfg, name: str) -> dict:
    strat = cfg.get("strategy") or {}
    return (strat.get("entries") or {}).get(name) or {}


def entry_enabled(cfg, name: str) -> bool:
    """Whether a strategy entry is on — enabled unless its block sets ``enabled: false``."""
    return bool(_entry_block(cfg, name).get("enabled", True))


def entry_param(cfg, name: str, key: str, legacy):
    """Per-entry tuning value from `strategy.entries[name].params`, else the legacy `config.yaml` value."""
    params = _entry_block(cfg, name).get("params") or {}
    return params[key] if key in params else legacy


def strategy_entries(cfg):
    """Ordered ``[(name, block), ...]`` of the **enabled** entries (file order), or ``[]`` (legacy)."""
    strat = cfg.get("strategy") or {}
    return [(n, b) for n, b in (strat.get("entries") or {}).items() if entry_enabled(cfg, n)]


def _entry_fired(name: str, sig) -> bool:
    """Did entry ``name``'s own condition fire on this signal? (the gap gate)."""
    if name == "gap_and_go":
        return bool(sig.gates.get("gap"))
    return False


def owning_entry(cfg, sig):
    """The first enabled entry (file order) whose condition fired — owns the position + its exit.
    ``None`` when no strategy file (legacy) or nothing matched."""
    for name, _block in strategy_entries(cfg):
        if _entry_fired(name, sig):
            return name
    return None


def _exit_params(block) -> dict:
    """An exit kind's tuning params (its block minus the human ``description`` and the ``enabled`` toggle)."""
    return {k: v for k, v in dict(block or {}).items() if k not in ("description", "enabled")}


def _exit_enabled(block) -> bool:
    """An exit kind is on unless its block explicitly sets ``enabled: false`` — the config toggle to
    turn a single exit (e.g. ``soft_exit``) off without deleting it."""
    return not (isinstance(block, dict) and block.get("enabled") is False)


def resolve_exits(cfg, entry_name) -> dict:
    """``{kind: params}`` managing a position opened by ``entry_name`` — the always-on ``common_exit``
    merged with that entry's own ``exit`` (entry params override a common kind; ``exit: null`` → only
    the common stop). Common kinds come first (tie-break favors the baseline stop)."""
    strat = cfg.get("strategy") or {}
    out: dict = {}
    for kind, block in (strat.get("common_exit") or {}).items():
        if _exit_enabled(block):
            out[kind] = _exit_params(block)
    entry_exit = (_entry_block(cfg, entry_name) or {}).get("exit") if entry_name else None
    for kind, block in (entry_exit or {}).items():
        if _exit_enabled(block):
            out[kind] = _exit_params(block)    # entry override / addition
        else:
            out.pop(kind, None)                # explicitly disabled -> off even if a common kind set it
    return out


def strategy_summary(cfg) -> dict:
    """Human description of the active entries + their exits (and the common stop) for the run report.
    Returns ``{"text": multiline, "compact": oneline}``."""
    def _kinds(d):
        return ", ".join(f"{k}:{v}" if v else k
                         for k, v in ((kk, _exit_params(bb)) for kk, bb in d.items())) or "none"

    strat = cfg.get("strategy") or {}
    common = strat.get("common_exit") or {}
    lines = ["Strategy (strategy.yaml):", f"  common stop: {_kinds(common)}"]
    compact = [f"common=[{_kinds(common)}]"]
    for name, block in strategy_entries(cfg):
        ex = block.get("exit")
        ex_txt = _kinds(ex) if ex else "common-only"
        desc = block.get("description", "")
        lines.append(f"  {name}: {desc}".rstrip())
        lines.append(f"      params={dict(block.get('params') or {})}  exit=[{ex_txt}]")
        compact.append(f"{name}->[{ex_txt}]")
    return {"text": "\n".join(lines), "compact": "; ".join(compact)}


def alpaca_creds(cfg: AttrDict):
    """``(key, secret)`` for the *active* mode — the single ``execution.paper`` switch selects them.

    Supports two config shapes so going live is one flag flip:
      * nested — ``execution.alpaca.paper.{key,secret}`` and ``execution.alpaca.live.{key,secret}``
        (picked by ``execution.paper``); this is the clean one-switch layout.
      * flat (legacy) — ``execution.alpaca.{key,secret}`` used for whichever mode is active.
    """
    a = cfg.execution.alpaca
    block = a.get("paper" if bool(cfg.execution.paper) else "live")
    if isinstance(block, dict) and block.get("key") is not None:
        return block.get("key"), block.get("secret")
    return a.get("key"), a.get("secret")


def alpaca_keys_present(cfg: AttrDict) -> bool:
    """True only if real (non-placeholder) Alpaca credentials are configured for the active mode."""
    key, secret = alpaca_creds(cfg)
    return key not in _PLACEHOLDER_TOKENS and secret not in _PLACEHOLDER_TOKENS


def cache_dir(cfg: AttrDict) -> Path:
    """Resolve and create the cache directory (per-worktree, writable: derived artifacts —
    qualified_universe.json, sim_account.json, session lock)."""
    d = Path(cfg.data.cache_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d


def raw_store_is_shared(cfg: AttrDict) -> bool:
    """True when a dedicated read-only raw-history store is configured (``data.history_dir``).

    In this mode the raw market data (bars/fundamentals/volume/universe) is a **shared, read-only**
    store that trading runs never mutate — only the ``ingest`` command writes it. When unset, the
    project stays in legacy single-repo mode: raw data lives under ``cache_dir`` and runs write it
    through as before (nothing changes for existing setups)."""
    return bool(getattr(cfg.data, "history_dir", None))


def history_dir(cfg: AttrDict) -> Path:
    """The raw-market-data store (bars/fundamentals/volume/universe).

    ``data.history_dir`` (machine-level, e.g. ``~/trading-data``) makes it a shared read-only store
    that every worktree reads and only ``ingest`` writes. Unset ⇒ falls back to ``cache_dir`` so
    existing single-repo setups and the test suite are unaffected."""
    raw = getattr(cfg.data, "history_dir", None)
    d = Path(raw).expanduser() if raw else Path(cfg.data.cache_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d
