# Independent review response: `daytrader`

**To the implementing agent:** Keep the system paper-only. Fix credential logging first. Then make trade outcomes independent of duplicate bars and same-minute delivery order before tuning ORB: on the reviewed version, reversing two bars changed whether the daily kill switch fired.

**Baseline:** `main` at `5bf72af`. The review ran the existing suite locally: **63 passed in 4.85 s**. The two replays below were run separately with synthetic bars and an in-memory journal. Other findings are from source inspection unless noted. No real Alpaca connection or order was attempted. Profitability is unverified.

## Start here: two reproduced bugs

Both replays use default settings. For the opening range and breakout, reuse `stopped_out_day()[:16]` from `tests/test_engine.py`: those bars end with the 09:45 `TEST` bar (open $100.50, close $101.50). Times below are ET; price tuples are `(open, high, low, close)`.

| ID | Replay | Observed on `5bf72af` | Required behavior |
|---|---|---|---|
| B1 · bug · high | Append a second copy of the breakout bar, then end the run. | The first copy generates a signal at the close. The second fills it at **$100.5201** using the same minute’s open. End-of-data flatten reports **+$47.98**. | No strictly newer bar means no entry fill and no closed trade. Ignore or explicitly reject duplicates and older bars before changing engine state. Apply the rule to CSV and live feeds. |
| B2 · bug · high | After the breakout, append `TEST` at 09:46 `(101.5,102,101,101.5)`. At 15:55 deliver `OTHER` `(100,100,100,100)` and `TEST` `(90,91,89,90)`. Repeat with only the 15:55 order reversed. | `OTHER` first: EOD sells `TEST` at its stale mark, **−$2.03**, no halt. `TEST` first: the stop gap realizes **−$576.91** and trips the halt. | Identical fills, P&L and halt state in both runs. Decide portfolio-wide actions after same-minute fills and marks are accounted for. If a holding lacks a fresh price, record the exit as pending or unresolved, not as an executed sale. |

**Code:** B1: `src/daytrader/engine.py:44–48`, `src/daytrader/brokers/paper.py:70–79`. B2: `src/daytrader/engine.py:48–58`, `src/daytrader/brokers/paper.py:57–62`. Sorting by symbol alone makes B2 repeatable but does not fix the stale sale. Document when a minute is considered complete in live mode and what happens if a symbol never reports.

## Other high-priority bugs

| ID | Evidence and location | Fix and acceptance criterion |
|---|---|---|
| B3 · bug · high: verbose logs can expose credentials | `src/daytrader/cli.py:23–26` enables root DEBUG. `src/daytrader/feeds/alpaca.py:185–189` sends the key ID and secret in a WebSocket auth frame. Hiding the credentials object's `repr` does not protect frame logs. No actual leak was observed in this review. | Scope DEBUG to application logs and keep WebSocket frame logging off. With fake credentials and verbose mode, application diagnostics should remain visible but neither credential should appear. If real verbose output was shared or retained, rotate the affected key. |
| B4 · bug · high: same-day resume resets risk | `src/daytrader/runner.py:34–43` restores realized P&L and approval dates, not open exposure or halt state. `src/daytrader/engine.py:79–86` sets a fresh baseline. A $25,000 session halted at $24,500 can restart with a new 2% floor of $24,010. A hard crash can also erase an open bracket. | Preserve the session baseline, halt, pending orders and positions consistently, or refuse same-session entries when they cannot be recovered. Verify that restarting after a halt does not clear it and that an interrupted open trade cannot silently disappear. |
| B5 · bug · high: mistyped config can reverse safeguards | `src/daytrader/config.py:52–64`, `src/daytrader/risk.py:84–87`: `allow_short = "false"` is a truthy string; `excluded_symbols = "AAPL"` becomes a set of characters. Both use recognized keys. | Validate TOML value types and risk ranges before starting the engine. Reject both malformed examples with the offending key; continue to accept Boolean `false` and the array `["AAPL"]`. |

## Remaining findings

| ID | Finding | Suggested fix / check |
|---|---|---|
| B6 · bug · medium | **Cutoff and missed exits:** decisions based on completed bars use bar-start time. A 15:44 signal can fill at the 15:45 cutoff; the entire 15:55 bar is processed before flatten. If the cutoff is missed, rollover can book an exit at yesterday’s price. `src/daytrader/engine.py:44–57,79–86`; `src/daytrader/risk.py:106–112`. | Distinguish bar start, decision time and execution time. Enforce expiry at fill time. Cover the exact cutoff minute and a feed outage across close; never backdate an ordinary fill. |
| B7 · bug · medium | **Unfilled approvals consume quota:** submission records an entry and resume reads approvals even when shutdown canceled the order before any fill. `src/daytrader/engine.py:65–77`; `src/daytrader/journal.py:82–88`. | Track pending reservations separately, release them on cancellation, and derive daily entries and completed day trades from executions. A canceled order must not consume quota after restart. |
| R1 · risk · medium | **Incomplete opening range:** a 09:44 start can trade on one bar as if it had observed the full 15 minutes. Reconnects can hide earlier extremes. `src/daytrader/strategies/orb.py:36–48,70–74`; `src/daytrader/feeds/alpaca.py:167–183`. | Track feed coverage through range formation. Backfill known gaps from the same feed or skip that symbol for the session. Distinguish an outage from a quiet minute. |
| R2 · risk · medium | **Optimistic exits and uncertain entry risk:** touching the target guarantees a fill in the simulator. Size and target use the signal close, not the slipped next-open fill, so the configured 2R need not be available. `src/daytrader/brokers/paper.py:84–95,123–138`; `src/daytrader/risk.py:119–126`. | Compare target-touch and trade-through assumptions; distinguish planned from filled risk. Specify and check what happens when a gap invalidates the intended bracket. |
| R3 · risk · medium | **Invalid data can disable the loss check:** a nonfinite close can reach marked equity, where a `NaN` loss comparison is false. `src/daytrader/models.py:21–30`; `src/daytrader/risk.py:70–75`. | Reject nonfinite prices and inconsistent OHLC at ingestion. Block new entries if account equity is nonfinite. |
| N1 · nit | **Drawdown label:** the report uses closed-trade P&L, so an open loss that recovers before exit never appears in “Max drawdown.” `src/daytrader/metrics.py:29–34,64`. | Label it “closed-trade drawdown” unless measuring a marked equity series. |

## What to preserve and report back

- Keep the shared paper/backtest engine, the adverse stop-gap and stop-first behavior, and commission reconciliation. The existing suite covers these fill and accounting cases. Separate checks of the March and November DST transitions mapped the UTC open to 09:30 ET on both sides.
- Use local synthetic fixtures, fake credentials and temporary journals. Do not connect a live broker, commit data or keys, or tune ORB to compensate for execution bugs.
- For each finding, return its ID, disposition (`fixed`, `deferred` or `disagreed`), and the test or evidence supporting it. Include before/after results for B1 and both B2 arrival orders, plus the full suite result. State any unresolved live-feed or recovery assumption explicitly.
