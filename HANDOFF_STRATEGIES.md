# Handoff: research strategies (state as of `4b36e8b`, 2026-12-29)

The current-state document. The other `HANDOFF_*.md` files are earlier rounds of independent
review of the engine (validation, recheck, responses), kept for their history.

Verify, don't trust: every claim below can be checked with `uv run pytest -q` (301 pass,
about 8 s) and the commands quoted.

---

## 1. Ground rules

- **Paper only.** No live broker exists and none is in scope. A backtest result is a
  reason to paper-trade, never approval to trade money.
- **Papers motivate testing; they prove nothing about these adaptations.** Minute bars,
  this fill model and these costs are not what the cited studies measured.
- **Every strategy must beat its own benchmark** on unseen data, not just make money.
- **GO** (from `metrics.verdict`) needs 100+ trades, positive expectancy, PF >= 1.3, and a
  complete run (no unresolved positions or late bars on held symbols).
- **Workflow:** one strategy per commit, pushed, with the README section, a
  `configs/<name>.toml` and tests in the same commit.

## 2. Where things stand

| Item | State |
|---|---|
| Plain ORB (`orb`, the original) | **NO-GO** on real data: 5 symbols, 2025-01 to 2026-12, walk-forward 3x3 grid: 316 OOS trades, PF 0.75, -$7.74/trade, 10.4% DD. The best setting changed nearly every window. Run on `39faf07`, 13 commits **before** the validation fixes (continuous-account walk-forward, commission-aware sizing...): direction stands, exact numbers need a re-run. |
| Strategy 1 `spy_momentum` | Implemented, tested (`421c587`). **Never run on real data.** |
| Strategy 2 `rvol_orb` | Implemented, tested (`4b36e8b`). **Never run on real data.** |
| Strategy 3 slot momentum | Not started. Spec in section 5. |
| Strategy 5 reversal | Not started. Blocked on data (quotes, earnings, halts). |
| Strategy 4 pairs | Not started. Needs a separate two-leg simulator; blocked on data (industry, borrow). |
| Scaling past a handful of symbols | **Not possible yet**: everything is loaded into memory (section 6). |

Commits since the validation round: `56d5dee` (strategy support), `421c587` (S1),
`4b36e8b` (S2). The ORB walk-forward output is in the README roadmap.

## 3. What the engine gives a strategy

All in `src/daytrader/`. Read `strategies/base.py`, `models.py`, `engine.py`.

- **`Strategy.on_minute(bars)`**: called once per closed minute with every symbol's bar
  for that minute, so a strategy can rank across symbols. Called for **every** minute,
  including after the 15:55 EOD flatten (signals then are dropped). Before `421c587` the
  last five minutes were invisible, so no strategy could know a prior close.
  `PerSymbol` adapts a one-symbol-at-a-time strategy (ORB uses it).
- **`Signal`** fields beyond entry/stop/target:
  - `exit_at`: a scheduled market exit. It's requested at that decision time and fills at
    the next bar's open. It's persisted, so a restarted paper session still exits.
  - `size_pct`: equal-dollar size (percent of equity, capped by `max_position_pct`)
    instead of risk-based size. `stop` is then only protective.
  - `target_r`: the take-profit is set at fill time, `target_r` x fill-to-stop.
  - `no_target(side)`: no take-profit (a scheduled-exit strategy).
- **Registry**: `strategies/__init__.py` `STRATEGIES`; each strategy has a frozen,
  validated config dataclass and a `Settings` field. `[strategy] name` picks one.
- **`--set SECTION.KEY=VALUE`** (repeatable) overrides any setting with the same checks as
  the TOML file. Benchmarks are run this way, so there is one config file per strategy.
- **`strategies/universe.py`** (point-in-time, from bars already seen):
  - `SessionSeries(n)`: one value per symbol per trading day. `window()` returns values
    only if they cover **exactly** the previous n trading days. A gap gives None, never
    older days.
  - `DailyLiquidity(n)`: prior close and median daily dollar volume (sum of close x
    volume over the minute bars).
- **`market.et(day, wall)`**, `trading_day`, `session_close` (early closes),
  `business_days_back`.
- `fetch --adjustment raw|split|dividend|all` (default `split`; use `all` when prices are
  compared across days).

Fill model (unchanged, see README "Architecture"): entries are limits 0.1 R past the
signal, filled at the next bar's open or later. Slippage applies to market fills, stops
are checked before targets, and resting limits must trade through by a tick. **Checked:** the
"intrabar entry exits at an earlier open" case flagged with the strategy list does not
reproduce. A requested exit can't fill on a bar that started before the request
(`brokers/paper.py` `_exit_due`), and a mid-bar fill can only be stopped on that bar.

## 4. Strategies 1 and 2 (done): how to run them

The README sections "1." and "2." under "Research strategies" have the full rules and
commands. Things to know:

- **S1** decides at 10:00 from the 09:59 close vs the prior session's final-minute close,
  and buys at the 15:30 open. It exits at 15:55 or (to-the-close variant) the 15:59 open;
  closing-auction fills aren't modeled. Early-close days and missing prices are skipped.
  It has a 2% protective stop the paper doesn't. **Fetch SPY with `--adjustment all`.**
  Run all three: rule, benchmark (`require_positive_morning=false`), to-the-close.
- **S2** needs 20 sessions of history before its first trade and SIP volume (fetch
  default). On the random-walk `demo` it takes 0 trades, because synthetic volume never
  doubles. Checked: lowering the RVOL threshold gives 117/33/3 trades at 0.5/1.2/1.5.
- Both configs turn the PDT guard off to measure the rule. A real account under $25k
  gets 3 day trades per 5 days.

## 5. Remaining strategies: the agreed specs and what's in the way

Build order: **3, then 5, then 4.**

### Strategy 3: same-time-of-day momentum (Heston, Korajczyk & Sadka 2010)

- **Universe:** at the start of each month, freeze the 100 common stocks with the highest
  median daily dollar volume over the preceding 20 sessions.
- **Signal:** one predetermined slot, 14:00-14:30. Score = each stock's mean return in that
  slot over the previous 20 full sessions minus SPY's mean return in the same slot. All 20
  observations are required.
- **Entry:** at 14:00, buy the 5 highest positive scores, equal dollars; unused slots stay
  in cash. **Exit:** first price at or after 14:30. No re-entry.
- **Benchmark:** equal-weight the eligible universe over the same half-hour.
- **Do not** try all 13 half-hour slots and report the winner.

Implementation notes and open issues:
- Slot return = 14:29 close / 13:59 close - 1. The entry decision is at the end of 13:59
  (fills at the 14:00 open); `exit_at` 14:30 fills at the 14:30 open.
- **"Full sessions" vs `SessionSeries`:** early-close days (13:00) have no 14:00 slot, and
  `window()` demands consecutive trading days. So it needs a variant that counts only
  full sessions, or one early close breaks every score for 20 days.
- SPY must be in the data but never traded or ranked (it's the market leg).
- **Benchmark as trades is awkward:** 100 positions at ~1% of $25k is about $250 each,
  and whole-share rounding distorts it. Probably compute the benchmark as a return series
  (mean slot return of the eligible universe, same costs) rather than 100 paper trades.
  Decide before building.
- "Freeze monthly" needs the universe chosen on the month's first session from data
  before it.

### Strategy 5: short-horizon reversal

- **Universe:** S3's monthly top-100. **Signal:** at 11:00, each stock's 10:30-11:00 return
  minus SPY's. **Entry:** buy the 5 worst only if the residual is <= -0.75%, equal dollars.
  Skip a stock with a halt in the signal interval or earnings that day (known before
  entry). **Exit:** 11:30. One basket a day, no averaging down.
- **Benchmark:** the same half-hour in the eligible universe.
- **Must use executable prices:** buy at the ask, sell at the bid. If it works on trade
  prices but not on quotes, reject it.

**Blockers (not verified available):**
- **Bid/ask quotes.** Alpaca has a historical quotes endpoint; free-plan access, history
  depth and size (quotes are much larger than bars) are unverified. Without quotes, the
  only option is a `slippage_bps` stress test, which **cannot** satisfy the spec.
- **Earnings calendar, point-in-time.** Alpaca doesn't provide one. Needs a source that
  shows what was *known* before each date.
- **Halts.** No halt feed. Proxy: require every minute bar in 10:30-11:00 to be present.
  That's not the same thing and must be labeled as a proxy.

### Strategy 4: pairs (Gatev, Goetzmann & Rouwenhorst 2006, a longer horizon)

- **Pairs:** on each month's first session, from the previous 120 sessions, within each
  industry, normalize daily closes to 1 and take the smallest sum of squared differences.
  Freeze for the month.
- **Signal:** synchronized 5-minute closes, spread = log A - log B, z against the previous
  20 sessions of 5-minute spreads (current bar excluded). Skip zero-variance or stale pairs.
- **Entry 10:00-14:30:** z crosses +2: short A, buy B (equal dollars). Below -2: reversed.
  **Exit:** |z| <= 0.5, |z| >= 3.5, or 15:55. If one leg can't fill, cancel or unwind the
  other and journal the cost.

**Not buildable in the current engine.** Two independent orders aren't a hedge; the
engine has no paired position, joint fill or failed-leg unwind. Plan: a separate offline
simulator (`daytrader pairs ...`) with explicit two-leg fills, short-borrow fees and
failed-leg handling. Don't route it through `Engine`/`RiskManager`.

**Blockers:** industry classification (not in Alpaca; SEC EDGAR has SIC codes but they're
current, not point-in-time), historical borrow availability and fees (Alpaca's
`easy_to_borrow` is current only), and `allow_short` is off everywhere today.

## 6. Data at scale: "can we train on 5 symbols and run on all?"

**No.** Two separate problems:

1. **The method.** These are fixed rules, not a model being trained. Walk-forward only
   picks a few parameters. What doesn't transfer from 5 mega-cap tech stocks to "all
   symbols" is the *evidence*:
   - **Five correlated names are about one bet a day.** 316 trades is far fewer
     independent observations than it looks.
   - **Hand-picked winners.** Names chosen because they're big *today* bias every result
     upward (survivorship and selection).
   - **S2, S3 and S5 are cross-sectional.** The universe *is* the strategy: "top 10 by RVOL"
     or "5 worst of 100" means nothing on 5 symbols. They need the broad universe in the
     data even to run as specified.
   - Behavior differs by size, price, liquidity and sector, so results on AAPL say little
     about a $20 small cap.

   Test on the universe you'd trade, and hold out data nothing was tuned on: a date range
   (for example the last 6 months, untouched until the end) and ideally a disjoint set of
   symbols.

2. **The plumbing.**
   - **Memory:** `fetch` and `load_csv` build one in-memory list. Measured **264 bytes per
     `Bar`**. Your 5-symbol file is about 186k bars per symbol, so 500 symbols over the same
     23 months is about 93M bars, roughly **25 GB of RAM** (and a ~6 GB CSV).
   - **Fix needed before S3/S5 on real data:** stream bars instead of holding them. For
     example, one file per symbol (or SQLite keyed by time) merged in time order with
     `heapq.merge`, and fetch writing incrementally per symbol so a failure can resume.
     Walk-forward re-reads the stream per window instead of holding a list.
   - **Point-in-time universe:** there's no list of what was listed and liquid on each past
     date. Fetching today's top 500 builds in survivorship bias. Alpaca's asset list is
     current; whether it serves bars for delisted tickers is unverified.
   - Fetch time: rate-limited pagination (10k bars a page). Expect tens of minutes to hours
     for hundreds of symbols; check Alpaca's current free-plan limit.

## 7. Recommended next steps

1. **Run S1 and S2 on real data now.** S1 needs only SPY (small); S2 is meaningful on a
   few dozen liquid names, with the survivorship caveat stated. Re-run the ORB
   walk-forward on current `main` so the baseline matches the fixed engine.
2. **Streaming data path** (section 6) before anything with 100+ symbols.
3. **S3**, with the full-session series variant and a decision on how to compute the
   benchmark.
4. **S5** only after historical quotes are confirmed (otherwise it can't meet its spec),
   plus an earnings source.
5. **S4** last, as a separate two-leg simulator, after industry and borrow data are found.
6. Reserve a final date range that **no** strategy is tuned on, and judge all of them there
   once.

## 8. Gotchas

- **Paper vs backtest volume:** history is SIP; live paper streams IEX, a few percent of
  volume. Dollar-volume floors and RVOL won't match. A paper session also starts with no
  history, so S1 can't see yesterday's close and S2 needs 20 sessions; nothing warms them up.
- **No buying-power check**, and no fractional shares.
- **PDT** is enforced by default (3 day trades per 5 days under $25k); research configs turn it
  off and say so.
- **Calendar:** one-off closures listed from 2001; early-close rules checked against 2025-26.
- Bars are regular-session only; there is no pre-market or closing auction.
- **Lint:** `uvx --index-url <walmart pypi> --native-tls ruff check src tests` reports 35
  findings. Nearly all are I001 import order in tests (the local `helpers` module is sorted
  as third-party), plus a few B008/C408/UP017/SIM117/PLR0402/PYI034. Mostly pre-existing and
  not fixed yet; 29 are auto-fixable. Worth one separate cleanup commit.
