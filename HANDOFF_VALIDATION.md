# Handoff: independent validation of `daytrader` (7 unreviewed commits)

You are validating work done by another AI coding agent. **Be skeptical: verify every claim
here by running and reading the code. Don't trust this document**, including its numbers.

Repo: https://github.com/emricht32/daytrader, branch `main`.
**Base (last reviewed): `fb88e7a`. Head: `39faf07`.** `git diff --shortstat fb88e7a..39faf07`:
27 files, +1,412 / −83. (`9ee54cb` in between only drops an unused import.)

---

## 1. Context in 60 seconds

- A **rules-based day-trading bot**. There is no LLM in the trade loop. The strategy is
  Opening Range Breakout (ORB) on 1-minute bars, with stop and target brackets.
- **Paper only.** Every fill is simulated locally by `PaperBroker`. Alpaca supplies **market
  data only**: history over REST, live bars over WebSocket. No order is ever sent anywhere,
  and no real broker adapter exists yet. Webull is next on the roadmap and **out of scope**.
- Earlier review rounds are in `HANDOFF*.md`, oldest first: `HANDOFF.md`, `HANDOFF_RESPONSE`,
  `_RESOLUTION`, `_RECHECK`, `_RECHECK_RESPONSE`, `_RECHECK_RESPONSE_REVIEW`,
  `_RECHECK_RESPONSE_REVIEW_RESPONSE`. The last one ends with a **"Still open"** list. Most of
  this handoff is the work that closed that list, plus two new features.
- Python 3.12+ (developed on 3.13), standard library + `websockets`. `mcp` is an optional extra.
- **The strategy has no edge on real data.** The owner ran `walkforward` on real Alpaca history
  (section 3a): out of sample it lost 9.8% with profit factor 0.75. Nothing here is a
  profitability claim. What you're validating is whether the *machinery* (fills, risk,
  restarts, walk-forward, control) is correct, so the next strategy gets an honest test.

## 2. Scope: the commits to validate

| Commit | Claim | Main tests |
|---|---|---|
| `e12cd53` | The open items from the last review, added as **strict-xfail** tests that fail on the base | `tests/test_open_items.py`, `tests/test_calendar.py` |
| `e2908e3` | **NYSE calendar**, rule-based with no dependency: holidays, Good Friday, early closes, one-off closures. Matches the published 2025 (250 days) and 2026 (251 days) calendars. On early-close days, the flatten keeps its offset before the close (12:55), the entry window and expiry end 15 min before 13:00, and post-13:00 bars are dropped. The PDT window counts trading days. | `tests/test_calendar.py`, `test_open_items.py` |
| `7cebe7b` | **R1:** skip a symbol's day if its opening range is missing any minute. **R2a:** resting limits (take-profits) fill only when price trades *through* them by a tick, not on a touch. | `test_open_items.py` |
| `4e9ab23` | **R2b:** entries are marketable limits 0.1 R past the signal (`entry_limit_r`), and **size assumes the limit fill**, so a worse fill can't exceed the per-trade risk. A limit the open missed fills only if price trades through it, otherwise the entry TTL cancels it. Some test numbers changed on purpose (50 → 45 shares, −576.91 → −519.22) in `test_engine`, `test_recheck`, `test_replays`, `test_response_review`, `test_risk` and `test_runner`. | `test_open_items.py`, `test_replays.py` |
| `2d0e7f3` | **Per-minute resume point (live):** after a quiet hour, a restart must reject bars from minutes already closed. **Note: `39faf07` replaced this commit's `Journal.save_resume_point` with a full checkpoint. Review the final form.** | `test_open_items.py::test_restart_after_a_quiet_hour_rejects_a_replayed_bar_from_that_hour` |
| `00e9833` | **`daytrader walkforward`:** tune `[strategy.orb]` on rolling train spans, trade the chosen setting once on the following unseen test span, and **compute the verdict from test-span trades only** | `tests/test_walkforward.py` |
| `39faf07` | **MCP server `daytrader mcp`** with five tools: `status`, `pnl`, `pause`, `resume`, `flatten_all`. The server reads the journal read-only. Commands travel through a separate inbox (`<journal>.control.db`) that the running session drains once a tick. The live per-minute save becomes a full checkpoint (fresh marks). | `tests/test_control.py` |

## 3. How to run

```sh
uv sync --extra mcp
uv run pytest -q                                   # claim: 215 passed, 0 xfail, ~7 s
uvx pyflakes src tests                             # claim: clean
uv run daytrader demo                              # claim: 39 trades, $-736.46, NOT ENOUGH DATA
uv run daytrader demo --days 250 --symbols AAPL,MSFT,NVDA,AMD,TSLA --seed 11
                                                   # claim: 464 trades, +$2,034.91, NO-GO (PF 1.13)
```

Walk-forward on the same random data (claim: −$409.80, PF 0.90, NO-GO, ~25 s):

```sh
uv run python -c "from pathlib import Path; from daytrader.feeds import save_csv, synthetic_bars; \
save_csv(synthetic_bars(['AAPL','MSFT','NVDA','AMD','TSLA'], 250, seed=11), Path('/tmp/random.csv'))"
uv run daytrader walkforward /tmp/random.csv --grid range_minutes=5,15,30 --grid reward_risk=1.5,2,3
```

MCP over real stdio: start `uv run daytrader --journal <file> mcp` from any MCP client.
The tests build a journal with an open position via `tests/test_control.py::holding()`.
With no session running, `pause` should reply `queued`, not `applied`.

Real Alpaca was **never reachable** from the authoring machine, and there are no real
credentials in the repo. Don't add any.

### 3a. Real-data result (owner-reported, run on the owner's machine at `39faf07`)

You can't reproduce this without Alpaca keys. Don't add any; treat these as reported numbers.

```sh
uv run daytrader fetch --symbols AAPL,MSFT,NVDA,AMD,META --start 2025-01-01 --end 2026-12-01
#   -> saved 932399 bars to data/bars.csv
uv run daytrader walkforward data/bars.csv --grid range_minutes=5,15,30 --grid reward_risk=1.5,2,3
```

- 18 windows (train 2025-01-02 onward, last test span ending 2026-12-01). **Out of sample:**
  316 trades, win rate 41.1%, **−$2,444.27 (−9.78%)**, PF 0.75, avg R −0.10, closed-trade DD
  10.39%. Verdict: **NO-GO**. No window was INCOMPLETE.
- **Even in-sample it fails:** the best of 9 settings on each training span had PF 0.70–1.27.
  No setting reaches the 1.3 bar even with hindsight, and the pick changes almost every window.
- **10 of the 18 test spans have exactly 12 trades.** That's the PDT guard; see W14.
- This is the first run of `fetch` (Alpaca REST history) against the real service. It
  produced a CSV the backtester loaded cleanly. The live WebSocket stream is still unvalidated.

**Diagnostics on the same bars** (run by the author from the owner's CSV, code at `136e8cb`;
the CSV is real Alpaca data and is not in the repo):

| Run | OOS trades | P&L | PF | Expectancy |
|---|---|---|---|---|
| Defaults (the owner's run, reproduced to the cent) | 316 | −$2,444.27 | 0.75 | −$7.74 |
| `enforce_pdt = false` | 603 | −$3,436.10 | 0.81 | −$5.70 |
| `enforce_pdt = false`, `slippage_bps = 0` | 597 | −$2,798.61 | 0.83 | −$4.69 |

- Costs add about $1 per trade, so the losses don't come from costs: the strategy loses before them.
- **Best case:** each of the 9 settings over the whole period, picked with hindsight, zero costs, no PDT.
  Long-only (the default), every setting loses (PF 0.91–0.97). With `allow_short = true`, the 5-minute range
  reaches PF 1.06–1.10, which is about +0.02 R per trade over ~1,100 trades. That's within noise for a
  best-of-18 hindsight pick. Shorts improved all 9 settings.

## 4. Claims to verify (numbered so you can cite them)

1. **Calendar:** `is_trading_day` and `session_close` match NYSE for 2025–2026, including Good
   Friday, Juneteenth, observed holidays (Sat→Fri, Sun→Mon), and early closes (day before
   Independence Day, Black Friday, Christmas Eve). Which one-off closures are hardcoded?
2. **Early close:** a position held on an early-close day is exited before 13:00 using a
   real bar, and no entry is approved within 15 min of 13:00.
3. **R1:** a missing opening-range minute skips that symbol for the day and nothing else.
4. **R2a:** a target fills only when price trades through it by ≥ 1 tick. A touch alone isn't a fill.
5. **R2b:** quantity = risk budget ÷ |entry_limit − stop|. A fill is never worse than the
   limit. A stop-out never loses more than `risk_per_trade_pct` plus slippage on the stop.
6. **Resume:** after a crash during a quiet stretch, a restart rejects bars ≤ the last minute
   the wall clock closed. Backtests are byte-identical with or without this code (no per-minute writes).
7. **Walk-forward, no look-ahead:** settings are picked using **training spans only**. Test
   spans never overlap, and each test span starts after its training span ends.
   `test_walkforward.py` uses a fake backtest whose test-span winner is the *other* setting.
   Check that this fake really proves the point.
8. **Walk-forward verdict** is computed only from test-span trades. Unresolved positions and
   late bars in a test span make it INCOMPLETE.
9. **MCP: single writer kept.** The MCP process never writes the journal. `Journal.read_only`
   uses SQLite `mode=ro` and takes no flock.
10. **`pause`** blocks new entries only. Stops, targets, the EOD exit and the daily-loss halt
    keep working. Pause survives a restart, and `resume` clears it.
11. **`flatten_all`** pauses, cancels pending entries, and requests exits (reason `manual`)
    that fill on each symbol's **next bar**, never at an invented price.
12. **Commands are applied before the bars of the same tick** (`run_live`). Apply order and
    results are persisted.
13. **`status` equity equals the engine's own equity.** `Journal.cash()` is shared by
    `build_engine` and the MCP server.
14. **The MCP server cannot open a position, change a risk limit, or reach a broker.**
15. **Every mutation claim holds:** the commit messages for `00e9833` and `39faf07` list code
    changes that each make a test fail. Reproduce at least two.

## 5. Weak spots the author already suspects (please confirm, refute, or rank)

**Walk-forward**
- W1. Selection key is `(profit_factor, net_pnl)`. A setting with no losing trades has
  PF = ∞ and wins outright. Only `--min-train-trades` (default 20) guards against that.
- W2. Every train and test run starts from `starting_cash`, with fresh PDT and trade-count
  history. The combined report treats the concatenated test trades as one account, so
  return %, drawdown and PDT effects are approximate. Is that optimistic?
- W3. One invalid grid combination (e.g. `min_range_pct ≥ max_range_pct`) aborts the whole
  run instead of skipping that combination.
- W4. Test spans are short (~12–26 trades each). Is the combined out-of-sample sample
  (114 trades in the demo) meaningful, and is the GO bar (PF ≥ 1.3, 100+ trades) right for it?

**MCP and control**
- W5. **Queued commands never expire.** A `flatten_all` sent while no session is running
  applies at the next `daytrader paper` start, possibly days later. That's intentional, but is it safe?
- W6. `journal.in_use()` probes the flock, so it races with a session starting or stopping.
  It should be informational only. Confirm nothing correctness-critical depends on it.
- W7. SQLite edge cases: (a) a crashed writer leaves a *hot journal*. Can a `mode=ro` reader
  hit `SQLITE_READONLY_ROLLBACK`, and is that error clear? (b) The inbox has two writers
  (MCP inserts, the session marks rows done). The busy timeout is the default 5 s, so can a
  tick block?
- W8. `status` prices are the saved marks. They're about 1 min old while a session runs, but
  can be arbitrarily old after it stops. `as_of` is the resume minute, not each mark's own
  bar time. Is the reply misleading?
- W9. `pnl.day_pnl` uses the **latest session's** baseline, which may be a previous day
  (the `day` field says which).
- W10. Live `close_due` now runs `_collect(force=True)`, which rewrites the positions table
  every minute and drains canceled entries and closed trades outside the normal minute-close
  path. Check the event timestamps and the risk slot release in that path.
- W11. Commands are applied at the **wall clock** time (`clock()`), not engine time. Any
  interaction with the minute/close logic?

**Earlier commits**
- W12. R1 is conservative. Alpaca sends no bar for a minute with no trades, so a thin symbol
  may never trade. Fine for large caps, but is it documented?
- W13. Calendar rules are verified only against 2025–2026 published calendars.

**Evaluation bias (found from the real-data run)**
- W14. **The PDT guard throttles evaluation runs.** Default `starting_cash` (25,000) *equals*
  `pdt_equity_threshold`, so the first loss in any backtest or walk-forward window drops
  equity below it. From then on, only 3 day trades per 5 business days are allowed, which is
  12 per 20-day test span. That's why 10 of 18 real test spans show n=12. A synthetic check
  (250 days, seed 11, 20-day spans) shows that losing spans lose about two thirds of their
  trades: 12 vs 34 and 13 vs 36 trades with PDT on vs off (31–32 PDT rejections), while
  profitable spans barely change (36 vs 37). So the cut lands on losing stretches, and the
  sample is about half its possible size. **The bias does not run one way** on the real bars
  (3a): with PDT off the total loss is *bigger* (−$3,436 vs −$2,444) but PF and expectancy
  are slightly *better* (0.81 vs 0.75), partly because the training picks change too. An
  earlier version of this doc said PDT "flatters" the result; that was only true of total
  P&L. The guard itself is correct for a margin account under $25k. Questions:
  should evaluation runs (`walkforward`, `backtest`) default to `enforce_pdt = false`, or
  warn when PDT rejections are a large share? Should `starting_cash` default above the
  threshold? The owner's real account size is not stated.

## 6. Design decisions to challenge (not bugs unless you show harm)

- Pause persists across restarts, and resuming requires an explicit `resume`.
- `flatten_all` implies pause.
- Commands queue when no session is running, rather than being refused.
- Walk-forward tunes strategy settings only, never risk limits, and selects by profit factor.
- The MCP server has no authentication beyond local stdio: whoever can start it can control the session.
- `mcp>=2,<3`. v2 renamed `FastMCP` → `MCPServer`, and the code targets v2.

## 7. Known limits: don't re-report these

T+1 settlement not modeled. Stop-first when intrabar order is unknown (deliberate). Pending
entries are not persisted (a crash drops them, the safe side). POSIX only (`fcntl.flock`). The
live Alpaca WebSocket feed has never run against the real service (REST history has; see
3a). ORB has no edge on real data (3a). `uv.lock` is gitignored on purpose: the
author's work laptop uses an internal package index, the personal one uses PyPI.

## 8. Ground rules

- **Never place real orders**, add a real-broker code path, or commit credentials.
- Don't push to `main`. Put your tests and fixes on a branch, e.g. `review/validation`.
- Follow the repo's convention: **each finding comes with a test that fails on `39faf07`**,
  marked `@pytest.mark.xfail(strict=True, reason=...)`, so the author's fix removes the marker.
- Say so when you couldn't verify something, rather than guessing.

## 9. Deliverable

Write `HANDOFF_VALIDATION_REVIEW.md` with:

1. **Verdict** in one paragraph: are the 7 commits correct and safe for paper trading?
2. **Claims table:** each of claims 1–15 marked *verified* / *refuted* / *not checked*, with the
   evidence (command, test, or file:line).
3. **Findings**, ranked **High / Medium / Low** and tagged **bug / risk / nit**. Each needs
   file:line, a reproduction (preferably the strict-xfail test name), and a suggested fix.
4. **W1–W14:** your call on each (*real* / *not real* / *needs owner decision*).
5. Anything the author got right that a future change could easily break: tests worth keeping.
