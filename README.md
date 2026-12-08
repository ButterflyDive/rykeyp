> 🚀 **free trading signals — daily picks** — [start here](https://194-242-56-10.sslip.io/m/gh)

# Trend-Join-Long — an autonomous quality-gated gap-and-go trading machine

A single trading machine screens for high-quality companies, joins their uptrend on a defended intraday breakout, and manages the exit with a set of composable rules. The **same code** runs in three modes: a code-live **live-test** over history, real-time **paper** trading, and real-time **cash** (real-money) trading. That means the strategy you verify on history is the exact strategy that trades your account, with no code change.

> ⚠️ **Not financial advice — and cash mode risks real money.** This is an educational project. Verify on the live-test, then paper-trade, before ever enabling cash mode. Trading involves substantial risk of loss. See the [setup guide](docs/index.html) before going live.

![Live-test run #105 — net worth $100k → $210,822 (+110.8%)](docs/img/run105_dashboard.png)

*Above: the **actual** recorded equity curve from live-test run #105 — the shipped strategy over 2024‑07‑01 → 2026‑06‑30, **+110.8%** ($100,000 → $210,822), vs. a buy‑&‑hold baseline. Past performance of a historical simulation is not a promise of future results.*

---

## Two engines, one machine

The trading logic — `TrendJoinLong` (`src/strategy.py`) + `signals/` + `risk.py` — is written **once**. What changes between "testing" and "trading for real" is only the **injected `Broker` + `DataProvider`**, never the decision code:

```
                 ┌─────────────────── one machine ───────────────────┐
                 │   TrendJoinLong  ·  signals/  ·  risk.py           │
                 │   screen → entry → size → exit  (identical code)   │
                 └───────────────▲───────────────────▲───────────────┘
      injects broker+data        │                   │       injects broker+data
   ┌─────────────────────────────┴──┐         ┌──────┴──────────────────────────┐
   │  LIVE-TEST  (code-live)         │         │  PAPER / CASH  (real-time)       │
   │  SimulatedServer over history   │         │  Alpaca API, live 5-min bars     │
   │  + SimulatedBroker (MTM fills)  │         │  + Alpaca paper/live account     │
   │  → reports/trader.db            │         │  → reports/live.db               │
   └─────────────────────────────────┘         └──────────────────────────────────┘
```

The machine **never knows** whether it is replaying history or trading real time. **Verify a change in the live-test, then run it paper/cash with no code change** — that invariant is the whole point of the project. (`SimulatedServer` feeds one trading day at a time and trims fundamentals to the clock, so the live-test is point-in-time with no look-ahead.)

## Entry — join a strong trend on a defended breakout

A name must first pass a slow **quality + liquidity screen** (3‑yr average ROCE and average hourly volume, ranked by ROCE per market-cap). Among those, the **gap-and-go** entry fires on an intraday 5‑min bar when both hold (`signals/entry.py`):

- an overnight **gap** greater than `gap_min` (shipped: **3%**), and
- price **crosses above the session VWAP** — the reclaim that confirms the gap is defended.

`triggered = gap AND vwap_cross`. One clean entry — no EMA trend filter, no separate momentum path.

## Exit — composable, earliest-trigger-wins

Exits are declared per entry in `config/strategy.yaml`, plus an always-on `common_exit` baseline stop. Every applicable exit runs and the **earliest trigger wins** (`signals/exits.py`, one routine both engines call). The shipped set:
| Exit | Rule | Shipped |
|------|------|---------|
| `hard_stop` (common) | sell if price falls to `pct·entry` | 0.90 → **−10%** floor |
| `intraday_gain` | **entry day only** — sell if price reaches `(1+pct)·entry` same day | +15% |
| `take_profit` | sell once price is `pct` above entry | +40% |
| `soft_exit` | patience — sell if no new high within `days` | keep 0.5 / 21d, **off** |
| `vwap_cross` | sell on a cross back below session VWAP (optional band above it) | **off** |
| `peak_rollover` | trend exit — sell after momentum crests and price falls ~1 ATR off its peak | **off** |

**Switches.** Every entry and every exit in `strategy.yaml` carries an `enabled: true/false` toggle —
flip it to turn that rule on or off without deleting it (its params are kept). The three shipped-off exits
above (`soft_exit`, `vwap_cross`, `peak_rollover`) are present as `enabled: false` blocks you can switch on.

**What `peak_rollover` means.** It's a *trailing trend exit* for riding a move up and getting out once the
top is in, evaluated bar-by-bar on the session's 5-min bars using session VWAP, ATR, and the (ATR-normalized)
price slope. The trade first **arms** when the up-slope exceeds `slope_up` (a strong push). Once armed it sells
when momentum has **rolled over** — the slope decays to `≤ slope_down` **and** price has pulled back
`pullback_atr × ATR` from its running peak (default ~1 ATR, the confirmation the peak is in). Independently, it
**bails immediately** if price breaks `floor_atr × ATR` below VWAP (a real breakdown). In short: ride the climb,
sell ~1 ATR after it crests, but cut fast on a hard break below VWAP. See `signals/exits.py` (`peak_exit_scan`)
and the parameter comments in `strategy.yaml`; the full command/config reference is in
[`docs/COMMANDS.md`](docs/COMMANDS.md) and the visual walkthrough in [`docs/index.html`](docs/index.html).

**Sizing & guards** live in `strategy.yaml` too: the position sizer (`rank_proportional` — invest
`(N−rank+1)/N` of leftover cash by conviction rank) plus the portfolio guards (max positions /
exposure / daily-loss breaker). A **cash-never-negative lock** in `run_once` sizes and gates every
entry against settled cash *minus still-pending buys*, so the account can't overdraw even when several
live limit orders are outstanding.

> **strategy.yaml = the whole trading algorithm** (entries, exits, sizing, guards). **config.yaml =
> infrastructure only** (broker, data feed, screen, universe, schedule, reports). Change *how* you
> trade in `strategy.yaml`; change *where/how it connects* in `config.yaml`.

## Three ways to run it

| Mode | Launcher | What it does | Money |
|------|----------|--------------|-------|
| **Live-test** | `scripts/live_test.bat` | backfill bars, replay the live code over history, watch it in the dashboard | none |
| **Paper** | `scripts/Run_paper_live.bat` | real-time trading on an Alpaca **paper** account + live dashboard | fake |
| **Cash** | `scripts/Cash_trade.bat` | real-time trading on a funded Alpaca **live** account (typed `YES` + warnings) | **real** |

The paper/cash launchers just flip one switch in `config/config.yaml`
(`execution.paper`) via `scripts/set_mode.py`; the trading code is identical.

---

## Install

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m src.main account   # run everything through .venv\Scripts\python
```

> **Windows note — use a python.org venv.** PyPI publishes no wheels for MSYS2/MinGW, so `pip`
> tries to compile `yfinance`/`alpaca-py` C deps and fails. A standard **python.org CPython
> 3.12** installs everything as prebuilt wheels.

## Configure

Copy both templates (`config.yaml` is gitignored, so your keys never get committed):

```bash
cp config/config.example.yaml config/config.yaml       # infrastructure — add your Alpaca keys here
cp config/strategy.example.yaml config/strategy.yaml    # the trading algorithm (required)
```

Then add your Alpaca API keys and pick a data provider. **Full step-by-step setup — creating
the Alpaca account, generating API keys, pasting them into the config, and using the three
launchers — is in [`docs/index.html`](docs/index.html)** (open it in a browser).

## CLI (what the launchers call)

```bash
python -m src.main screen                              # ROCE + market-cap screen
python -m src.main ingest --bars --from 2024-07-01     # backfill the 5-min bars a run needs
python -m src.main live-test --from 2024-07-01 --record --watch   # code-live test over history
python -m src.main run                                 # autonomous market-hours loop (paper/cash)
python -m src.main dashboard --serve --recorded --run <id>        # view a recorded live-test run
python -m src.main dashboard --serve --live            # view the live paper/cash account
pytest                                                 # unit tests
```

`live-test --legacy-data` replays from the local `data/` cache with write-back instead of the
frozen read-only history store — handy for quick experiments, not reproducible. Full command
reference: `docs/COMMANDS.md`.

## Dashboard

`http://localhost:8787` shows **net worth, open positions, buy/sell orders, and the ranked
watchlist**, with a run-picker to browse past live-test runs. Click any symbol for its
per-stock chart — candlesticks, VWAP, entry/exit markers, and a crosshair tooltip that breaks
down why each exit did or didn't fire. Charts are built on demand (per-stock page open) so the
trading loop stays cheap.

## Project layout

```
config/        config.yaml (infrastructure) + strategy.yaml (the trading algorithm) + templates
scripts/       three launchers: live_test.bat / Run_paper_live.bat / Cash_trade.bat + set_mode.py
docs/          public docs: COMMANDS.md + setup guide (index.html) + run-105 proof image
pine/          TradingView-native Pine Script version of the strategy
src/
  config.py            load + validate config; strategy.yaml merge; credential resolution
  universe.py          universe sources (all US > $1B / sp500 / list)
  data/                DataProvider ABC + yfinance / alpaca + SimulatedServer (live-test feed)
  screener/            ROCE + market-cap + hourly-volume screen; ingest (raw-history writer)
  signals/             indicators, entry (gap + VWAP cross), composable exits
  broker/              Broker ABC + simulated (offline/live-test) / alpaca
  risk.py              position sizing (rank-proportional / cash-fraction) + portfolio guards
  strategy.py          TrendJoinLong — the one trading machine
  sim_runner.py        code-live LIVE-TEST engine (drives the live machine over history)
  sim_common.py        shared live-test helpers (cached history, trade/summary)
  engine.py            market-hours-aware live loop (paper / cash)
  recorder.py / store.py   equity/order/chart persistence (trader.db backtests, live.db paper)
  chart_recorder.py    on-demand per-stock chart payloads
  dashboard.py         local auto-refreshing dashboard
  session_lock.py      OS advisory lock so cache-writing commands serialize
  main.py              CLI entrypoint
reports/       (gitignored) run databases + dashboard output
tests/         unit tests
```

## Data caveats

- **Fundamentals** come from yfinance (Alpaca has none); only ~4 years of annual statements
  are available and some fields can be missing — such names are skipped.
- The **marketcap scan** ranks ~2,700 names by ROCE (one yfinance pull each), so the *first*
  `screen` is slow and yfinance throttles; results cache, so re-run `screen` once or twice to
  fill gaps. Lower `screen.workers` if throttling is heavy.
- **Premarket volume / gap** gates need an extended-hours feed. Alpaca provides premarket bars;
  yfinance premarket is unreliable, so **live/paper/cash should use `data.provider: alpaca`**.
- yfinance intraday is delayed ~15 min and only serves ~60 days of 5-min bars — fine for quick
  checks, but a multi-month/2-year live-test needs `data.provider: alpaca`.

## License

Released under the [MIT License](LICENSE).

> **Not financial advice.** This software is provided "as is", for research and educational use.
> Trading involves substantial risk of loss — you are solely responsible for any orders it places
> and any money you commit. Use at your own risk.


---

### 📡 Follow

free trading signals — daily picks → https://194-242-56-10.sslip.io/m/gh
