# Resolution of HANDOFF_RESPONSE.md

**Baseline reviewed:** `5bf72af` (63 passed). **Now:** `ce2a659` + this doc, **107 passed**.
Paper-only throughout: no live broker, no real Alpaca connection, fake credentials, local
synthetic fixtures and temporary journals.

| Commit | What |
|---|---|
| `de2c982` | Reviewer's response added verbatim |
| `c5f3141` | B3 fix + real-WebSocket regression test |
| `91cda4a` | B1/B2 replays committed as **strict xfail** tests on the unchanged engine |
| `e7ea7fd` | Engine/simulator fix for B1/B2; xfail markers removed |
| `ce2a659` | B5, R3, N1 |

## B1 and B2: before and after

Same replay code (`tests/test_replays.py::replay`), default settings.

| Replay | Before (`5bf72af`) | After |
|---|---|---|
| B1 duplicate of the 09:45 breakout bar | entry filled at 100.5201, end_of_data **+$47.98** | **no trades**, bar ignored and journaled |
| B1 (extra) older 09:44 bar after the breakout | entry filled at 100.0200, stop **−$51.99** | **no trades**, bar ignored and journaled |
| B2 `OTHER` first at 15:55 | eod at stale mark **−$2.03**, no halt | stop_gap **−$576.91**, **halted** |
| B2 `TEST` first at 15:55 | stop_gap **−$576.91**, halted | stop_gap **−$576.91**, **halted** |

## Dispositions

| ID | Disposition | Evidence |
|---|---|---|
| **B3** | **fixed** | **The leak was real**, contrary to "no actual leak was observed": with `-v`, the websockets library logged the auth frame with the **full key ID and the last 20 of 40 secret characters**. `configure_logging` now leaves the root logger at WARNING, raises only `daytrader.*` loggers for `-v`, and pins `websockets` at WARNING. `tests/test_logging.py` drives a **real WebSocket** against a local Alpaca-like server with realistic-length fake keys, in verbose and non-verbose mode, and asserts app diagnostics are present and no 8-character fragment of either credential appears. No real key was ever used, so nothing needs rotating. |
| **B1** | **fixed** | `Engine.on_bar` ignores and journals (`ignored_bar` event, `engine.ignored_bars`) any bar older than the open minute or a second bar for a symbol already in it. The rule is in the shared engine, so CSV and live feeds both get it. Tests: `test_replays.py::test_b1_*` (2 cases), `test_engine.py::test_ignored_bars_are_counted_and_journaled`. |
| **B2** | **fixed** | The engine processes complete minutes: all fills sorted by symbol, then halt/EOD on fresh marks, then signals. `flatten_all` no longer sells at a remembered price: it requests market exits that fill at each symbol's **next** bar's open. With no later bar the position is reported **unresolved** (journal event, CLI line), never booked as a sale. Tests: `test_replays.py::test_b2_*`, `test_paper_broker.py::test_flatten_*` (2), `test_engine.py::test_open_position_without_a_later_bar_is_unresolved_not_sold`, `test_daily_loss_limit_flattens_and_halts` (now asserts the fill at the next bar). Live minute completion is documented in `run_live` and below. |
| **B4** | **deferred** (next priority) | Confirmed by code: `RiskManager.start_day` clears the halt and resets the baseline on every restart. Open positions are not persisted. The fix needs persisted session state (day baseline, halt, open positions, pending exits) plus a startup rule; that's a design change, not a patch. Until then, the README says so, and the CLI prints a loud UNRESOLVED line when Ctrl-C leaves a position open. Planned acceptance tests are the reviewer's: restart after a halt stays halted; an interrupted open trade can't silently disappear. |
| **B5** | **fixed** | TOML values must match the field type exactly (`allow_short = "false"` and `excluded_symbols = "AAPL"` both rejected, naming `RiskConfig.<key>`). Every config dataclass validates its own ranges in `__post_init__`, including NaN/inf, so bad values fail from TOML **and** from code. Ints given for float fields are now stored as floats. Tests: `test_validation.py` (26 cases). |
| **B6** | **partially fixed, rest deferred** | Fixed: exits are never backdated. Flatten and rollover exits fill at the next real bar, and the 15:55 flatten fills at 15:56. Still open, reproduced on `ce2a659`: a breakout on the **15:44** bar (decided 15:45:00) **fills at 15:45**, one minute inside the no-entry window, because the window checks bar-start time. Planned fix: separate bar start, decision time (= bar end) and fill time, and enforce the cutoff at fill time. |
| **B7** | **deferred** | Reproduced: an approved entry canceled at shutdown before any fill still counts (`entry_days()` = 1 after restart). It errs on the **strict** side (it can only block trades, never allow extra ones), which is why it ranks below B4. Planned fix: derive entries and day trades from executions, not approvals. |
| **R1** | **deferred** | Agree. Needs feed-coverage tracking during the opening range, and either a backfill or a skip for that symbol and session. Belongs with the B4/B6 recovery work. Note: no ORB parameter was tuned anywhere in this round. |
| **R2** | **deferred** (documented) | Agree. The README no longer calls the fill model plainly "pessimistic", and the touch-fill is named as a known optimism in the README and the `PaperBroker` docstring. Planned fix: trade-through rule for targets (by a tick or N bps) as a config option, compared against touch-fills on real data, plus planned-vs-filled R reporting. |
| **R3** | **fixed** | `Bar.__post_init__` rejects nonfinite, nonpositive or inconsistent OHLC and negative or nonfinite volume. CSV errors name `file:line`. The live stream logs and **skips** a bad bar instead of dying (a dead stream would stop all stop tracking). Nonfinite equity trips the halt and blocks entries (fail closed). Tests: `test_validation.py` (10 cases). |
| **N1** | **fixed** | Field and label renamed: `closed_drawdown`, printed as "Closed-trade DD". |

**Disagreements:** none on substance. Two notes on emphasis:
- **B3:** the review called it potential; it was an actual leak in verbose mode (see above).
- **B7:** agree it's a bug, but it fails safe (over-counts), so it sits behind B4 and B6.

## New trade-offs introduced by these fixes (please re-review)

1. **Live decisions lag the market by up to a minute.** A minute is complete when the first
   bar of a later minute arrives (or at shutdown); there is no wall-clock timer. Paper fills
   are simulated from bar data, so paper results equal a backtest of the same bars. Live
   trading would need a "minute closes at T+60 s + grace" timer first.
2. **A symbol that never reports** keeps its last mark in equity, so the halt check can still
   see a stale price for it. Its stops and targets don't trigger and any exit stays pending.
   At shutdown it is journaled as unresolved.
3. **Ctrl-C with an open paper position** now leaves it UNRESOLVED (journaled, printed,
   excluded from P&L, not carried over on restart) instead of a fake sale at the last close.
   More honest, less convenient, until B4 lands.
4. **EOD and halt exits fill at the next bar's open** (for example 15:56 instead of the 15:55
   close). Backtest numbers shift slightly, toward realism.
5. **Same-minute signals are evaluated in symbol order,** so when `max_open_positions` binds,
   the alphabetically first symbol wins. This is deterministic but arbitrary.

## Unresolved assumptions (explicit)

- Alpaca message formats, URLs and REST parameters are still unverified against the real
  service. The first real check is `daytrader -v paper --symbols FAKEPACA --feed test` on the
  owner's machine.
- Bars missed during a reconnect are not replayed (R1).
- Crash recovery: anything not in the journal (open positions, pending orders, halt, day
  baseline) is lost on a hard crash (B4).
