# Commands reference

Quick reference for everything you can run. On Windows the Python is `.venv\Scripts\python`.

> **Tip:** keep `reports\algorithm_results.csv` **closed** (not open in Excel) when running a live-test —
> if it's open the file is locked, the run can't append to it, and you'll get a warning + a fallback
> `algorithm_results_<run>.csv` instead.

---

## Quick start (most useful)

```
.venv\Scripts\python -m src.main live-test --record --watch --from 2024-07-01   # code-live test + browser
.venv\Scripts\python -m src.main dashboard --serve --recorded                    # view the last recorded run
.venv\Scripts\python -m src.main screen                                          # refresh the qualified universe
.venv\Scripts\python -m src.main ingest --bars --from 2024-07-01                 # backfill the 5-min bars a run needs
```

The dashboard serves at **http://localhost:8787**. In the net-worth chart: **drag to pan**, **wheel to
zoom**, **Reset zoom** button. Click any stock name (positions / orders / watchlist) for its candlestick
chart with buy/sell markers + VWAP.

---

## The three modes

One machine, three ways to run it. The trading code is identical — only the injected broker/data differ.

| Mode | Launcher | CLI | Broker / data | Money |
|------|----------|-----|---------------|-------|
| **Live-test** (code-live) | `scripts\live_test.bat` | `live-test` | SimulatedServer over history + SimulatedBroker → `reports\trader.db` | none |
| **Paper** (real-time) | `scripts\Run_paper_live.bat` | `run` (`execution.paper: true`) | Alpaca paper account + Alpaca live bars → `reports\live.db` | fake |
| **Cash** (real-time) | `scripts\Cash_trade.bat` | `run` (`execution.paper: false`) | Alpaca **live** account + Alpaca live bars → `reports\live.db` | **real** |

The paper/cash launchers flip `execution.paper` (and set `broker: alpaca`, `data.provider: alpaca`) via
`scripts\set_mode.py`; nothing else changes.

---

## Paper trading (Alpaca paper account)

> Going to **real money**? Start with **[docs/going-live-guide.html](going-live-guide.html)** (the visual
> overview) and **[docs/PAPER-TO-LIVE.md](PAPER-TO-LIVE.md)** (validation gates, the code gaps, forward
> paper-trading, and the config switch). Real money is the *last* step, not the next.

Same trading algorithm, sizing, exits, screen, and dashboard as the live-test — the **only** difference is
it uses the **real Alpaca broker (paper) + Alpaca real-time 5-min bars** instead of the simulated
broker/server. ROCE / stock filtering still comes from **yfinance**.

Double-click **`scripts\Run_paper_live.bat`** — it sets the config to paper, opens the live dashboard in a
second window, and runs the engine. To do it by hand, run the **engine** and the **dashboard** in **two
separate terminal windows** (each keeps running until Ctrl-C):

```
.venv\Scripts\python -m src.main account                     # optional: confirm the paper account is reachable
.venv\Scripts\python -m src.main run                         # window 1: the autonomous paper engine (leave running)
.venv\Scripts\python -m src.main dashboard --serve --live    # window 2: watch it at http://localhost:8787
```

The engine self-screens on first run and trades only during US market hours (09:30–16:00 ET); Ctrl-C stops it.

---

## Launchers (double-click, or run in a terminal)

The `.bat` launchers live in **`scripts/`**; they `cd` up to the repo root on launch, so double-clicking
works. There are exactly three (plus the `set_mode.py` helper they call).

| Launcher | What it does |
|----------|--------------|
| `live_test.bat` | Backfill the needed 5-min bars, then run the **code-live live-test** over history with the watchable dashboard (Pause / Resume / speed). Prompts for a start date (blank = 2024-07-01). The dashboard's run-picker also browses past runs. |
| `Run_paper_live.bat` | Set the config to **paper**, open the live dashboard (second window), run the engine. Fake money. |
| `Cash_trade.bat` | **REAL money.** Requires typing `YES`, then sets the config to **cash** (`execution.paper: false`), opens the live dashboard, runs the engine. |

Each launcher, on start, **frees its dashboard port** (kills only a stray `python` process still listening
on it from an unclean prior exit) so a new run never collides with an orphan. When you stop the engine with
**Ctrl-C**, Windows asks **"Terminate batch job (Y/N)?"** — for the paper/cash launchers answer **N** so the
batch runs its cleanup line (`taskkill` on the titled dashboard window) and nothing is left running. For
`live_test.bat` (a single in-process server) answer **Y** — there is no separate window to close.

---

## Managing running processes & ports

Only the **dashboard** binds a TCP port; the engine (`run` / `live-test` itself) binds nothing. The port is
`reports.dashboard_port` in `config.yaml` (default **8787**), overridable per-launch with `--port N`. It's an
arbitrary uncommon localhost port — change it freely (e.g. to run two dashboards at once).

**See what's running / listening (PowerShell):**
```
Get-NetTCPConnection -LocalPort 8787 -State Listen | Select-Object OwningProcess   # who holds the port
Get-Process -Id <OwningProcess>                                                     # what that PID is
Get-Process python | Select-Object Id, StartTime, Path                              # every python process
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Select ProcessId, CommandLine   # with args
```

**Stop them:**
```
# free just the dashboard port (kills only a python listener on it — same one-liner the .bat uses):
Get-NetTCPConnection -LocalPort 8787 -State Listen -EA SilentlyContinue | ForEach-Object {
  $p = Get-Process -Id $_.OwningProcess -EA SilentlyContinue
  if ($p -and $p.ProcessName -eq 'python') { Stop-Process -Id $p.Id -Force } }

Stop-Process -Id <PID> -Force        # stop one specific process
taskkill /FI "WINDOWTITLE eq TJL-Dashboard-8787" /T /F   # close the titled dashboard window a launcher opened
```

> If negative cash / stale positions persist, an **old engine from before the cash-guard is still running** —
> stop every `python` engine process above and relaunch on the current code. The dashboard **Sell** button
> (live view) closes a whole position on demand to recover cash immediately.

**Two dashboards at once** (e.g. paper live + a recorded run) — give each its own port:
```
.venv\Scripts\python -m src.main dashboard --serve --live --port 8787
.venv\Scripts\python -m src.main dashboard --serve --recorded --run 105 --port 8788
```

---

## CLI — `python -m src.main <command> [flags]`

Every command also accepts `--config <path>` (default `config.yaml`, resolved from `config/`).

| Command | What it does |
|---------|--------------|
| `screen` | Run the ROCE + market-cap screen; write `data/qualified_universe.json` |
| `live-test` | Code-live test: run the live trading code over history (see flags below) |
| `once` | One screen → signal → order evaluation pass (against the configured broker) |
| `run` | Autonomous market-hours trading loop — paper or cash (Ctrl-C to stop) |
| `backfill` | Fetch missing common-stock fundamentals. Slow + resumable. `--workers N` (default 2) |
| `ingest` | Populate the shared read-only raw store (`--universe`/`--fundamentals`/`--screen`/`--bars`/`--all`, `--from`/`--to`) |
| `explain SYMBOL DATE` | Why a symbol did/didn't trigger an entry on a date |
| `account` | Show broker account — read-only connectivity check |
| `dashboard` | Net-worth / orders / watchlist dashboard |
| `strategy` | List strategy branches + archives (`--list`), or create one (`--new NAME`) |
| `promote` | Deploy a verified strategy to `live`; archive the current live under `--name` |
| `rollback` | Point `live` back at a named archive (`--to NAME`) |

### `live-test` flags
The live-test drives the real `TrendJoinLong` through the simulated data server + simulated broker, one
trading day at a time (point-in-time ROCE — no look-ahead).

| Flag | Meaning |
|------|---------|
| `--from YYYY-MM-DD` / `--to YYYY-MM-DD` | Date range (default: last ~90 days → today) |
| `--record` | Log equity / orders to `reports/` for the dashboard |
| `--watch` | Open the live-updating dashboard with pause / resume / speed while it replays |
| `--serve` | Open the dashboard on the recorded run after it finishes |
| `--speed N` | (with `--watch`) seconds per simulated day (default 0.3; `0` = full speed) |
| `--port N` | Dashboard port for `--watch` / `--serve` |
| `--legacy-data` | Replay from the local `data/` cache **with write-back** instead of the frozen read-only history store — see below |

#### Data source: frozen store vs local cache (`--legacy-data`)

By default a live-test reads its 5-min bars from the **shared read-only history store** when
`data.history_dir` is configured — a frozen snapshot that only `ingest` writes, so a run is **reproducible**
and can never mutate the data other runs (or a live engine) read. Pass **`--legacy-data`** to instead use
the local `data/` cache with write-back (the pre-store behavior): convenient for a quick one-off, but
**not frozen** — the cache can change between runs, so results aren't reproducible.

> A 2-year **5-min** run needs `data.provider: alpaca` (with keys) — yfinance only serves ~60 days of 5-min
> bars. The fundamental screen works either way. Backfill the bars first with
> `ingest --bars --from <start>` (or let `live_test.bat` do it).

### `dashboard` flags
| Flag | Meaning |
|------|---------|
| `--serve` | Serve an auto-refreshing localhost page (else writes `reports/dashboard.html`) |
| `--recorded` | Show a recorded run (a live-test) from `reports\trader.db` instead of the live account |
| `--run N` | Show **a specific recorded run id** (default: latest). Use the dropdown in the page header to switch runs |
| `--list-runs` | Print every recorded run (id, kind, date range) and exit — then pick one with `--run` |
| `--live` | Show the live paper/cash account (`reports\live.db`) and refresh price/VWAP/volume from the feed |
| `--demo` | Seed synthetic data first (no deps/network) |
| `--port N` | Port for `--serve` |

> **View a past run** (runs are never overwritten — each is a new id in `reports\trader.db`):
> ```
> .venv\Scripts\python -m src.main dashboard --list-runs                       # find the id
> .venv\Scripts\python -m src.main dashboard --serve --recorded --run 105      # open it
> ```

---

## Strategy versioning (git-backed)

> Visual guide: open **[docs/versioning-guide.html](versioning-guide.html)** — the model, workflows,
> command cheat-sheet, and current repo state as a one-page report.

One machine, never forked. A **strategy** is a git branch (its `config/strategy.yaml` + any signal code);
live-test vs paper/cash is only a runtime broker/data switch. The deployed live strategy is whatever the
**`live`** branch points at. History, archive, and rollback come from git.

```
python -m src.main strategy --list                       # branches, the live pointer, archive tags
python -m src.main strategy --new momentum-v2            # branch strategy/momentum-v2 off main
git worktree add ../wt-momentum strategy/momentum-v2     # run it in parallel in its own dir
# ...iterate on config/strategy.yaml, live-test until happy, commit...
python -m src.main promote --name gap-go-2026-07 --notes "beat baseline on 2yr PIT"
python -m src.main rollback --to gap-go-2026-07          # restore that archived live any time
```

`promote` tags the **current** live commit under `--name` (your recoverable archive), moves `live` to the
verified commit, refreshes the live git worktree if one is registered, and stamps the verifying run id +
notes into the tag + `promotions.log`. Deploy live by running from a worktree pinned to `live`:
`git worktree add ../trader-live live`.

---

## Running strategies in parallel (worktrees)

One machine, many strategies at once — each a git branch in its own **worktree**, all reading **one shared
read-only** market-history store, each writing its **own** records. Nothing collides.

```
# shared read-only raw data lives OUTSIDE any repo (config: data.history_dir: ~/trading-data);
# populate/refresh it once — the ONLY writer:
python -m src.main ingest --all                 # or --fundamentals weekly, --bars before a new period

# a strategy per worktree:
python -m src.main strategy --new momentum-v2
git worktree add ../wt-momentum strategy/momentum-v2
git worktree add ../trader-live live            # the deployed live strategy

# run them side by side (own port, own reports/):
#   in ../trader-live :  python -m src.main run                 (+ dashboard --serve --live --port 8787)
#   in ../wt-momentum :  python -m src.main live-test --serve --record --port 8788
```

Notes:
- **Shared read-only store** (`data.history_dir`): a live-test in one worktree can never mutate what a live
  engine in another reads — only `ingest` writes it. Keep it fresh by scheduling `ingest`.
- **Ports**: dashboards coexist (SQLite WAL); give each `--port`. Live defaults to 8787.
- **venv**: worktrees don't copy `.venv`; either create one per worktree or point at the main repo's
  (`set "PY=..\main-repo\.venv\Scripts\python.exe"`), since `-m src.main` uses the worktree's `src`.
- **Records** stay per-worktree (`reports/trader.db` / `live.db`). To compare runs, open the dashboard and
  use the header run-picker (`--list-runs` / `--run <id>`).

---

## Config knobs worth knowing (`config.yaml`)

| Key | Meaning |
|-----|---------|
| `roce.cache_days` | How long cached fundamentals are reused before re-fetching (default 365 ≈ yearly) |
| `schedule.rescreen_cadence_days` | Live-test reshuffle cadence in calendar days (default 182 ≈ 6 months; 365 = yearly, 91 = quarterly) |
| `screen.top_n` | Max names kept in the qualified set |
| `data.provider` | `yfinance` (default, free, delayed) or `alpaca` (real-time + longer intraday history) |
| `data.history_dir` | Path to the shared read-only frozen history store (reproducible live-tests); unset = local `data/` cache |
| `execution.broker` | `simulated` (offline) or `alpaca` (paper/cash, needs keys) |
| `execution.paper` | `true` = paper (fake money) · `false` = **cash (REAL money)** |
| `reports.dashboard_port` | Default localhost port the dashboard binds (default 8787); override per-launch with `--port` |


---

📡 Signals: [free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
