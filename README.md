# daytrader

Rules-based intraday trading bot with a **built-in paper broker**.
No LLM in the trade loop: zero tokens per trade, deterministic, backtestable.

> Nothing here is financial advice and nothing guarantees profit. Most day traders
> lose money. This code is built to *find out cheaply* whether a strategy has an
> edge (backtest → paper → tiny live) and to cap the damage when it doesn't.

## Quick start

```sh
uv sync                                  # Python 3.12+
uv run pytest -q                         # all tests should pass
uv run daytrader demo                    # synthetic random-walk data
```

The demo runs on a random walk, so it **should lose a little** after slippage.
If a strategy ever looks profitable on random data, the backtester is lying.

## Alpaca: real data for backtests and live paper trading

Alpaca is only the **data source**. Every fill is simulated by the built-in PaperBroker,
so no orders are ever sent anywhere.

1. Create a free account at alpaca.markets and generate **paper** API keys.
2. `cp .env.example .env` and paste the keys in (`.env` is gitignored).

```sh
# real history -> backtest (the free plan allows historical SIP data except the latest 15 min)
uv run daytrader fetch --symbols AAPL,MSFT,NVDA,AMD,META --start 2025-01-01 --end 2026-12-01
uv run daytrader backtest data/bars.csv

# connectivity check, works 24/7 (streams the fake symbol FAKEPACA)
uv run daytrader -v paper --symbols FAKEPACA --feed test

# live paper trading: start BEFORE 09:30 ET so the opening range gets built
uv run daytrader paper --symbols AAPL,MSFT,NVDA,AMD,META
```

Paper mode journals to `data/paper.db` and **resumes** from it on restart: closed P&L, open
positions (with any pending exit and the entry fees already paid), the PDT counter, today's
trade count, today's loss baseline and a kill-switch halt all carry over, so a restart can't
reset your limits or lose exposure. Ctrl-C stops the session. A position still open at that
point has no later bar to exit on, so it is printed as UNRESOLVED (never sold at a made-up
price), saved, and exits at its first bar when you restart. Each journal is stamped with its
mode: a backtest refuses to write into the paper journal.

Restart rules:

* **One session per journal.** A second `paper` on the same journal is refused while the
  first runs (OS file lock on `<journal>.lock`, released automatically if the process dies).
* **No time travel.** The journal saves the last closed minute, every minute in `paper`
  (quiet ones too), so it trails the clock by about a minute. After a restart, bars older
  than that are rejected. If the first new bar is on a later day, positions get the missed
  EOD exit at that bar. A day that was halted before a crash re-sends its exits.
* **Same money.** `starting_cash` is stamped on first use. Changing it later is an error,
  not a silent deposit; use a new `--journal` instead.
* **Older journals** (no mode stamp, but with history) are refused until you claim them;
  the error prints the one-line `sqlite3` command.

Free-plan caveats:
* The live stream is **IEX only**: bars are built from IEX trades (a small slice of total
  volume), so prices differ slightly from the consolidated tape and thin symbols can skip
  minutes. Stick to liquid names.
* One stream connection at a time, and a cap on streamed symbols. Don't run two sessions.
* Bars missed during a reconnect are not replayed.

## Checking on a paper session from an AI assistant (MCP)

`daytrader mcp` is an MCP server (stdio) for a running `daytrader paper` session. It
answers in small JSON, so checking in costs a few hundred tokens, not a journal dump.

```sh
uv sync --extra mcp          # optional dependency: the bot itself doesn't need it
```

Register it with your MCP client (Claude Desktop, Code Puppy, ...), using absolute paths:

```json
{"mcpServers": {"daytrader": {
  "command": "uv",
  "args": ["--directory", "/path/to/daytrader", "run", "daytrader", "--journal", "data/paper.db", "mcp"]
}}}
```

| Tool | Does |
|---|---|
| `status` | running?, paused / halted, equity, open positions with marks; each mark has its own time (`mark_at`): a symbol with no recent bar keeps an old mark |
| `pnl` | P&L of the latest session day in the journal (`day`; not necessarily today), total P&L, that day's closed trades |
| `pause` | no new entries, and approved entries not yet filled are canceled; open positions keep their stop, target and EOD exit. Survives restarts |
| `resume` | allows entries decided from that moment on (a backlog of bars from the pause can't trigger catch-up entries) |
| `flatten_all` | pauses, cancels pending entries, exits everything at market on each symbol's first bar that starts after the request |

The server only **reads** the journal (read-only, no lock), so the session stays its only
writer. Each reply reads the journal in one transaction, so its numbers belong together.
Commands go into a small inbox file next to it; the session applies them within
about a second and the tool returns the result. A busy inbox delays a command, never the
trading loop, and a command is applied once even if its acknowledgement must be retried.
If no session is running, the command is
queued and applies on the next `daytrader paper` start (`status` shows `queued_commands`).
Nothing in the MCP server can open a position, change a risk limit or reach a broker.

## Backtesting your own data

```sh
uv run daytrader backtest data/bars.csv
uv run daytrader --config config.toml --journal data/backtest.db backtest data/bars.csv
```

CSV format (bar start times, naive = US/Eastern):

```
timestamp,symbol,open,high,low,close,volume,trades,vwap
2026-01-05T09:30:00,AAPL,190.10,190.40,189.95,190.30,120000,1843,190.21
```

`trades` (number of trade prints in the bar) and `vwap` (the bar's volume-weighted price)
are optional; leave them out or blank if you don't have them. `fetch` fills both from
Alpaca. Trades are prints, not orders.

### Many symbols: the `.db` bar store

A CSV is loaded whole into memory (about 264 bytes per bar, so 500 symbols over two years
needs ~25 GB). For more than a handful of symbols, give `fetch` a `.db` path instead:

```sh
uv run daytrader fetch --symbols AAPL,MSFT,...,ZION --start 2025-01-01 --end 2026-12-01 --out data/stocks.db
uv run daytrader backtest data/stocks.db
uv run daytrader walkforward data/stocks.db --grid range_minutes=5,15,30
```

* **Streamed from disk.** `backtest` and `walkforward` read one row per symbol at a time
  (SQLite, merged in time order), never the whole history. Each walk-forward run reads
  only its own days.
* **Resumable.** `fetch` downloads and commits one symbol at a time. If it fails (rate
  limit, network), rerun the **same** command: finished symbols are skipped. A symbol with
  no bars in range is stored as empty with a warning, so it isn't retried forever.
* **One store = one fetch setup.** The store records `--feed`, `--adjustment`, `--start`
  and `--end`; adding with different ones is an error (mixed price adjustments don't
  compare). Use a new file for a different range.
* `.db`, `.sqlite` or `.sqlite3` means a store; anything else is CSV. A journal file isn't
  a store and is refused.
* **Format 2 stores trade count and VWAP.** A store fetched before that (format 1) still
  reads, with neither field, but can't be added to. Strategies that need them require a
  refetch into a new file.

## Tuning without fooling yourself: `walkforward`

Tweaking settings until `backtest` looks good fits them to that data, and the result
flatters the strategy. `walkforward` tunes on one stretch of days and judges on the unseen
days right after, rolling forward through the file:

```sh
uv run daytrader walkforward data/bars.csv --grid range_minutes=5,15,30 --grid reward_risk=1.5,2,3
```

* Each window tries every grid combination on `--train-days` (default 120). It picks the
  highest profit factor with at least `--min-train-trades` (default 20) trades, then
  trades that setting once on the next `--test-days` (default 20).
* The verdict uses **only the test-day trades**. Grid names are keys of the active
  `[strategy.<name>]` table, checked like the config file. Risk limits are never tuned.
* The test spans are traded as **one account**: cash, the PDT count and the per-day limits
  carry from one span into the next, so the out-of-sample record is a path a real account
  could have taken. (Each training run starts from fresh starting cash.)
* Read the per-window lines too. If the chosen setting changes every window, there's
  probably no stable edge to find.

On the 250-day, 5-symbol random walk (seed 11), the plain backtest shows **+$2,035**
(PF 1.13), and walk-forward on the same bars shows **−$410** (PF 0.90). That gap is what
overfitting looks like.

## Research strategies

`[strategy] name` picks the strategy (default `orb`). Each research strategy has a config
in `configs/` that states its test setup, and a **benchmark** it must beat: making money
isn't enough if simply holding the same exposure made more. `--set SECTION.KEY=VALUE`
(repeatable) overrides one setting after `--config`, with the same checks as the file.

The papers cited are why each rule is worth *testing*. They aren't evidence that this
adaptation (minute bars, these costs, this fill model) works.

### 1. SPY last-half-hour momentum (`spy_momentum`)

Motivated by Gao, Han, Li & Zhou (2018), *Market intraday momentum*. On full-length
sessions, if SPY's 10:00 price (the 09:59 close) is above the prior session's final-minute
close, buy at 15:30 (fills at the 15:30 open) and exit at 15:55. Early-close days, and days
missing either price, are skipped. Equal-dollar size (`size_pct`), with a 2% protective
stop that the published rule doesn't have.

```sh
uv run daytrader fetch --symbols SPY --start 2016-01-01 --end 2026-12-01 --adjustment all --out data/spy.csv
C=configs/spy_momentum.toml
uv run daytrader --config $C backtest data/spy.csv                                   # rule, 15:30-15:55
uv run daytrader --config $C --set strategy.spy_momentum.require_positive_morning=false \
  backtest data/spy.csv                                                               # benchmark: every day
uv run daytrader --config $C --set strategy.spy_momentum.exit_at=15:59 --set risk.flatten_at=15:59 \
  backtest data/spy.csv                                                               # rule, to the close
```

`--adjustment all` matters: with split-only prices every ex-dividend morning looks like a
drop of the dividend. "To the close" exits at the 15:59 open, the last price this
minute-bar fill model can trade (no closing-auction fills). The config turns the PDT guard
off to measure the rule. A real account under $25k could take only 3 of these trades
per 5 days.

### 2. Unusual-volume opening-range breakout (`rvol_orb`)

Motivated by Zarattini, Barbon & Aziz, *A Profitable Day Trading Strategy For The U.S.
Equity Market* (ORB on "stocks in play"). Each day:

1. **Universe:** prior close ≥ $5 and median daily dollar volume over the previous 20
   sessions ≥ $25M. Both come from bars already seen. Dollar volume is the sum of
   close × volume over the day's minute bars.
2. **09:35:** the 09:30–09:34 bars must all be present, and the 09:34 close must be above
   the 09:30 open. Relative volume = those five minutes' volume ÷ the average of the same
   five minutes over the previous 20 sessions (all 20 needed). Keep RVOL ≥ 2 and take
   the 10 highest.
3. **Entry:** long on the first one-minute close above the opening-range high, by the bar
   ending 10:30. It fills at the next bar's open.
4. **Exit:** stop at the range low, take-profit 2 × the *actual* fill-to-stop risk (the
   broker sets it at fill time), and flat at 15:55.

The benchmark (`volume_filter=false`) trades the same breakout on every liquid,
complete, up-opening name, with the same per-trade risk. If the RVOL filter doesn't
beat it, the filter isn't the edge.

```sh
uv run daytrader fetch --symbols AAPL,MSFT,NVDA,AMD,META,... --start 2025-01-01 --end 2026-12-01 --out data/stocks.db
C=configs/rvol_orb.toml
uv run daytrader --config $C backtest data/stocks.db                                   # rule
uv run daytrader --config $C --set strategy.rvol_orb.volume_filter=false backtest data/stocks.db  # benchmark
```

* **The symbols you fetch are the universe.** There's no historical membership list, so a
  list of names that are liquid *today* carries survivorship bias, and "top 10" means
  little on 5 symbols. Use a broad list of common stocks (no ETFs).
* **Volume depends on the feed.** The $25M floor and the RVOL baseline assume SIP
  (consolidated) volume, which is the fetch default. Live paper trading streams IEX,
  only a few percent of total volume, so IEX dollar volume won't pass $25M. A paper
  session also starts with no history, so it needs 20 sessions before its first trade.
* The config caps each position at 10% of equity, so 10 positions can't exceed 100%
  (the paper broker has no buying-power check).
* On the random-walk `demo` the rule takes **0 trades**: synthetic volume never doubles.
  The benchmark does trade there.

### 3. Same-time-of-day momentum, 14:00–14:30 (`slot_momentum`)

Motivated by Heston, Korajczyk & Sadka (2010), *Intraday patterns in the cross-section of
stock returns*: a stock's return in a half-hour slot tends to repeat in the same slot on
later days.

1. **Universe:** on each month's first session, freeze the 100 symbols with the highest
   median daily dollar volume over the previous 20 sessions. SPY and the excluded symbols
   are never in it. If the month's first session isn't in the data, that month has no
   universe and no trades.
2. **Score at 14:00** (decided on the 13:59 close): the stock's mean 14:00–14:30 return
   (14:29 close / 13:59 close − 1) over the previous 20 **full** sessions, minus SPY's
   mean over the same sessions. All 20 observations are required. Early-close days have
   no 14:00 slot; they're skipped, not counted as gaps.
3. **Buy the 5 highest positive scores**, each 20% of equity (unused slots stay in
   cash). They exit at the 14:30 open. One basket a day, with a 2% protective stop the
   published rule doesn't have.

**Benchmark:** `benchmark=true` buys **every** eligible stock (in the universe, with a
full score and a 13:59 bar) in equal dollars, with the same times, stop and costs.

```sh
uv run daytrader fetch --symbols SPY --start 2025-01-01 --end 2026-12-01 --out data/stocks100.db  # add the market leg
C=configs/slot_momentum.toml
uv run daytrader --config $C backtest data/stocks100.db                                          # rule
uv run daytrader --config $C --set strategy.slot_momentum.benchmark=true backtest data/stocks100.db  # benchmark
```

* **SPY must be in the same store**, fetched with the same feed, adjustment and dates;
  the store refuses anything else. It's the market leg and is never traded.
* **A $1M research account** (`[paper] starting_cash` in the config). The benchmark holds
  ~100 positions of ~1% each; at $25k that's ~$250 each, and whole shares would distort
  the equal weights. Compare the two runs by return %, profit factor and average R, not
  $ per trade.
* **The slot is fixed on purpose.** Don't try all 13 half-hour slots and report the
  winner; that's fitting noise. The slot isn't a setting.
* On a 100-symbol store the "top 100" is every symbol, so the universe selects nothing,
  and today's liquid names carry survivorship bias. The first trade needs a month start
  with 20 sessions before it (about February, for data starting in January).
* Every fill pays 2 bps slippage (entry and exit), so the slot has to earn more than
  about 4 bps per trade before costs to break even.
* The −2% daily loss kill switch applies to both runs. A full basket held for half an
  hour can trip it.

### A. Participation momentum (`participation_momentum`)

Idea: a morning move made on far more trades than usual is more likely to keep going
than one made on thin trading. Each day:

1. **Universe:** S2's filter (prior close ≥ $5, 20-session median dollar volume ≥ $25M).
   `ignored_symbols` (default `["SPY"]`, kept in the store for other strategies) and the
   excluded symbols are never picked.
2. **10:00** (decided on the 09:59 close): the 09:30–09:59 window must be complete (30
   bars). Morning return = 09:59 close / 09:30 open − 1, and must be > 0.
3. **Participation:** that window's trade count must be ≥ 2× its average over the same
   window in the previous 20 sessions (all 20 needed). The 09:59 close must also be above
   the session VWAP so far.
4. **Buy the 5 highest morning returns**, 20% of equity each, with the stop at the
   window's low. No take-profit: they're flattened at 15:55.

**Benchmark:** `participation_filter=false` buys the 5 highest positive morning returns
without the trade-count and VWAP conditions. Everything else is the same.

```sh
# needs trade counts: a format 2 store (fetched after 322159a)
uv run daytrader fetch --symbols AAPL,...,SPY --start 2025-01-01 --end 2026-12-01 --out data/stocks101_v2.db
C=configs/participation_momentum.toml
uv run daytrader --config $C backtest data/stocks101_v2.db                                   # rule
uv run daytrader --config $C --set strategy.participation_momentum.participation_filter=false \
  backtest data/stocks101_v2.db                                                              # benchmark
```

* **Trade count = prints, not orders.** One order can fill as many trades, and real order
  counts need order-book data Alpaca doesn't sell historically. SIP counts (backtests)
  are many times IEX counts (live paper), so the 2× threshold only means something on the
  feed the baseline came from.
* **No trade counts, no run.** On a format 1 store or an old CSV the rule stops with an
  error; it doesn't silently trade without the filter. The benchmark runs on any data.
* It holds about 6 hours, not half an hour, so the ~4 bps of slippage per round trip is a
  much smaller share of a typical move than in S1 and S3.
* On the random-walk `demo` the rule takes **0 trades**: synthetic trade counts never
  double. With `min_relative_trades=1` it trades and shows no consistent edge (PF 0.81–1.13
  over 4 seeds), as it should.

## Architecture

```
Bars ─► Engine ─► Strategy (bars → Signal, no I/O)
  ▲         │
  │         ├──► RiskManager (size, kill switch, PDT, entry window, operator pause)
  │         │
  │         ├──► Broker protocol ─► PaperBroker  (backtest + paper trading)
  │         │                    └► WebullBroker (TODO, live)
  │         └──► Journal (SQLite: decisions, trades, events) ◄── read-only ── MCP server
  │                                                                            │
  │   control inbox (<journal>.control.db) ◄── pause / resume / flatten_all ───┘
  │       └─► applied by the paper session once a tick
  CSV file | .db bar store | synthetic | Alpaca REST (fetch) | Alpaca WebSocket (paper)
```

* **One engine for all modes.** Backtest, paper and live differ only in the bar source
  and the `Broker` implementation.
* **Brackets live at the broker.** Stop and target are submitted with the entry, so a
  crashed bot still has protected positions.
* **Paper fills lean pessimistic.** Entries and flatten exits fill at the next bar's open,
  market fills pay slippage, and a bar that touches both stop and target counts as a stop.
  Entries are limits 0.1 R past the signal price (`entry_limit_r`), and size assumes the
  fill is at that limit and pays both commissions, so a stop-out from the limit loses at
  most the per-trade risk. That is *planned* risk: an open that gaps through the stop
  loses more. An entry filled inside a bar can't take profit on that same bar (its stop
  can still hit).
  Resting limits (take-profits, an entry limit the open missed) fill only when price
  trades through them by a tick, not on a touch.
* **Order-independent minutes.** Bars are processed a whole minute at a time, decided at the
  minute's end. A minute closes once every held symbol has reported (or 2 bar-minutes pass).
  In `paper`, the wall clock is the authority: every bar already received is ingested
  first, then minutes more than 75 s old are closed (with or without bars), and the EOD exit
  is requested on time even if the feed is silent. A bar arriving after its minute closed,
  for a symbol that was exposed **during that minute** (even if it's flat now), makes the
  run **INCOMPLETE**, as does any position still open at the end: the verdict never says GO
  when the true P&L is unknown.

## Risk defaults (`config.toml`)

| Rule | Default |
|---|---|
| Risk per trade | 0.5% of equity, sized from the entry limit (0.1 R worse than the signal), both commissions included |
| Max notional per position | 25% of equity |
| Daily loss kill switch | −2% → stop for the day, market exits on the next bars |
| Max open positions / trades per day | 2 / 4 |
| Entry window | decided 09:35:00 – 15:44:59 ET, must fill within 2 min (`entry_ttl_minutes`) or it's canceled |
| Flatten everything | decided at 15:55:00 ET (end of the 15:54 bar), fills on the 15:55 bar |
| Shorting | off |
| PDT guard | max 3 day trades / 5 business days when equity < $25k |
| Excluded symbols | `WMT` (symbols the bot must never trade) |

Unknown config keys are errors, so a typo can't silently loosen a risk limit.

## Known simplifications

* Cash-account settlement (T+1) is not modeled; use a margin account or keep size small.
* Intrabar order of high/low is unknown; the stop-first assumption is deliberate.
* No buying-power check: several positions can add up to more than equity unless
  `max_position_pct` x `max_open_positions` <= 100.
* Pending (unfilled) entries are not persisted: a crash drops them, which is the safe side.
* Starting the paper session after 09:45 ET means no ORB trades that day (no opening range).
* The market calendar lists one-off closures from 2001 on; early-close rules are checked
  against the 2025 and 2026 NYSE calendars only.

## Roadmap

1. (done) Core engine, paper broker, risk manager, ORB strategy, backtests
2. (done) Alpaca history (`fetch`) and live paper trading (`paper`)
3. Backtest ORB on a year+ of real data with `walkforward`; tune or replace it until the
   out-of-sample verdict says GO. **First real run (AAPL, MSFT, NVDA, AMD, META, 2025-01
   to 2026-12, 3×3 grid): NO-GO.** 316 out-of-sample trades, PF 0.75, −$7.74 per trade.
   That run predated the validation-review fixes. **Re-run on the fixed engine
   (`run_research.sh`): still NO-GO**: 5 symbols PF 0.91 (212 trades), 100 symbols PF
   0.83 (235). Both are capped by the PDT guard. Research strategies 1 (PF 0.52, no
   better than its benchmark), 2 (PF 1.11 vs 1.00) and 3 (PF 0.79 vs 0.75; costs are
   the whole loss) are NO-GO too. 4 and 5 are paused; three simpler momentum strategies
   (A, B, C) are next. The `.db` bar store held a 100-symbol walk-forward at 43 MB peak.
   Results, state, specs and data blockers: `HANDOFF_STRATEGIES.md`.
4. (done) MCP server: `status`, `pnl`, `pause`, `resume`, `flatten_all` (`daytrader mcp`)
5. `WebullBroker` adapter, then tiny-size live trading with every kill switch on
6. Optional: once-a-day LLM journal review (a few thousand tokens per day)
