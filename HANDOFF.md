# Handoff: independent review of `daytrader`

You are reviewing work done by another AI coding agent. Be skeptical: verify claims by
running the code and reading it, don't trust this document. Report findings as
**bug / risk / nit**, each with file:line and a suggested fix.

Repo: https://github.com/emricht32/daytrader (branch `main`, commits `20fe7f8`, `7d7eff9`)

---

## 1. What the owner asked for

- An **autonomous day-trading system**: it enters trades and attaches **stop-loss and
  take-profit** orders based on live market data.
- **Minimize LLM tokens, maximize profit.** The owner has Webull and Robinhood accounts.
- **Paper trading built in**, for testing before any real money.

### Decisions already made (challenge them if you disagree)

| Decision | Why |
|---|---|
| **No LLM in the trade loop.** Rules-based engine, zero tokens per trade. | LLMs are slow, non-deterministic, cost tokens per bar and can't be backtested. An LLM/MCP layer is planned only for monitoring and control. |
| **Robinhood is not used.** | No official stock-trading API; unofficial libraries use private endpoints (account-risk and breakage). |
| **Webull = future live broker** (official OpenAPI, requires approval). Not built yet. | |
| **Alpaca = market data only** (historical REST + live WebSocket, free plan). | Fast to start, free paper-grade data. Alpaca's own paper *trading* is NOT used; fills are simulated locally. |
| "Maximize profit" is treated as: **prove positive expectancy** (backtest, then paper, then tiny live) and **cap losses**. | No system can guarantee profit. |

---

## 2. Current state

| Area | Status |
|---|---|
| Core engine, paper broker, risk manager, ORB strategy, journal, metrics, CLI | Done, unit-tested |
| Alpaca historical fetch (`daytrader fetch`) | Done, tested against a **fake** HTTP layer only |
| Alpaca live stream + paper trading (`daytrader paper`) | Done, tested against fakes **and** a local WebSocket server speaking Alpaca's protocol. **Never run against real Alpaca** (the authoring environment could not reach Alpaca's servers). |
| Strategy profitability | **Unknown.** Only synthetic data has been run. No real-data backtest yet. |
| Webull adapter, MCP server, stale-data guard, LLM journal review | Not started |

Test suite: **63 tests, all passing**, ~5 s. Python 3.12+ (developed on 3.13).

---

## 3. How to run

```sh
git clone https://github.com/emricht32/daytrader.git && cd daytrader
uv sync
uv run pytest -q                      # expect 63 passed
uv run daytrader demo                 # synthetic random walk: should NOT be profitable
uv run daytrader demo --days 250 --symbols AAPL,MSFT,NVDA,AMD,TSLA --seed 11
uv run daytrader -v --help
```

With Alpaca keys in `.env` (see `.env.example`; never commit keys):

```sh
uv run daytrader -v paper --symbols FAKEPACA --feed test   # 24/7 test stream, connectivity check
uv run daytrader fetch --symbols AAPL,MSFT --start 2025-01-01 --end 2025-03-31
uv run daytrader backtest data/bars.csv
```

---

## 4. Architecture (about 1,400 lines of source, standard library + `websockets`)

```
Bars ─► Engine ─► Strategy        bars -> Signal, no I/O          strategies/orb.py
  ▲         ├──► RiskManager      size, kill switch, PDT, window  risk.py
  │         ├──► Broker protocol  -> PaperBroker (sim fills)      brokers/base.py, brokers/paper.py
  │         └──► Journal          SQLite, commit per write        journal.py
  CSV | synthetic | Alpaca REST | Alpaca WebSocket                feeds/*.py
```

| File | Role |
|---|---|
| `models.py` | Frozen value types: `Bar` (ts = bar **start**), `Signal` (validates stop/target side), `BracketOrder`, `Position`, `Trade` (pnl, R multiple), `AccountSnapshot` |
| `market.py` | ET clock helpers; regular session 09:30–16:00; holidays ignored |
| `engine.py` | Per-bar loop: roll day → broker processes bar → collect closed trades → daily-loss check → 15:55 flatten → strategy → risk → submit bracket |
| `brokers/paper.py` | Fill simulator; used for backtests **and** live paper |
| `risk.py` | Sizing = min(risk% / stop distance, notional cap); daily loss halt; max positions/trades; entry window; PDT guard; excluded symbols; shorting off by default |
| `strategies/orb.py` | 15-min opening range breakout, one signal per symbol per day, stop = opposite side of range, target = 2R from signal close |
| `runner.py` | Wiring: `build_engine(resume=...)`, `run_backtest`, `run_live` |
| `journal.py` | `trades`, `decisions`, `events` tables; `realized_pnl()` and `entry_days()` power resume |
| `feeds/alpaca.py` | `Credentials` (env vars, hidden from repr), `fetch_bars` (paged REST), `BarStream` (WebSocket, reconnect with backoff, auth errors fatal) |
| `config.py` + `config.toml` | TOML settings; **unknown keys raise** so typos can't loosen risk limits; tiny `.env` loader |
| `cli.py` | `backtest`, `demo`, `fetch`, `paper` |
| `metrics.py` | Report + verdict: needs 100+ trades, expectancy > 0, profit factor ≥ 1.3 |

Key invariant: **backtest and paper trading run the identical Engine + PaperBroker**; only
the bar source differs.

---

## 5. Things the author already found and fixed (verify they stay fixed)

1. **Fake edge in synthetic data.** The first random-walk generator added a per-day drift
   (sd ≈ 11.7%/day vs ≈ 2.4% noise), so ORB showed +282% on "random" data. Removing the
   drift gives profit factor 0.55–1.08 across seeds. Regression test:
   `tests/test_engine.py::test_no_edge_on_a_random_walk`.
2. **Restart reset risk limits.** Restarting paper mode used to reset paper equity, the PDT
   counter and the per-day trade count. Now `build_engine(resume=True)` restores them from
   the journal, and trades-per-day is derived from `_entry_days` (single source of truth).
3. **Lockfile pinned to an internal package index.** `uv.lock` is gitignored on purpose;
   each machine resolves against its own index.

---

## 6. Known weaknesses: please verify, and rank by severity

These are the author's own suspicions, roughly most to least important.

1. **Take-profit fills are optimistic.** `brokers/paper.py::_exit_hit` fills the target when
   `high >= target` (a touch), with no slippage. Real limit orders often need price to
   trade *through* the level. This biases backtests upward and contradicts the README's
   "pessimistic" claim. Suggest: require trading through by a tick or a few bps, and add a test.
2. **Hard crash loses open paper positions.** Ctrl-C flattens and journals them, but a
   kill -9 or power loss leaves open positions only in memory. The journal then shows an
   approved entry with no trade, and `realized_pnl()` ignores it. Consider persisting
   open positions or reconciling on startup.
3. **Target is computed from the signal close, not the fill price.** Entry fills at the
   next bar's open, so the realized reward:risk differs from the configured 2R.
4. **Bar timestamp = bar start.** The entry window and the 15:55 flatten check `bar.ts`, so
   each decision is effectively made one minute later than the timestamp suggests. Check
   for off-by-one effects, especially the last entry (15:44 bar) and the flatten timing.
5. **Mid-day restart:** the daily-loss baseline resets to equity at restart (README
   documents this). ORB state is lost: a restart before 09:45 rebuilds the range from
   partial data; a restart after 09:45 means no trades that day.
6. **No stale-data guard.** The plan called for "no new entries if data is stale"; not
   implemented. Stops and targets only trigger when a bar for that symbol arrives. IEX
   bars can skip minutes.
7. **Flatten uses each symbol's last seen close,** which may be stale for thin symbols.
8. **Alpaca assumptions never checked against the real service:** handshake message
   shapes, `t` timestamp format, feed URLs, REST params (`adjustment=split`, `sort=asc`,
   `feed=sip` allowed on the free plan for history older than 15 min), and **no handling of
   HTTP 429 rate limits** in `fetch_bars`.
9. **Simplifications:** no holidays (PDT window counts weekdays), no T+1 settlement for cash
   accounts, no buying-power or margin model beyond the 25% notional cap, no SEC/TAF fees,
   no borrow or locate for shorts (shorting is off by default).
10. **`cli.main` catches broad `Exception`** to print one-line errors; `-v` re-raises.
    Acceptable? Could hide real bugs during live runs.

---

## 7. Review checklist

**Correctness**
- [ ] Look for look-ahead bias anywhere: can any decision use data from the bar it acts on,
      or from a later bar? Pay attention to the engine's step order and the paper fills.
- [ ] `_exit_hit` long/short symmetry, gap handling, stop-first rule.
- [ ] Equity and commission accounting: `PaperBroker._realized` vs the sum of `Trade.pnl`.
- [ ] Sizing math and rounding in `RiskManager._size`; zero or negative stop distance is impossible?
- [ ] PDT logic matches the rule: at most 3 day trades in any rolling 5 business days when
      equity < $25k. Every entry counts as a day trade because positions are always flattened.
- [ ] Daily loss halt: trips once, flattens, blocks new entries, resets next day.
- [ ] Timezones and DST: all comparisons in ET? Try bars around the March/November DST switches.
- [ ] Resume: equity and entry history restored correctly; no double counting.

**Live robustness**
- [ ] `BarStream` reconnect loop: backoff, fatal versus retryable errors, cancellation on Ctrl-C.
- [ ] `run_live` always calls `engine.finish("shutdown")`; the journal is closed afterwards.
- [ ] What happens if two bars for the same symbol and minute arrive (for example after a reconnect)?

**Design** (the owner cares about DRY, YAGNI, SOLID and the Zen of Python)
- [ ] Engine depends only on the `Broker` and `Strategy` protocols. Is anything leaking?
- [ ] Is anything over-built, or missing that will hurt soon?
- [ ] Every file under 600 lines (the largest is about 200).

**Security**
- [ ] No secrets in tracked files or history; `.env` and `data/` are gitignored.
- [ ] Credentials never logged (`Credentials` has `repr=False`; check log statements).

**Tests**
- [ ] Missing cases worth adding (DST, duplicate bars, crash recovery, target-touch fills).
- [ ] Do the tests assert behavior, or just mirror the implementation?

---

## 8. Suggested next work (owner's roadmap)

1. Backtest ORB on a year or more of real Alpaca data; tune or replace it until the verdict says GO.
2. MCP server: `status`, `pnl`, `pause`, `flatten_all`, with small JSON responses to keep tokens low.
3. `WebullBroker` adapter (after API approval), then tiny-size live trading with every kill switch on.
4. Optional: a once-a-day LLM review of the journal.

## 9. Ground rules for the reviewer

- Don't commit API keys, `.env`, journals (`*.db`) or market data CSVs.
- Keep files under 600 lines; prefer small focused changes with tests.
- The paper broker must stay the default; nothing should send real orders without an
  explicit, separate live-broker adapter and config switch.
