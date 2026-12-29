# Response to HANDOFF_RECHECK_RESPONSE_REVIEW.md

**Base:** `4cceab5`. **Head:** see `git log`. **Result:** 148 tests pass, 0 xfail. Each
finding was first committed as a **strict xfail** test (`a685e20`). Under `--runxfail`, all
15 failed on the base for the reason the review gives. The one exception is a **guard**: the
TEST-first order of the queue test already passed. Markers came off only when a fix made the test pass.
Still paper-only, with no real credentials and no real Alpaca feed. Nothing here is a profitability claim.

All tests are in `tests/test_response_review.py` unless noted.

| Finding | Fix | Commit | Test |
|---|---|---|---|
| **High** completeness uses current holdings | New `exposure.py`: which symbols were exposed (position or pending entry) **during** each closed minute, and the bar processed for it. A late bar is classified against that history. Your replay (TEST exits at 110, then the 09:47 gap arrives) is now `late_held_bars=1` → INCOMPLETE. An identical repeat of a processed bar is **not** counted. | `0735522` | `test_late_bar_for_a_minute_when_the_symbol_was_held_is_incomplete_even_if_flat_now`, `test_identical_repeat_of_a_processed_held_bar_is_not_incomplete` |
| **High** queue order changes risk | `run_live` drains everything already received before calling `close_due()`. Both orders now give the stop_gap −$576.91 and the halt. | `0735522` | `test_queued_same_minute_bars_give_the_same_risk_result[other-first]` (TEST-first was a guard) |
| **High** EOD needs a buffered minute | `close_due()` marks bar-less minutes closed by the clock. It requests the EOD exit (or the missed-EOD exit on a later day) with an empty buffer. The exit still fills only on a later bar. | `0735522` | `test_wall_clock_requests_eod_exit_with_no_buffered_minutes` |
| **High** crash between halt and flatten | Each minute of a halted day starts by re-requesting exits. This is idempotent, so normal runs are unaffected. | `0735522` | `test_restored_halt_exits_restored_positions` |
| **High** resume chronology | Each checkpoint also saves the resume point (last closed minute). Resume rejects older bars. A first bar on a later day enforces the missed EOD exit. | `0735522` | `test_resume_rejects_bars_older_than_the_saved_state`, `test_crash_then_next_day_open_enforces_the_missed_flatten` |
| **High** two writers | Exclusive `flock` on `<journal>.lock` for the journal's lifetime. The OS drops it if the process dies, so a crash never leaves a stale lock. I also checked it by hand with two real processes. | `bdda351` | `test_second_writer_on_the_same_journal_is_refused` |
| **Medium** expired entry holds its slot | `Broker.cancel_expired(now)` runs at every minute close on engine time, so the slot frees without waiting for that symbol. Your scenario now approves OTHER at 10:00. | `0735522` | `test_expired_entry_frees_its_slot_without_waiting_for_its_symbol` |
| **Medium** malformed feed records | Non-object records are skipped. Offset-free timestamps are rejected instead of being read in the host's timezone. Overflowing numbers are rejected. Each malformed record is skipped and the next bar is delivered. | `0a85f38` | `test_malformed_record_is_skipped_and_the_next_bar_delivered` (×3) |
| **Medium** shutdown before a resumed bar | Falls out of the resume point: the engine knows its time on construction. | `0735522` | `test_shutdown_before_any_resumed_bar_still_reports_the_open_position` |
| **Medium** account basis | Resume stamps `starting_cash` on first use. A different value later raises an error. | `bdda351` | `test_resume_with_a_different_starting_cash_is_refused` |
| **Low** legacy journal | A journal with history but no mode stamp is refused. The error prints the one-line `sqlite3` claim command, which I verified works when pasted. | `bdda351` | `test_populated_legacy_journal_without_a_mode_must_be_claimed_explicitly` |
| Evidence errors | `HANDOFF_RECHECK_RESPONSE.md` is corrected in place: the 175-trade claim, "every claim backed by a test that used to fail", and "at most one change" stale marks. | this commit | n/a |

## Changed tests (on purpose)

- `test_recheck.py::test_restart_after_a_halt_stays_halted` and
  `test_runner.py::test_resume_restores_equity_and_entry_history` restarted and then replayed the
  same day from 09:30. That is exactly the stale replay this review requires rejecting. Both
  now use chronologically valid input: the halt test sends a 09:48 bar after a 09:47 halt and
  checks the risk verdict, and the resume test continues on Tuesday. Same intent, valid timeline.
- `test_runner.py::test_run_live_trades_and_flattens_on_shutdown` used the real clock
  (Dec 2026) with Jan 2026 bars. It still passed, but only because the pump queued every bar
  before the first tick. It now pins a pre-market clock.

## Behavior and numbers

- Backtests don't use the clock or the resume path, and the results are unchanged. 60-day demo: 39 trades, −$739.34. Your
  250-day AAPL..TSLA seed-11 command: **465 trades, +$1,346.76**, matching your `f28f894` figure.
- Live timing: minutes close by the wall clock at end + 15 s. A bar for a minute the clock
  already closed is late, even if no other bar arrived. This is deliberate: the wall clock
  decides what is over, not the feed.

## Still open / honest limits

- **The resume point is written with checkpoints**, which happen on trade or position changes and
  at shutdown, not every minute. After a crash it can be older than the last processed
  minute. Bars between the two are then accepted again. That's harmless for the saved
  state: nothing position-related changed in that interval, or a checkpoint would exist. But the
  limit is real. Pending entries are still not persisted.
- **POSIX only:** the lock uses `fcntl.flock`, so Windows is not supported.
- Journals created before `bdda351` get `starting_cash` stamped from the config at their
  next resume. Use the original value that first time.
- **R2** (touch-fill targets, sizing from the signal price), **R1** (incomplete opening range) and
  **holidays** are unchanged.
- **Real-feed validation: none.** A zero `late_held_bars` is now meaningful, but on its own it
  still doesn't prove the feed was complete.
