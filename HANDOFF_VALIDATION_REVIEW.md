# Independent validation: `fb88e7a..39faf07`

**Verdict: use for supervised paper testing, not unattended control or strategy sign-off.** The synthetic results reproduce, the walk-forward selector uses only training data, and the MCP interface cannot place broker orders. But a paper trade can exit at a price seen before it entered, an acknowledged pause can still open a position, and inbox contention can prevent an already-queued stop bar from being processed. Those are observable failures of execution and operator control, independent of whether ORB has an edge. Fix those before using paper P&L as evidence.

## What ran

- Branch `review/validation`. Application code `39faf07`; documentation through `136e8cb`, including W14. Scope confirmed: 27 files, +1,412/−83. No production code changes, fetches or broker connections. Tests used temporary journals, synthetic prices and local transports.
- With the MCP extra installed: original `pytest -q`: **215 passed in 6.85 s**. With the three validation files: **218 passed, 10 strict xfailed in 7.14 s**. Running only the three new files with `pytest --runxfail --tb=no` produced **10 failed, 3 passed**. `pyflakes src tests` was clean. In an isolated `e12cd53` tree the original open-items/calendar tests gave **30 strict xfails, 1 pass**; removing xfail behavior gave 30 failures.
- Default demo: **39 trades, −$736.46, NOT ENOUGH DATA**. Five symbols, 250 days, seed 11: **464 trades, +$2,034.91, PF 1.13, NO-GO**. Walk-forward on the corresponding temporary CSV, 120/20 days and 3×3 grid: **114 trades, −$409.80, PF 0.90, NO-GO**.
- The later real-data result (316 trades, −$2,444.27, PF 0.75) is **owner-reported, not independently reproduced**. No real-data CSV was available for this validation. The live stream was not tested against Alpaca.

## Claims 1–15

“Refuted” means at least one stated guarantee failed; it does not negate the narrower behavior in the evidence column. Paths in the tables are relative to `src/daytrader/` unless prefixed with `tests/`.

| # | Result | Evidence / scope |
|---|---|---|
| 1 Calendar | Verified | Checked against the 2025/26 holiday and early-close fixtures in `tests/test_calendar.py`: 250/251 sessions and 3/2 early closes. Jan 9, 2025 (Carter) is the only one-off in `market.py:18`. No independent exchange-source fetch or historical certification. |
| 2 Early close | Refuted | Default cutoff rejects at 12:45 and continuous bars exit at 12:55. A sparse replay has a valid 12:59 bar yet leaves the position unresolved (E2 below). |
| 3 Complete opening range | Verified | Two symbols across two days: one missing opening minute suppressed just that symbol on that day; both eligible the next day. See also `tests/test_open_items.py:34`. |
| 4 Target through by a tick | Verified | For an existing position, touch did not fill; a cent through did (`tests/test_open_items.py:97–111`). This trigger rule does not establish that a price occurred *after* a new intrabar entry (E1). |
| 5 Size / loss bound | Refuted | Entry limit caps entry price, sizing uses limit-to-stop distance, whole shares and a notional cap. The stated net stop-loss maximum fails even without price gaps or slippage (E3); an adverse stop gap can additionally exceed it. |
| 6 Quiet-minute resume | Verified | `tests/test_open_items.py:153–170`: live clock checkpoint through 10:28 at 10:30; restart rejects replay. `close_due()` is called only by live runner; default demo stdout compared byte-for-byte equal on `4e9ab23` (before resume change) and `39faf07`. Not a claim about SQLite file bytes or every possible input. |
| 7 Walk-forward selection | Verified | `walkforward.py:59–101`, `tests/test_walkforward.py`: disjoint successive test spans, train before test, opposing fake winners; call log asserts exact dates and settings. Both look-ahead/ranking mutations detected. |
| 8 Test-only verdict | Verified | `tests/test_validation_walkforward.py:20`: two test spans contributed exactly 100 trades, +$100, PF 3 despite training losses. Unresolved exposure and late held bars independently turned GO into INCOMPLETE. |
| 9 MCP single journal writer | Verified | Real local stdio client called all five tools; offline commands queued in the separate inbox. Main journal byte-for-byte unchanged. `journal.py:80–89` uses SQLite `mode=ro` without a writer flock. |
| 10 Pause/resume | Refuted | Pause survives restart; resume clears it; stop, target, EOD and loss halt still operate. But an approved, unfilled entry can open after pause; a resume can authorize historical fills (C1/C2). |
| 11 Manual flatten | Refuted | Pauses, cancels pending entries, requests manual exit. Without backlog the next bar fills. With backlog a 10:00 command sold at 09:49 (C2). A real print is not necessarily an eligible print. |
| 12 Apply order and persistence | Refuted | FIFO and command-before-tick-bars verified on the normal path; results survived inbox reopen. Effect and acknowledgement are separate commits: under contention the effect persisted, the command remained pending, and bar processing stopped (C3). |
| 13 Status equity | Refuted | Equals engine equity in a static fixture. With a commit between reads it combines old positions with new account data: not a snapshot of either state (C4). |
| 14 Limited MCP surface | Verified | Actual local stdio discovery: only `status`, `pnl`, `pause`, `resume`, `flatten_all`, no input fields. No tool submits an entry, edits risk limits, or calls a remote broker (`mcp_server.py:94–129`). Resume permits future strategy approvals; it isn't an order. |
| 15 Mutation claims | Verified | In isolated source copies, picking worst training PF and training on test days each broke **2** walk-forward tests. Removing the risk pause check, restart pause restore, forced mark checkpoint, pause inside flatten, or moving inbox drain after bars broke **3, 1, 1, 2, 1** control tests respectively. No mutation was left in the working tree. |

## Ranked findings — reproductions and requested fixes

Each test below is a strict xfail on the reviewed application. Look in `tests/test_validation_execution.py` (E), `tests/test_validation_control.py` (C) or `tests/test_validation_walkforward.py` (W).

| Severity / type | Observed behavior and location | Reproduction → fix |
|---|---|---|
| High · bug · E1 | A bar opens/highs at $106, then buys a resting limit at $100. The $104 target gets the **earlier $106 opening print**. `brokers/paper.py:100–117,180–190`. | `test_resting_entry_cannot_sell_at_the_earlier_bar_open` → distinguish at-open from intrabar entries. For the latter, do not reuse the open as an exit or assume a pre-entry high occurred afterward. Add the short-side mirror. |
| High · bug · C3 | A busy inbox blocks acknowledgement for ~5 s, raises SQLITE_BUSY and ends the live loop before a queued stop bar runs. Pause already persisted; command still pending. `control.py:63–65,87–89`; `runner.py:116–129`. | `test_busy_inbox_does_not_drop_protective_stop` → isolate control retries from protective bar processing; make command effects idempotent by command ID and retry acknowledgements separately. |
| High · bug · C2 | A 10:00 manual flatten recorded a 09:49 exit. A 10:00 resume enabled a 09:46 buy during the earlier paused interval. `runner.py:116–125`; `brokers/paper.py:112–121`. | `test_manual_flatten_waits_for_post_request_bar`, `test_resume_does_not_buy_a_historical_breakout` → timestamp the effective control transition; historical bars may update state but cannot supply a pre-request manual exit or authorize retroactive entries. |
| High · bug · C1 | Pause promised no new entries, then a previously approved order opened 45 shares at 101.5203. `engine.py:122–127`; `brokers/paper.py:100–109`. | `test_pause_blocks_unfilled_entry` → cancel pending entries and release reservations on pause (or explicitly distinguish “no new approvals” from a no-new-exposure control). Keep protection for existing holdings active. |
| Medium · bug · E2 | On an early close with a gap from 12:53 to 12:59, the replay processes the final regular bar *before* requesting the scheduled exit. 45 shares remain open. `engine.py:174–185`. | `test_early_close_after_a_feed_gap_uses_the_remaining_regular_bar` → advance scheduled exit requests across missing minutes before processing the first eligible later open; never invent a price. |
| Medium · risk · E3 | A $125 budget loses $128.25 on a non-gapping stop with zero slippage and $0.05/share fees. A stop gap can cost still more. `risk.py:148–152,190–196`; `brokers/paper.py:180–189`. | `test_non_gapping_stop_with_fees_respects_net_risk_budget` → budget for known round-trip costs and label the result as planned risk, not a guaranteed loss cap. |
| Medium · bug · C4 | A stop committed between position and cash reads makes status show a combination that never existed. `mcp_server.py:33–44,132–133`; `journal.py:216–220`. | `test_status_is_one_committed_account_state` → read all main-journal values in one SQLite read transaction; label external inbox/lock observations separately. |
| Medium · risk · W2 | With a fixed strategy, four fresh daily test accounts take four losses (−$457.22); one continuous account on identical test bars takes three (−$342.91). One combined return is not one executable account path. `walkforward.py:82–101`. | `test_fixed_strategy_respects_one_rolling_pdt_budget_across_test_spans` → carry test account/risk state across spans, not training positions; alternatively report explicitly independent windows without a continuous-account equity claim. |
| Low · risk · E4 | Historical backtests treat 2018-12-05 (Bush mourning day) as open. `market.py:18,59–76`. | `test_december_5_2018_is_not_a_trading_day` → version the supported date range or maintain sourced special closures with fixtures. Relevant to rolling-day counts even when a CSV has no bars that day. |

## Author's weak spots

| ID | Call | Evidence / recommendation |
|---|---|---|
| W1 | Real | At the default minimum, 20 penny wins (PF ∞, +$0.20) outrank 100 trades (+$494, PF 495). This follows the specified ranking. Report sample size and sensitivity rather than treating PF ∞ as conclusive. |
| W2 | Real | See strict xfail above. Bias can hurt or help; it is not a fixed upward adjustment. |
| W3 | Needs owner decision | Invalid `min_range_pct=1,3 × max_range_pct=2,4` rejects the grid, including three valid pairs. Fail-fast is defensible; if skipping, list every omitted pair. |
| W4 | Needs owner decision | Test spans contributed 26,18,17,12,12,23,6 trades. Crossing 100 is a screening rule, not proof of positive expectancy. Retain per-span results. |
| W5 | Needs owner decision | Inbox stores submission time but does not expire commands. Durable pause is different from a flatten intended for an old session. Consider session ID/deadline for the latter; never report queued as applied. |
| W6 | Not real as a correctness dependency | Flock observation can race, but only affects running indication, sender wait and wording. Neither insertion nor application requires a positive probe. |
| W7 | Real | A temporary hot rollback journal produced SQLITE_READONLY_ROLLBACK; a writer recovered it. Explain the error rather than making MCP writable. Independent inbox write contention can stop the loop, not merely slow it (C3). |
| W8 | Real | At 14:00 on a running session, `as_of` showed 13:58 while TEST's mark came from 09:46. Checkpoint time is not price time. Return both; don't promise one-minute-old prices. |
| W9 | Real | P&L uses the latest stored session and returns its date, possibly not today. Label it latest-session P&L. |
| W10 | Real | Position rewrite is gated on resume-point movement, not every second. Manual cancel released its reservation, but 09:48 cancellation was journaled at 09:46 (last engine decision, `engine.py:240–252`). Carry effective event time into collection. |
| W11 | Real | See C2: commands preceding queued bars is not sufficient to order their effects in market time. |
| W12 | Real, intentional | Large-cap symbols can also miss minutes. Strategy skips that symbol/day; README notes sparse IEX bars. Report skip counts so data coverage is visible. |
| W13 | Real outside checked years | 2025/26 fixtures passed; 2018 counterexample above. Don't generalize two years into universal coverage. |
| W14 (updated brief) | Real mechanism; default is an owner decision | Starting equity equals the modeled PDT threshold. Falling below it can remove eligible trades until equity recovers or older trades age out; W2 demonstrates a change in trades. Twelve per span is not a universal count, nor is the direction of P&L bias guaranteed. The owner's real-data span attribution and exact on/off comparisons were not independently checked. Keep modeled account limits on for deployability; optionally report a separately labeled, paired unconstrained evaluation and PDT rejection counts. |

## Keep these tests

Retain the opposing train/test winners **and** the exact-span call log; the mutation results show they catch genuine look-ahead. Keep the quiet-hour restart replay, tick-through boundary, capped entry price, unresolved/late verdict guards, read-only journal check, queued-versus-applied acknowledgements and local stdio smoke. Remove a new xfail marker only when the intended assertion passes; a green original suite alone does not resolve these counterexamples.
