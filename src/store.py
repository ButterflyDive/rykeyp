# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""SQLite persistence (stdlib ``sqlite3``) for runs, orders, equity, per-symbol metrics, the
watchlist, and per-symbol chart payloads.

One database file (``reports/trader.db``) in **WAL** mode, so the dashboard can read while a
backtest/live loop writes (atomic reads — no half-written rows). Each logical run is a row in
``runs``; everything else is keyed by ``run_id``. ``Recorder.reset()`` starts a new run and the
dashboard shows the **latest** one. Pure stdlib — no ORM, no new dependency.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT, algorithm TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts TEXT,
  symbol TEXT, side TEXT, qty REAL, price REAL, stop REAL, take_profit REAL,
  status TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS equity(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts TEXT,
  equity REAL, cash REAL, positions_value REAL, n_positions INTEGER, positions_json TEXT);
CREATE TABLE IF NOT EXISTS metrics(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts TEXT,
  symbol TEXT, payload_json TEXT);
CREATE TABLE IF NOT EXISTS charts(
  run_id INTEGER, symbol TEXT, payload_json TEXT, updated TEXT,
  PRIMARY KEY(run_id, symbol));
CREATE TABLE IF NOT EXISTS watchlist(
  run_id INTEGER PRIMARY KEY, updated TEXT, payload_json TEXT);
CREATE TABLE IF NOT EXISTS baseline(
  run_id INTEGER PRIMARY KEY, updated TEXT, payload_json TEXT);
CREATE TABLE IF NOT EXISTS order_ledger(
  client_order_id TEXT PRIMARY KEY, broker_order_id TEXT, run_id INTEGER,
  symbol TEXT, side TEXT, intent TEXT, qty REAL, limit_price REAL,
  state TEXT, broker_status TEXT, filled_qty REAL DEFAULT 0, filled_avg_price REAL,
  submitted_ts TEXT, last_update_ts TEXT, terminal INTEGER DEFAULT 0, note TEXT);
CREATE INDEX IF NOT EXISTS ix_ledger_open ON order_ledger(run_id, terminal);
CREATE INDEX IF NOT EXISTS ix_ledger_symbol ON order_ledger(run_id, symbol);
"""

# Columns ledger_update() is allowed to set (guards the dynamic SQL against stray keys).
_LEDGER_UPDATABLE = {"broker_order_id", "state", "broker_status", "filled_qty",
                     "filled_avg_price", "terminal", "note", "qty", "limit_price"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    """A thin SQLite wrapper. A fresh connection is opened per call so it is safe to use from the
    backtest thread and the dashboard server thread at once (WAL allows one writer + many readers)."""

    def __init__(self, db_path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
        self.run_id: int | None = None

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.path), timeout=5.0)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=5000")
        return c

    # ----- runs ---------------------------------------------------------
    def start_run(self, kind: str = "charts", algorithm=None) -> int:
        with self._conn() as c:
            cur = c.execute("INSERT INTO runs(kind, algorithm, created_at) VALUES(?,?,?)",
                            (kind, algorithm, _now()))
            self.run_id = int(cur.lastrowid)
        return self.run_id

    def _rid(self) -> int:
        if self.run_id is None:
            self.start_run()
        return self.run_id

    def latest_run_id(self) -> int | None:
        with self._conn() as c:
            row = c.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return int(row["id"]) if row else None

    def resume_latest_run(self, kind: str) -> int | None:
        """Point this store at the newest run of ``kind`` (so subsequent writes append to it), or
        return None if there is none. Used to keep one continuous run across restarts."""
        with self._conn() as c:
            row = c.execute("SELECT id FROM runs WHERE kind=? ORDER BY id DESC LIMIT 1",
                            (kind,)).fetchone()
        if row:
            self.run_id = int(row["id"])
            return self.run_id
        return None

    def runs(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC")]

    def _run(self, run_id):
        return run_id if run_id is not None else self.latest_run_id()

    # ----- writes -------------------------------------------------------
    def add_order(self, *, ts, symbol, side, qty, price, stop, take_profit, status, reason) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO orders(run_id,ts,symbol,side,qty,price,stop,take_profit,status,reason)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (self._rid(), ts, symbol, side, qty, price, stop, take_profit, status, reason))

    # ----- order ledger (authoritative order lifecycle; see ORDER-LIFECYCLE-DESIGN.md) -----
    def ledger_put(self, *, client_order_id, symbol, side, intent, qty, state,
                   broker_order_id=None, limit_price=None, broker_status=None,
                   filled_qty=0.0, filled_avg_price=None, terminal=0, note=None) -> None:
        """Insert (or replace) a ledger row for a submitted/attempted order."""
        now = _now()
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO order_ledger(client_order_id,broker_order_id,run_id,symbol,side,"
                "intent,qty,limit_price,state,broker_status,filled_qty,filled_avg_price,submitted_ts,"
                "last_update_ts,terminal,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (client_order_id, broker_order_id, self._rid(), symbol, side, intent, qty, limit_price,
                 state, broker_status, filled_qty, filled_avg_price, now, now, int(terminal), note))

    def ledger_update(self, client_order_id, **changes) -> None:
        """Update one ledger row's mutable fields (state/status/fills/terminal/note). Stamps last_update_ts."""
        changes = {k: v for k, v in changes.items() if k in _LEDGER_UPDATABLE}
        if not changes:
            return
        cols = ", ".join(f"{k}=?" for k in changes) + ", last_update_ts=?"
        with self._conn() as c:
            c.execute(f"UPDATE order_ledger SET {cols} WHERE client_order_id=?",
                      (*changes.values(), _now(), client_order_id))

    def ledger_get(self, client_order_id) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM order_ledger WHERE client_order_id=?",
                          (client_order_id,)).fetchone()
            return dict(r) if r else None

    def ledger_open(self, run_id=None) -> list[dict]:
        """Non-terminal ledger rows for the run (what still needs confirming/reconciling)."""
        rid = self._run(run_id)
        if rid is None:
            return []
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM order_ledger WHERE run_id=? AND terminal=0 ORDER BY submitted_ts", (rid,))]

    def ledger_for_symbol(self, symbol, run_id=None) -> list[dict]:
        rid = self._run(run_id)
        if rid is None:
            return []
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM order_ledger WHERE run_id=? AND symbol=? ORDER BY submitted_ts",
                (rid, symbol))]

    def add_equity(self, *, ts, equity, cash, positions_value, n_positions, positions_json) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO equity(run_id,ts,equity,cash,positions_value,n_positions,positions_json)"
                " VALUES(?,?,?,?,?,?,?)",
                (self._rid(), ts, equity, cash, positions_value, n_positions, positions_json))

    def add_metric(self, ts, symbol, payload: dict) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO metrics(run_id,ts,symbol,payload_json) VALUES(?,?,?,?)",
                      (self._rid(), ts, symbol, json.dumps(payload)))

    def write_chart(self, symbol, payload: dict, ts=None) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO charts(run_id,symbol,payload_json,updated) VALUES(?,?,?,?)"
                " ON CONFLICT(run_id,symbol) DO UPDATE SET"
                " payload_json=excluded.payload_json, updated=excluded.updated",
                (self._rid(), symbol, json.dumps(payload), ts or _now()))

    def write_watchlist(self, payload: dict, ts=None) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO watchlist(run_id,updated,payload_json) VALUES(?,?,?)"
                " ON CONFLICT(run_id) DO UPDATE SET updated=excluded.updated,"
                " payload_json=excluded.payload_json",
                (self._rid(), ts or _now(), json.dumps(payload)))

    def write_baseline(self, payload: dict, ts=None) -> None:
        """Store a run's benchmark series (e.g. buy-and-hold), one row per run."""
        with self._conn() as c:
            c.execute(
                "INSERT INTO baseline(run_id,updated,payload_json) VALUES(?,?,?)"
                " ON CONFLICT(run_id) DO UPDATE SET updated=excluded.updated,"
                " payload_json=excluded.payload_json",
                (self._rid(), ts or _now(), json.dumps(payload)))

    # ----- reads (latest run unless a run_id is given) ------------------
    def orders(self, run_id=None) -> list[dict]:
        rid = self._run(run_id)
        if rid is None:
            return []
        with self._conn() as c:
            return [dict(r) for r in
                    c.execute("SELECT ts,symbol,side,qty,price,stop,take_profit,status,reason"
                              " FROM orders WHERE run_id=? ORDER BY id", (rid,))]

    def equity(self, run_id=None) -> list[dict]:
        rid = self._run(run_id)
        if rid is None:
            return []
        with self._conn() as c:
            return [dict(r) for r in
                    c.execute("SELECT ts,equity,cash,positions_value,n_positions"
                              " FROM equity WHERE run_id=? ORDER BY id", (rid,))]

    def positions_at(self, run_id, ts_list) -> dict:
        """``{ts: positions_json}`` for specific timestamps (last row per ts) — used to attribute the
        net-worth chart's big-move contributors without loading every row's positions."""
        rid = self._run(run_id)
        if rid is None or not ts_list:
            return {}
        marks = ",".join("?" * len(ts_list))
        out: dict = {}
        with self._conn() as c:
            for r in c.execute(
                    f"SELECT ts,positions_json FROM equity WHERE run_id=? AND ts IN ({marks}) ORDER BY id",
                    (rid, *ts_list)):
                out[r["ts"]] = r["positions_json"]   # later rows overwrite -> last per ts wins
        return out

    def latest_positions(self, run_id=None) -> dict:
        rid = self._run(run_id)
        if rid is None:
            return {}
        with self._conn() as c:
            row = c.execute("SELECT positions_json FROM equity WHERE run_id=?"
                            " ORDER BY id DESC LIMIT 1", (rid,)).fetchone()
        if row and row["positions_json"]:
            try:
                return json.loads(row["positions_json"])
            except Exception:
                return {}
        return {}

    def charts(self, run_id=None) -> dict:
        rid = self._run(run_id)
        if rid is None:
            return {}
        out: dict[str, dict] = {}
        with self._conn() as c:
            for r in c.execute("SELECT symbol,payload_json FROM charts WHERE run_id=? ORDER BY symbol",
                               (rid,)):
                try:
                    out[r["symbol"]] = json.loads(r["payload_json"])
                except Exception:
                    pass
        return out

    def chart(self, run_id, symbol):
        """One symbol's chart payload from a run (latest if ``run_id`` is None), or None."""
        rid = self._run(run_id)
        if rid is None:
            return None
        with self._conn() as c:
            row = c.execute("SELECT payload_json FROM charts WHERE run_id=? AND symbol=?",
                            (rid, symbol)).fetchone()
        if row and row["payload_json"]:
            try:
                return json.loads(row["payload_json"])
            except Exception:
                return None
        return None

    def watchlist(self, run_id=None):
        rid = self._run(run_id)
        if rid is None:
            return None
        with self._conn() as c:
            row = c.execute("SELECT payload_json FROM watchlist WHERE run_id=?", (rid,)).fetchone()
        if row and row["payload_json"]:
            try:
                return json.loads(row["payload_json"])
            except Exception:
                return None
        return None

    def baseline(self, run_id=None):
        rid = self._run(run_id)
        if rid is None:
            return None
        with self._conn() as c:
            row = c.execute("SELECT payload_json FROM baseline WHERE run_id=?", (rid,)).fetchone()
        if row and row["payload_json"]:
            try:
                return json.loads(row["payload_json"])
            except Exception:
                return None
        return None

    def metrics(self, run_id=None) -> list[dict]:
        rid = self._run(run_id)
        if rid is None:
            return []
        with self._conn() as c:
            return [{"symbol": r["symbol"], **json.loads(r["payload_json"])} for r in
                    c.execute("SELECT symbol,payload_json FROM metrics WHERE run_id=? ORDER BY id", (rid,))]
