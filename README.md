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

Alpaca is the **data source** for backtests, and for `paper` either the data source only
(`--broker sim`, the default: fills simulated by the built-in PaperBroker, nothing sent
anywhere) or also the broker (`--broker alpaca`: real orders on your Alpaca **paper**
account, filled by Alpaca, visible in its dashboard). Nothing here can reach a live
account: the trading URL is fixed to `paper-api.alpaca.markets`.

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

**Warm-up.** Before streaming, `paper` fetches the 50 sessions before today
(`--warmup-days`, 0 = none) from the **same feed** as the stream and shows them to the
strategy with orders off, so lookbacks are full on the first live minute: S2 (`rvol_orb`)
needs 20 sessions of opening volume and a prior close, and without this it would sit out
its first four weeks. The bars are cached in `data/warmup/` (one file per day, older ones
deleted), so a restart the same day doesn't refetch; only the symbols of the current run
are replayed, whatever an earlier run cached. 100 symbols take a minute or two:
start by 09:20 ET.

**Alpaca paper orders (`--broker alpaca`).** Each approved entry is a day limit order
(next bar or nothing: canceled at the next minute if unfilled; a partial fill keeps its
shares). Once it fills, an OCO order holds the stop and the take-profit at Alpaca, the
target recomputed from Alpaca's fill price; until then (seconds) the shares are
unprotected. Time exits, the 15:55 exit, halts and operator flattens cancel the OCO and
sell at market. Alpaca's fills are the record: entry and exit prices and times come from
its orders, polled every few seconds. Sizing stays on the session's own budget
(`paper.starting_cash`, $25k, plus closed P&L), not on the paper account's equity, so
sizes match the backtests. At start the session refuses an account that can't trade or
already holds one of its symbols, cancels leftover entry orders, and warns below $25k of
account equity (Alpaca then applies the day-trading limit: keep the paper account at its
default $100k). Ctrl-C leaves open positions at Alpaca with their stop and target (day
orders: they expire at 16:00); restart to manage them and to exit at 15:55. The journal
(`data/alpaca_paper.db` by default) is stamped `alpaca-paper` and never mixes with
simulated fills. Unverified against the real API from this repo: the order shapes follow
Alpaca's documented v2 orders API.

**Auto-stop and auto-start.** `paper --stop-after 16:05` ends the session by itself once
the ET clock is past 16:05 and nothing is open (no position, no pending entry); if
something is, it keeps running, keeps requesting the exit and warns once a minute until it
is flat. On a day the market is closed it exits at once. `./install_paper_s2_schedule.sh`
schedules `run_paper_s2.sh` (which uses `--stop-after 16:05`) every weekday at 08:50 ET;
`--uninstall` removes it. Install it on **one** machine: two sessions would trade the
same paper account.
* **macOS:** a launchd job, in your Mac's local time. The Mac must be awake then: a job
  launchd runs late, after 09:30 ET, has missed S2's opening range and won't trade that day.
* **Linux** (an always-on box is the better host): two systemd user timers on New York
  time (systemd 235+), the session at 08:50 ET and `run_forward_s2.sh` at 16:30 ET, with
  lingering enabled so they run without a login. Stopping the service sends SIGINT, like
  Ctrl-C. Logs: `journalctl --user -u daytrader-paper-s2`. Needs `uv sync`, the `.env`
  keys, and `sqlite3` for the live-vs-replay table.

**Paper trading S2:** `./run_paper_s2.sh` runs the frozen `configs/rvol_orb.toml` on the
`run_research.sh` names plus SPY with Alpaca paper orders (`BROKER=sim` for simulated
fills), journal `data/paper_s2_alpaca_sip.db`, log in `results/`. It
uses the SIP feed, which is what every backtest used; live SIP is Alpaca's paid data plan.
`FEED=iex ./run_paper_s2.sh` runs on the free feed, but IEX volume is a few percent of the
tape, so S2's $25M dollar-volume floor and its RVOL see different numbers than in the
backtest: a test of the plumbing, not of the strategy (`paper` prints a warning).
`paper` subscribes once before the warm-up, so a key or plan problem (`409: insufficient
subscription` is live SIP on the free plan) fails in seconds, not after it.

**Forward test S2:** `./run_forward_s2.sh`, each evening after 16:20 ET, is the record:
SIP minute bars from a fixed first day (2026-12-31), both arms, replayed with
`backtest --paired --start` (earlier days in the file only warm the strategy). It is
free, and it uses the data the backtests used. With a live journal from
`run_paper_s2.sh` it also lists live and replay trades side by side, day by day. The
plan and its stop rule are in `HANDOFF_STRATEGIES.md` 2.7.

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
* **Warm-up:** every run builds a fresh strategy, so before it trades it is shown the
  `--warmup-days` (default 50) trading days before its first day, with orders off. Its
  lookbacks (20-session baselines, S3's monthly universe) are then as full as in one
  continuous replay; without this, a 20-day test span of a 20-session strategy never
  trades. A test checks that warmed test spans trade exactly like a continuous backtest.
* **`--paired`** (research strategies): each window's chosen setting also trades the test
  span as its benchmark, in a second account from the same cash. The report then adds the
  paired comparison (below). The benchmark switch can't be a `--grid` axis: it isn't a
  setting to tune.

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

**Compare with `--paired`, not two verdicts.** `backtest --paired` (and `walkforward
--paired`) runs the rule and its benchmark on the same days from the same starting cash,
after the same costs, and reports each arm's return, trades, days invested, turnover and
exposure, plus the mean daily net-return difference with its t-statistic and two 95%
Student t intervals: one treating days as independent, one from 5-day blocks (a difference
that persists for a week isn't five independent observations; a trailing partial block
counts, and fewer than 10 blocks is NOT ENOUGH DATA). A third interval compares the rule
with the benchmark **scaled to the rule's exposure** (capital-time: notional × the share of
the session held; the rule's ÷ the benchmark's): a rule that rarely trades otherwise
"beats" a benchmark that loses its costs every day just by sitting in cash. The scale is
estimated from the same days, so that interval resamples whole blocks and refits it each
time; a benchmark with no exposure has no match. Its verdict is RULE BEATS BENCHMARK only
if all three intervals are above zero, with 100+ rule trades on the compared days, 20+
matched days and complete data. Intervals on opposite sides of zero are CONFLICTING; an
arm that never invested is NOT ENOUGH DATA. A trade held across sessions
(a missed EOD exit) in either arm makes it INCOMPLETE: its P&L can't be dated in an
intraday comparison. `backtest --against strategy.NAME.KEY=V` (repeatable) pairs the rule
with that variant instead of the benchmark, e.g. one ablation against another. A plain verdict is labelled **GO (absolute)**: on a market where
everything rises, the rule and "buy everything" both print GO, and the difference is zero.
Don't pass the benchmark `--set` with `--paired`; it runs both arms itself.

Entries in every research config are **next bar or nothing** (`entry_ttl_minutes = 1`):
the order fills at the next bar's open, or at its limit inside that bar, or expires. It
never fills later at a worse time, and never after the signal's own scheduled exit.

### 1. SPY last-half-hour momentum (`spy_momentum`)

Motivated by Gao, Han, Li & Zhou (2018), *Market intraday momentum*. On full-length
sessions, if SPY's 10:00 price (the 09:59 close) is above the prior session's final-minute
close, buy at 15:30 (decided on the 15:29 close, fills at the 15:30 open) and exit at 15:55.
Early-close days, and days missing either price or the 15:29 bar, are skipped: a late bar
never moves the entry later. Equal-dollar size (`size_pct`), with a 2% protective
stop that the published rule doesn't have.

```sh
uv run daytrader fetch --symbols SPY --start 2016-01-01 --end 2026-12-01 --adjustment all --out data/spy.csv
C=configs/spy_momentum.toml
uv run daytrader --config $C backtest data/spy.csv --paired                          # rule vs benchmark (every day)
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
   sessions ≥ $25M. Both come from bars already seen, regular session only. Dollar volume
   is the sum of close × volume over the day's minute bars. The prior close is the close
   of the session's final minute (15:59, or 12:59 on early-close days); a session whose
   bars stop early has none.
2. **09:35:** exactly the 09:30–09:34 bars must be present (a pre-market bar never counts
   toward them), and the 09:34 close must be above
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
uv run daytrader --config $C backtest data/stocks.db --paired                          # rule vs benchmark
```

* **The symbols you fetch are the universe.** There's no historical membership list, so a
  list of names that are liquid *today* carries survivorship bias, and "top 10" means
  little on 5 symbols. Use a broad list of common stocks (no ETFs).
* **Volume depends on the feed.** The $25M floor and the RVOL baseline assume SIP
  (consolidated) volume, which is the fetch default. Live paper trading streams IEX,
  only a few percent of total volume, so IEX dollar volume won't pass $25M. A paper
  session also starts with no history, so it needs 20 sessions before its first trade.
* **The $5 floor is on the data's prices.** The fetch default is split-adjusted, so before
  a later split the floor compares against the adjusted price, not what the stock traded
  at that day (dollar volume is unaffected). For a nominal floor, fetch with
  `--adjustment raw`.
* The config caps each position at 10% of equity, so 10 positions can't exceed 100%
  (the paper broker has no buying-power check).
* On the random-walk `demo` the rule takes **0 trades**: synthetic volume never doubles.
  The benchmark does trade there.

### 3. Same-time-of-day momentum, 14:00–14:30 (`slot_momentum`)

Motivated by Heston, Korajczyk & Sadka (2010), *Intraday patterns in the cross-section of
stock returns*: a stock's return in a half-hour slot tends to repeat in the same slot on
later days.

1. **Universe:** on each month's first session, freeze the 100 symbols with the highest
   median daily dollar volume (regular session, above zero) over the previous 20
   sessions. SPY and the excluded symbols are never in it. If the month's first session isn't in the data, that month has no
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
uv run daytrader --config $C backtest data/stocks100.db --paired                                 # rule vs benchmark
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
   bars), today and in each of the previous 20 sessions. The rule's baseline needs that
   history, and the benchmark requires it too, so both arms choose from the same
   stock-days. Morning return = 09:59 close / 09:30 open − 1, and must be > 0.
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
uv run daytrader --config $C backtest data/stocks101_v2.db --paired                          # rule vs benchmark
# ablations, to see which half does the work: the full rule against each half alone
uv run daytrader --config $C backtest data/stocks101_v2.db --against strategy.participation_momentum.use_vwap=false
uv run daytrader --config $C backtest data/stocks101_v2.db --against strategy.participation_momentum.use_trade_count=false
# or ./run_ab.sh: checks the store, then runs A and B with these comparisons
```

* **Trade count = prints, not orders.** One order can fill as many trades, and real order
  counts need order-book data Alpaca doesn't sell historically. SIP counts (backtests)
  are many times IEX counts (live paper), so the 2× threshold only means something on the
  feed the baseline came from.
* **No trade counts, no run.** On a format 1 store or an old CSV the rule stops with an
  error; it doesn't silently trade without the filter. Only the fields a condition uses
  are required (`use_trade_count=false` runs without trade counts, `use_vwap=false`
  without VWAP), and ignored or excluded symbols are dropped before their data is read.
  The benchmark runs on any data.
* It holds about 6 hours, not half an hour, so the ~4 bps of slippage per round trip is a
  much smaller share of a typical move than in S1 and S3.
* On the random-walk `demo` the rule takes **0 trades**: synthetic trade counts never
  double. With `min_relative_trades=1` it trades and shows no edge, as it should: PF
  0.92, 0.88, 0.69, 0.63 (255, 239, 237, 228 trades) for `demo --symbols
  AAPL,MSFT,NVDA,AMD,META --days 250 --seed 1` to `--seed 4`, with `--config
  configs/participation_momentum.toml --set
  strategy.participation_momentum.min_relative_trades=1`.

### B. Big-print momentum (`big_print_momentum`)

Idea: when the average trade size (shares per trade) rises well above normal while the
price rises, large buyers may be working an order; follow them. A's universe, 10:00
window, sizing, stop and exit (shared code, `strategies/morning.py`). Only the filter and
the ranking differ:

* **Filter:** average trade size over 09:30–09:59 (the window's volume ÷ its trades),
  divided by its average over the same window in the previous 20 sessions, must be ≥ 1.5.
  There's no VWAP condition.
* **Rank:** by that ratio, highest first (A ranks by morning return). The ablation
  `rank_by=return` keeps the threshold but ranks by morning return, so the threshold's
  effect and the ranking's can be told apart.

**Benchmark:** `size_filter=false` ranks the same up-morning candidates by morning
return. That's **the same picks as A's benchmark**, so one benchmark run serves both
(a test checks they match).

```sh
C=configs/big_print_momentum.toml
uv run daytrader --config $C backtest data/stocks101_v2.db --paired                        # rule vs benchmark (= A's)
uv run daytrader --config $C backtest data/stocks101_v2.db --against strategy.big_print_momentum.rank_by=return  # ranking alone
```

* **A big average can be one block trade.** A single prearranged cross moves the average
  with no buying pressure behind it. Minute bars can't tell the two apart.
* Needs trade counts from a format 2 store, otherwise the rule stops with an error; VWAP
  is never read. The SIP vs IEX caveat is the same as for A.
* On the random-walk `demo` the rule takes 0 trades (synthetic trade size is nearly
  constant). With `min_size_ratio=1` it shows no consistent edge: PF 1.12, 0.79, 0.66,
  0.71 (310, 306, 314, 306 trades), same symbols, days and seeds as A, with `--config
  configs/big_print_momentum.toml --set strategy.big_print_momentum.min_size_ratio=1`.

### C. Market-regime trend (spec frozen, not built)

Idea: a stock's morning trend is more likely to continue when the whole market is trending
the same way. No code, config or result exists yet. The spec is frozen here so that the
result can't shape it:

1. **Universe:** A's (prior close ≥ $5 from the final minute, 20-session median dollar
   volume ≥ $25M, `ignored_symbols` and excluded symbols never picked).
2. **10:30** (decided on the 10:29 close; completed bars only): the 09:30–10:29 window
   must be complete (60 bars, each with VWAP). **Return anchor: the 09:30 open.** Day
   return = 10:29 close / 09:30 open − 1, ≥ 1%, so the overnight gap isn't counted
   (A and B use the same anchor). The 10:29 close must be above the stock's session VWAP
   (sum of bar VWAP × volume / volume over the window).
3. **Gate:** SPY's 10:29 close above SPY's session VWAP over the same window.
4. **Buy the 5 highest day returns**, 20% each. Stop at the stock's 10:29 session VWAP
   (below the entry by rule 2). Entry next bar or nothing: it fills on the 10:30 bar or
   expires, and nothing enters after 10:30. Flat at 15:55.

**Benchmark:** the same basket without the gate (rules 1, 2 and 4). **Missing SPY data**
(no complete SPY window, SPY without VWAP, or zero total SPY volume, which leaves its
VWAP undefined) is not a bearish regime: neither arm enters
that day, and the run reports how many days were skipped for it. So the arms differ only
in the gate's value, never in data coverage.

**Before any verdict,** a matched-basket acceptance test: on a gate-on day the rule's
picks equal the benchmark's; on a gate-off day the rule holds nothing and the benchmark
holds that basket; on a missing-SPY day both hold nothing and the day is counted.

### D. Scalp: volume-burst continuation (`burst_scalp`)

Idea: a one-minute up move on several times the stock's recent volume, above its session
VWAP, carries on for a few minutes. Buy it, get out fast. Each minute from the 09:45 bar to
the bar ending 11:30:

1. **Universe:** S2's filter (prior close ≥ $5, 20-session median dollar volume ≥ $25M);
   `ignored_symbols` (SPY) and excluded symbols never traded.
2. **Signal bar:** up ≥ 0.1% on its own open, close above the session VWAP so far, low
   ≥ 0.15% below the close (the stop must be bigger than the costs), and **volume ≥ 3× the
   average of the symbol's 15 bars just before it** today (all 15 present).
3. The minute's signals are ranked by bar return; a symbol can't signal again for 10
   minutes. The risk limits (4 open, 20 trades a day) decide how many fill.
4. **Long 25% of equity**, entry next bar or nothing. Stop at the signal bar's low,
   take-profit 1R from the actual fill, and a **time stop: out at the open 5 minutes after
   entry**. Whatever comes first.

**Benchmark:** `burst_filter=false`, the same bars without the volume condition.

```sh
C=configs/burst_scalp.toml
uv run daytrader --config $C backtest data/stocks100.db --paired      # any store: no trade counts needed
```

* **Costs dominate.** About 4 bps of slippage per round trip against a 15–30 bps stop. At
  1R, break-even needs roughly a 57–63% win rate before any edge.
* **Minute bars are a crude scalping tool.** No spread, queue or intrabar path: entries
  fill at the next bar's open (or the limit inside it), never on the signal bar, and a
  bar that touches both stop and target counts as the stop.
* On a 120-day, 5-symbol random walk (`synthetic_bars([AAPL,MSFT,NVDA,AMD,META], 120,
  seed=1)` saved as a CSV) the rule makes **2 trades** (synthetic volume barely spikes)
  and the benchmark 1,938 (−14.32%, all costs). Paired: NO EVIDENCE, as it should be. At
  `min_relative_volume=1.5` the rule makes 1,029 trades, −5.61%, still NO EVIDENCE at
  equal exposure. It's the run that showed the paired verdict needed the exposure check.

See the [six-strategy review](HANDOFF_STRATEGIES_REVIEW.md) for reported results, replayed
counterexamples and the checks needed before comparing these strategies on unseen dates.

## Daily strategies: holding for days to months (`daily`)

None of the intraday rules beat its benchmark. The two best-documented effects in equity
markets work on a longer clock, so `daily` is a separate, much simpler simulator
(`src/daytrader/daily/`): one bar per symbol per day, long only, positions held overnight.

* **Timing.** After each close the strategy sees history through that close and may set
  target weights. They trade at the **next day's open**, never at the close they were
  decided on. Sells first, then buys, fractional shares, never on margin.
* **Costs.** `paper.slippage_bps` per side on every fill (default 2), no commission.
* **Rebalances are explicit.** A strategy returns target weights to rebalance (momentum
  every month end, even to the same names: drifted weights go back to equal) or nothing to
  hold; trend instructs only when its signal changes. Weights drift between rebalances.
* **Gaps.** A symbol without a bar on the trading day can't trade: that part of the
  instruction stays outstanding and is retried at its next open, until a new instruction
  replaces it. `daily` prints a WARNING for any instruction that never executed and any
  position still marked at an old close at the end. Two bars for one symbol on one day
  (minute data passed as daily) is an error.
* **Missing inputs aren't decisions.** Trend averages the last 200 closes that exist
  within 220 sessions (one missing close costs one day, not 200); days with no usable
  average are held and counted in a WARNING. Vol-managed momentum needs every pick and 90%
  of the basket to have 126 returns, else it keeps last month's scale (none at first: cash),
  never more risk for lack of an estimate.
* **Comparison.** Each strategy runs next to its benchmark from the same cash and costs.
  The paired block is the intraday one with 21-day blocks (monthly rebalances make
  differences persist), exposure = the invested fraction, and a year (252 days) minimum.

| Strategy | Rule | Benchmark |
|---|---|---|
| `momentum` | Cross-sectional 12-1 momentum (Jegadeesh & Titman 1993). On the last trading day of each month, every stock with a close today, 21 and 252 sessions ago, price ≥ $5 and 63-session median dollar volume ≥ $25M (with `universe_size` N: only the N most-traded that day) is scored by its return from 252 to 21 sessions ago (the latest month is skipped: it tends to reverse). Hold the top `top_n` (10), equal weight. | The same eligible stocks, all of them, equal weight, rebalanced on the same days. |
| `trend` | Hold SPY while its close is above its 200-day average, cash otherwise (Faber 2007). | Hold SPY from the same day (the first close with 200 days of history). |

```sh
# daily bars: a .csv (the .db store holds minute bars only); 'all' folds in dividends
uv run daytrader fetch --timeframe 1Day --adjustment all --symbols "$U,SPY" \
  --start 2016-01-01 --end 2026-12-01 --out data/daily.csv
uv run daytrader daily data/daily.csv --strategy momentum
uv run daytrader --set paper.slippage_bps=0 daily data/daily.csv --strategy trend --param sma_days=200
# or ./run_daily.sh: fetch once, both strategies at 2 and 0 bps
```

Read before trusting a number:

* **Hindsight universe.** `run_daily.sh` uses today's 100 names. Stocks that became big
  by 2026 mostly got there through long climbs, which is what momentum buys, so that run
  favours momentum by construction. Use the point-in-time universe below for any verdict.
* **Unverified:** whether Alpaca's daily open includes pre-market prints. If it does, the
  next-open fill is slightly optimistic for both arms.
* **The trend filter is a risk control, not a return engine.** Its published benefit is a
  smaller drawdown at a similar or lower return. "NO EVIDENCE" on the return difference
  with a much smaller max drawdown is the expected, and useful, outcome.
* **Fractional shares.** With whole shares, 1% of $25k in a $300 stock is zero shares,
  and the 100-name benchmark sat 28% in cash on the random walk below (the rule 12%).
* **Random-walk check** (100 names + SPY, 2,743 days, Gaussian daily returns, drift +3
  bps, sd 1.5%, seed 3, 2 bps): momentum +198.73% vs +115.48%, trend +0.68% vs −83.95%,
  both **NO EVIDENCE**. Holding 10 random names instead of 100 can make more by luck; the
  paired verdict doesn't call it skill.
* `--param` changes a strategy setting; `benchmark` can't be set, the benchmark always
  runs alongside. Don't tune: run the defaults once.
* **Volatility-managed momentum** (`--param vol_managed=true`, after Barroso &
  Santa-Clara 2015): at each month end the picks get w = min(1, vol(benchmark basket) /
  vol(picks)) of equity, both measured over the last 126 sessions, the rest in cash. Plain
  momentum ran at twice its benchmark's volatility for the same Sharpe; this asks whether
  it wins at the benchmark's risk. The paper scales a long-short factor to a fixed
  target; this long-only version targets the benchmark's current volatility and never
  levers up. `daily` prints the average fraction held. `./run_vol_momentum.sh` runs it on
  the point-in-time universe: full period, each half, 0 bps.
* `--start`/`--end` limit the measured days; days before `--start` only warm the
  strategy, and the account opens holding its latest target.

### Point-in-time universe (`daytrader universe`)

```sh
uv run daytrader universe --start 2016-01-01 --end 2026-12-01 --out data/universe.csv
uv run daytrader daily data/universe.csv --strategy momentum --param universe_size=100
# or ./run_universe.sh: build once (resumable), then the full period, each half, and 0 bps
```

1. **Assets:** every US equity Alpaca lists, active **and delisted**. Out: NYSE Arca and
   Cboe listings (ETFs), and names matching ETF/ETN/fund/warrant/unit/right/preferred/
   note/SPAC patterns or ETF issuers (iShares, ProShares, Direxion...). A heuristic:
   every decision is in `universe.assets.csv` for review. OTC stays in: a company that
   fell from Nasdaq to OTC is the loser a today's-winners list leaves out.
2. **Bars:** daily, `--adjustment all`, in batches of 100 saved under
   `universe.parts/`; rerun the same command to resume. A malformed bar is skipped and
   listed in `universe.json`, not fatal. A second, **unadjusted** fetch supplies each
   bar's as-traded close (`raw_close`): the $5 floor applies to the price that traded,
   not one a later split rescaled. The CSV is written under a temporary name and renamed;
   `universe.json` (with the CSV's byte size, checked on every read) is written last, so
   only a finished build has one.
3. **Pre-filter:** a stock is kept if its 63-session median dollar volume *ever* reached
   `--min-dollar-volume` ($50M). It looks at the whole period, but only drops stocks that
   could never have made the universe, so it can't leak the future, **if** the threshold
   is below every month end's cut-off. `daily` checks this and prints the lowest
   cut-off, with a WARNING if the file's pre-filter was above it, if any investable month
   end had fewer than N stocks (an underfilled month certifies nothing), or if the file
   has no as-traded closes.
4. **Selection:** with `universe_size=N`, each month end only the N stocks with the
   highest 63-session median dollar volume *as of that day* (price ≥ $5) are eligible,
   for the rule and the benchmark alike.

Still not handled: a ticker reused by another company is fetched under one symbol. It is
kept if any of its listings is a stock (an active ETF no longer hides a delisted common
stock) and marked in the `listings` column of `universe.assets.csv`, but Alpaca gives no
dates per listing, so the two histories can't be split; stocks Alpaca has no history for
are absent; and
delisting returns (the last move to zero) are missing when the final bars are.
Synthetic check: 801 symbols, 1.2M bars, 148 MB CSV: 12 s and 314 MB of memory for both
arms.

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
  loses more. An entry filled inside a bar takes profit on that same bar only when the
  bar's close is through the target (the close is the last trade, so the cross came after
  the fill) and the stop wasn't touched; a high through the target proves nothing, it may
  have come first. Its stop can always hit.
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
