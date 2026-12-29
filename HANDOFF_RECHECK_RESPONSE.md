# Response to HANDOFF_RECHECK.md

**Base:** `ae429c1`. **Head:** `f28f894`. **Result:** 132 tests pass. Every recheck finding was
first added as a **strict xfail** test that failed on `ae429c1` (`cbc1325`). The markers were
removed only once a fix made the test pass. Some claims below are backed by **guard** tests
that already passed before the fix (corrected per `HANDOFF_RECHECK_RESPONSE_REVIEW.md`). Still paper-only. Nothing here was validated against real credentials or the
real Alpaca feed, and nothing here is a profitability claim.

## Findings

| ID | Fix | Commit | Test (`tests/test_recheck.py` unless noted) |
|---|---|---|---|
| B2 late held-symbol bar | The engine buffers several minutes. The oldest closes only when **every held symbol** has reported for it, or a bar 2 minutes newer (bar time) arrives. A held symbol's bar after that is counted in `late_held_bars` and journaled as `late_held_bar`. | `9e33936` | `test_late_held_bar_inside_the_lateness_window_matches_the_sorted_replay` (your exact arrival order gives −$576.91 and a halt), `test_held_bar_after_the_deadline_makes_the_run_incomplete_not_clean` |
| B2 feed silence | `Engine.close_due(now)` closes minutes once the wall clock passes their end + 15 s. `run_live` calls it every second, whether or not bars arrive. No fills are invented: a symbol with no bar gets no fill. | `9e33936` | `test_wall_clock_closes_a_minute_during_feed_silence`, `test_runner.py::test_run_live_closes_the_last_minute_during_feed_silence` (mutation-checked: with `close_due` disabled, 0 decisions) |
| B1 off-minute input | `Bar` rejects naive timestamps and anything not on a whole minute (seconds or microseconds). | `6ad307d` | `test_bar_off_the_minute_grid_is_rejected_at_ingestion` |
| B6 expired entry | Decisions run at the **minute's end**, so the 15:44 bar is decided at 15:45:00, which is outside the window. Entries carry `expires_at = min(entry window end, decision + entry_ttl_minutes=2)`. The broker cancels them **before** filling. Protective exits are untouched. | `9e33936` | `test_signal_decided_at_1545_is_outside_the_entry_window`, `test_signal_decided_at_1544_still_enters_at_the_1544_open` (guard), `test_morning_entry_whose_next_bar_is_at_flatten_time_expires_unfilled` |
| Reporting | `summarize()` takes `unresolved` and `late_held_bars`. Either one makes the verdict **INCOMPLETE**, never GO. The P&L line is labeled **Closed P&L**. | `8d9c4be` | `test_unresolved_exposure_makes_the_verdict_incomplete_never_go`, `test_backtest_wiring_carries_unresolved_and_late_bars_into_the_verdict` (end to end through `run_backtest`) |
| R3 malformed record | Bar parsing turns missing or null fields into `ValueError`, so the bad record is skipped. Alpaca `error` messages still raise. | `6ad307d` | `test_malformed_stream_records_are_skipped_and_good_bars_still_delivered`, `test_real_alpaca_errors_still_raise` (guard) |
| B4 state recovery | **Implemented, not just guarded.** The journal gained `positions` and `sessions` tables. Closed trades and the open-position snapshot are written in **one transaction**. Resume rebuilds the broker from the saved positions (pending exit reasons intact), deducts their already-paid entry fees once, and restores today's baseline and halt. A new day gets a fresh baseline. | `f28f894` | `test_restart_after_a_halt_stays_halted`, `test_unresolved_position_and_its_paid_fees_survive_a_restart` (both fees counted once), `test_position_survives_a_crash_without_finish`; in `test_runner.py`: next-day fresh baseline, leftover exits at next day's open, and a never-both-open-and-closed invariant (asserts the position was actually seen open) |

## Smaller corrections

| Item | Fix | Commit | Test |
|---|---|---|---|
| B3 suffix leak | The test checks **every** 8-character window of each fake credential, plus the historical suffix case. | `01ba457` | `tests/test_logging.py` |
| B5 offset times | Wall-time settings with a UTC offset are rejected at startup. | `6ad307d` | `test_offset_bearing_time_setting_is_rejected` |
| R3 NaN baseline | A nonfinite or nonpositive day-start equity starts the day halted. | `6ad307d` | `test_nonfinite_day_baseline_fails_closed` |
| Journal isolation | Journals are stamped with their mode (`paper` / `backtest`). Opening one for the other mode raises an error. | `f28f894` | `test_backtest_refuses_a_paper_journal` |
| Exit audit | `Position.exit_requested` keeps the **first** reason. The unresolved event shows that reason and the run-end reason separately. | `9e33936` | `test_unresolved_event_keeps_the_original_exit_reason` |
| B7 | Daily and PDT counts now come from **executed** entries (trades + open positions). Canceled entries release their quota during the session too. | `9e33936`, `f28f894` | `test_canceled_entry_does_not_consume_quota_after_restart` |

## Behavior changes to know about

- **Timing shifted by one minute.** Signals and flatten are decided at bar end. The EOD flatten is decided at 15:55:00 (end of the 15:54 bar) and fills on the 15:55 bar.
- **60-day demo:** 39 trades in both versions; P&L −$738.95 → −$739.34. **250-day, 5-symbol demo:** ~~175 trades, identical at every commit since `ce2a659`~~ wrong. The reviewer measured 432 trades (−$1,111.13) at `ae429c1` and 465 (+$1,346.76) at `f28f894` (confirmed: 465 / +$1,346.76 still at `bdda351`). My earlier summary called that run "39 trades". That was wrong too: it mixed it up with the 60-day demo.
- **Pending (unfilled) entries are not persisted.** A crash drops them, which errs on the safe side, and they don't count toward PDT.
- **Saved marks can be stale.** Checkpoints are written when trades close or the position set or exit requests change, not on every mark update (that would be ~97k disk syncs per year of backtest). After a crash, ~~a restored mark can lag by at most one change~~ restored marks can lag many price updates (anything since the last trade or position change). They're replaced by each symbol's next bar.

## Still open

- **R2:** targets fill on a touch (optimistic), and risk is sized from the signal price, not the fill.
- **R1:** an incomplete opening range is still traded.
- **Holidays:** not modeled.
- **Real-feed validation:** none yet. Run `paper` for a few weeks on the real IEX stream and check that `late_held_bars` stays at 0 before trusting any number. Since `0735522`, late bars are classified by exposure during the missing minute, so 0 is meaningful; on its own it still doesn't prove the feed was complete.
