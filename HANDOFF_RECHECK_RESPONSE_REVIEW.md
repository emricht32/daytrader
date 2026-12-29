# Independent check of HANDOFF_RECHECK_RESPONSE.md

Reviewed `25a8988` (application code `f28f894`). **132 tests passed in 5.00 s.** Verification used local synthetic bars, temporary/in-memory journals and the local socket suite. No real Alpaca service or credentials. Recommendation: keep the fixes and stay paper-only. A zero `late_held_bars` count is not yet evidence that the loss limit was evaluated correctly.

## Verified improvements

The documented within-window late-stop replay now gives −$576.91 and a halt. Off-minute bars are rejected; the cutoff and order TTL prevent the reported stale entry fill. Buffered minutes can close during silence. Known unresolved positions and recorded late-held bars now yield INCOMPLETE. The original fee-restoration case, atomic trade/position update, and rejection of a mismatch on an already mode-stamped journal passed. These are useful guarantees, but narrower than arbitrary live delivery or crash recovery.

## Blockers and acceptance tests

Source paths below are relative to `src/daytrader/`.

| Priority | Reproduced result | Required regression / fix |
|---|---|---|
| High · completeness | Hold TEST from 09:46. Deliver OTHER’s 09:47–09:49 bars, let TEST exit at 110 on its 09:50 bar, then deliver TEST’s 09:47 gap to 90. Arrival order: **+$423.99, no halt**. Same bars sorted: **−$576.91, halted**. The first run reports **zero** late-held bars and no unresolved position because TEST was already flat when the gap arrived (`engine.py:143–152`). | Classify late data using exposure during the missing minute, not current holdings. The first replay must at least be INCOMPLETE. Also distinguish an identical repeat of an already-processed held bar: it currently creates a false INCOMPLETE. |
| High · live queue | With both 15:55 bars already queued and a 15:57 clock, OTHER first misses the halt; TEST first records the gap loss and halt. `runner.py:95–105` advances the deadline after a single dequeue. | Ingest the bars already available at the timer tick before closing due minutes. Both permutations must produce the same risk result. |
| High · EOD clock | After the 09:46 entry minute closed, advancing the clock through 15:55 with no buffered minutes did not request an exit. The next 15:56 bar did not fill an EOD exit (`engine.py:88–90,128–137`). | Let the wall clock request the EOD exit even with an empty buffer. Do not fabricate a fill; execute on the first eligible subsequent bar. |
| High · crash at halt | An interruption after the halt is saved but before flatten is requested restores `halted=True` with an open position and no requested exit. On the next eligible bar the position stays open (`engine.py:128–133`, `risk.py:97–104`). | Make the halt plus exit intent atomic or reconcile it idempotently before processing new bars. Interrupt at the save boundary; every restored holding must have its protective exit honored. |
| High · resume chronology | Resuming a 09:46 entry and delivering a 09:40 stop bar records a trade closed **six minutes before it opened**. A separate crash without `finish()` followed by a next-day open skipped the overnight flatten (`engine.py:57–76,174–182`, `brokers/paper.py:96–107`). | Persist/reconcile the last processed trading day and minute with position state. Reject stale replay; on first bar after overnight recovery, enforce missed-EOD policy. Test both without graceful shutdown. |
| High if sessions overlap · journal ownership | Two paper engines resumed the same open position and booked the same exit twice (**−$653.93 total**). Transaction atomicity does not prevent a second writer acting on an obsolete snapshot (`journal.py:70–76,87–105`). | Refuse a second active writer or make state transitions conditional on a persisted version. Assert exactly one realized trade. |

## Other recheck findings

- **Entry expiry releases no slot until that symbol reports.** With `max_trades_per_day=1`, TEST’s unfilled 09:48 expiry still blocks OTHER at 10:00 despite zero executions. Expire reservations against engine time before evaluating signals (`brokers/paper.py:89–96`, `engine.py:166–172,190–194`).
- **Malformed feed records:** missing/null fields inside objects are now handled, but a JSON `null` record before a valid record still aborts the batch. Offset-free timestamps are interpreted using the host timezone before `Bar` can reject them. Validate record shape, numeric conversion/overflow and an explicit time offset before conversion (`feeds/alpaca.py:61–76,140–152`).
- **Recovery reporting:** shutdown before any resumed bar can report no unresolved positions while one remains in the journal (`engine.py:91–105`). Saved marks can lag many price updates, not “at most one change”; the checkpoint key tracks position/exit changes, not price changes (`engine.py:203–213`).
- **Account identity:** changing configured starting cash changes restored equity without a deposit (`runner.py:43–50`). A populated legacy journal with no mode stamp can also be claimed by the wrong mode on first open (`journal.py:64–76`). Persist the account basis and require explicit migration of ambiguous legacy journals.

## Evidence corrections

- The baseline red-to-green work is real: `cbc1325` contains **16 failing cases and two already-passing boundary guards**. Some follow-on wiring tests arrived with their fixes. Not every cited test previously failed.
- The 60-day demo claim reproduced. For the documented 250-day command (`--days 250 --symbols AAPL,MSFT,NVDA,AMD,TSLA --seed 11`), `ce2a659` gave **465 trades / +$1,345.32** and `f28f894` **465 / +$1,346.76**, not 175 identical trades. Record the exact inputs if the handoff refers to another run. Synthetic P&L is only a regression check.

Fix the false-clean late-stop report and resume chronology first. Keep opening-range coverage (R1), touch fills/signal-price sizing (R2), holidays and real-feed validation explicitly open; none was resolved by these checks.
