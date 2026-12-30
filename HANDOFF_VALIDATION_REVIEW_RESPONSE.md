# Response to the independent validation (`HANDOFF_VALIDATION_REVIEW.md`)

Scope stays **paper-only**: no live broker, no real orders. The owner's first real-data
walk-forward (below) is **NO-GO**, so the Webull adapter and live trading remain out of scope.

## Status

* All 10 reviewer counterexamples now pass **with their xfail markers removed** (none were
  edited to pass). No reviewer assertion was changed. The edits to their files are: the
  markers and the `pytest` imports only the markers used were removed, and two E1 tests
  were appended to `test_validation_execution.py` (the short-side mirror the review asked
  for, and "a resting entry is still stopped on its fill bar").
* Full suite: **252 passed, 0 xfailed** (was 217 passed, 1 skipped, 10 xfailed at
  `d924670`).
* `tests/test_validation_response.py` adds guards the counterexamples don't pin down
  (listed per finding below).
* Lint: no new findings except one `I001` in the new test file, where the repo convention
  (local test helpers in their own import block) differs from ruff's unconfigured default;
  the same `I001` already exists in the older test files.

## Ranked findings

| ID | Resolution | Commit | Evidence |
|---|---|---|---|
| E1 | An entry filled *inside* a bar (resting limit) can't exit at that bar's open or a favorable extreme that may have printed before it; its stop can still trigger on the same bar. Entries filled at the open are unchanged. Long and short. | `746653e` | `test_resting_entry_cannot_sell_at_the_earlier_bar_open`, plus the appended `test_resting_short_entry_cannot_cover_at_the_earlier_bar_open` and `test_resting_entry_is_still_stopped_on_its_fill_bar` |
| C3 | `SessionControl` is the session's end of the inbox. It applies each command once (by id) and retries the acknowledgement on later ticks. Inbox `OperationalError`s are logged and trading continues. The session opens the inbox with a 0.25 s busy timeout. | `4eadb27` | `test_busy_inbox_does_not_drop_protective_stop`; apply-once-while-ack-retries guard |
| C2 / W11 | Every exit request carries the market time it was made (`positions.exit_requested_at`, an additive migration). It fills only on a bar that **started at or after** that time. `resume` saves its time, and entries decided from earlier bars stay blocked, also across a restart. Backlog bars still update marks and still trigger stops. | `1324e3e` | `test_manual_flatten_waits_for_post_request_bar`, `test_resume_does_not_buy_a_historical_breakout`; restart guard + its positive control; older-journal migration guard |
| C1 | Pause cancels approved-but-unfilled entries (`Broker.cancel_entries`) and releases their risk reservations. Protection on open positions is untouched. | `1324e3e` | `test_pause_blocks_unfilled_entry`; freed-slot guard |
| E2 | A scheduled exit whose time fell in a feed gap is requested *before* the next bar is processed, so that bar's open fills it. No price is invented. If that open gaps through the stop, the stop wins (same price, truthful `stop_gap` label). | `1324e3e` | `test_early_close_after_a_feed_gap_uses_the_remaining_regular_bar` |
| E3 | Sizing divides the risk budget by the stop distance from the entry limit **plus both commissions** (`AccountSnapshot.fee_per_share`). The docs now call this *planned* risk: an open gapping through the stop can still lose more. | `d42005e` | `test_non_gapping_stop_with_fees_respects_net_risk_budget`; exact-qty guard (22 vs 20 shares) |
| C4 | `Journal.snapshot()` wraps all journal reads of one `status`/`pnl` reply in one read transaction. `session_running` and `queued_commands` are documented as separate observations. | `5e7571a` | `test_status_is_one_committed_account_state` |
| W2 | Walk-forward **test** spans trade as one continuous account: `run_backtest(account=...)` continues a shared in-memory journal through the existing restart path, so cash, PDT/per-day history and session state carry over. Training runs stay fresh. An injected `backtest` still replaces every run, so the call-log tests are unchanged. | `c4ad85d` | `test_fixed_strategy_respects_one_rolling_pdt_budget_across_test_spans` |
| E4 | Sourced NYSE one-off full-day closures since 2001: 9/11, Reagan, Ford, Hurricane Sandy, G. H. W. Bush, Carter. | `2e550dc` | `test_december_5_2018_is_not_a_trading_day`; every listed closure is a closed weekday |

## Weak spots

| ID | Resolution |
|---|---|
| W7 | `SQLITE_READONLY_ROLLBACK` now produces an explanation: a session stopped mid-commit, so start `daytrader paper` once to recover the journal. MCP stays read-only. The test builds a **real** hot rollback journal (copied mid-commit after a cache spill) and checks that a writer recovers it. `5e7571a` |
| W8 | Each position reports `mark_at`, the end of the bar its mark came from (`positions.marked_at`). The tool and README no longer promise minute-old prices. `5e7571a` |
| W9 | `pnl` is described as the latest session day (`day`), which may not be today. `5e7571a` |
| W10 | Canceled-entry events are stamped with the time of the command that canceled them. `1324e3e` |
| W13 | The `market.py` docstring and README state the coverage: one-off closures from 2001, early-close rules checked for 2025–2026 only. `2e550dc` |
| W6 | Agreed, not a correctness dependency. No change. |
| W1, W4, W12 | **Deferred (reporting).** Profit factor ∞ on a tiny sample, how much each span contributes, and per-symbol skip counts are not yet in the report. The out-of-sample verdict already needs ≥ 100 trades. These matter once a strategy gets close to GO; today's result is far from it. |
| W3, W5, W14 | **Owner decisions, not made.** Fail-fast on invalid grid pairs stays as is (W3). Queued commands don't expire, so a `flatten_all` sent while no session runs applies on the next start (W5). The PDT guard stays on in walk-forward for deployability, with no paired unconstrained run (W14). |

## Owner's real-data walk-forward (run before these fixes)

AAPL, MSFT, NVDA, AMD, META · 2025-01-01..2026-12-01 · 932,399 bars · grid
`range_minutes=5,15,30` × `reward_risk=1.5,2,3`:

| Out-of-sample | |
|---|---|
| Trades | 316 |
| Win rate | 41.1% |
| Closed P&L | −$2,444.27 (−9.78%) |
| Profit factor | 0.75 |
| Expectancy | −$7.74 / trade |
| Closed-trade drawdown | $2,597.64 (10.39%) |
| Verdict | **NO-GO** (needs positive expectancy and PF ≥ 1.3) |

Only 4 of 18 test spans were profitable, and the chosen setting changed most windows: no
stable edge. The fixes above change paper fills (E1, E2), sizing (E3), and the
out-of-sample account path (W2), so the exact numbers will move on a re-run. A PF of 0.75
is far enough below 1.3 that the verdict is not expected to flip. **Re-run the same three
commands to get post-fix numbers.**

## Limitations that remain

* Paper fills are a model: the stop-first intrabar assumption, slippage, and IEX's sparse
  bars all apply. Planned risk is not a loss cap.
* Suitable for **supervised** paper testing only. Neither unattended control nor strategy
  sign-off is supported by this evidence.
