# Handoff: research strategies (state after the math and logic audit response, 2026-12-30)

The current-state document. The other `HANDOFF_*.md` files are earlier rounds of independent
review of the engine (validation, recheck, responses), kept for their history.

Verify, don't trust: every claim below can be checked with `uv run pytest -q` (515 tests,
about 15 s) and the commands quoted. In a sandbox that blocks loopback sockets,
`tests/test_logging.py::test_logs_never_contain_credentials` hangs (its stream reconnects
forever). It hangs the same way on `4a0bc80`, so it isn't caused by this change. Deselect
it there: `--deselect tests/test_logging.py::test_logs_never_contain_credentials`.

---

## 1. Ground rules

- **Paper only.** No live broker exists and none is in scope. A backtest result is a
  reason to paper-trade, never approval to trade money.
- **Papers motivate testing; they prove nothing about these adaptations.** Minute bars,
  this fill model and these costs are not what the cited studies measured.
- **Every strategy must beat its own benchmark** on unseen data, not just make money.
  That is judged by `--paired` (section 2.2), never by comparing two verdicts.
- **GO (absolute)** (from `metrics.verdict`) needs 100+ trades, positive expectancy, PF >=
  1.3, and a complete run (no unresolved positions or late bars on held symbols). It says
  nothing about the benchmark.
- **Workflow:** one strategy per commit, pushed, with the README section, a
  `configs/<name>.toml` and tests in the same commit.

## 2. Where things stand

**Every result below predates the math and logic audit fixes (section 2.6) and must be
rerun before it is quoted again.** The fixes change fills (daily rebalances, outstanding
exits, inside-bar targets), inputs (as-traded price floor, reused tickers, missing data)
and the verdict statistics (t intervals, 10+ blocks, capital-time exposure refit per
resample, CONFLICTING). Numbers in this section are the old ones, kept as history.

| Item | State |
|---|---|
| Plain ORB (`orb`, the original) | **NO-GO**, re-run on the fixed engine (section 2.1): 5 symbols PF 0.91, 100 symbols PF 0.83. Both are PDT-capped (see the note there). |
| Strategy 1 `spy_momentum` | **NO-GO** (section 2.1). The rule doesn't beat its every-day benchmark. Treat it as dead. |
| Strategy 2 `rvol_orb` | **Front-runner; NO EVIDENCE by the verdict rule, but it held up out of sample** (section 2.1). **Rerun after the audit fixes (`b538d6a`): same trades, same verdict.** Untouched 2021-2024, frozen, 2 bps: +21.15% vs -16.28%, PF 1.18, 1,444 trades; daily diff +3.48 bps [-0.47, +7.42], blocks [-0.67, +7.62], same exposure (capital-time, refit) +2.25 [+0.57, +4.04]. The only rule whose out-of-sample edge is no smaller than in sample. **Forward test from 2026-12-31** (section 2.7). |
| Strategy 3 `slot_momentum` | **NO-GO** (section 2.1): PF 0.79 vs 0.75 for its benchmark, both about -16.7%. Gross is about zero and costs are the loss. Treat it as dead. |
| Strategy 5 reversal | **Paused.** Blocked on data (quotes, earnings, halts). |
| Strategy 4 pairs | **Paused.** Needs a separate two-leg simulator; blocked on data (industry, borrow). |
| Strategy A `participation_momentum` | **Dead: failed out of sample** (section 2.1). In sample (2025-2026) count-only made +41.01%; on untouched 2021-2024 it made +4.76% vs -6.74% for the benchmark, daily diff +0.39 bps [-6.84, +7.62], same exposure +0.59 [-2.74, +3.93]: NO EVIDENCE. |
| Strategy B `big_print_momentum` | **NO-GO, no evidence vs benchmark** (section 2.1): +2.65%, 208 trades; the size ranking adds nothing over return ranking. |
| Strategy D `burst_scalp` | **NO-GO, no evidence vs benchmark** (section 2.1): -50.22% on 7,956 trades vs -50.92% for its benchmark. Gross about zero; costs are the whole loss. Treat it as dead. |
| Strategy C | **Spec frozen** (README section C), not built. Build only with its matched-basket acceptance test first. |
| Daily `momentum` (12-1) and `trend` (SPY 200-day) | **Momentum: NO EVIDENCE**, plain and volatility-managed, on a point-in-time universe (section 2.5). Plain: twice the benchmark's volatility, same Sharpe. Managed (same volatility): Sharpe 0.86 vs 0.66, daily diff +1.67 bps [-1.44, +4.78]; better in both halves, not significant. Trend: NO EVIDENCE on return, max drawdown -19.4% vs -33.8%, same Sharpe: a risk control, not an edge. |
| Scaling past a handful of symbols | **Done and measured at 100 symbols** (section 6): the `.db` bar store streams from disk at a flat ~43 MB peak. A point-in-time universe is still missing. |

Commits since the validation round: `56d5dee` (strategy support), `421c587` (S1),
`4b36e8b` (S2), `4a0bc80` (this doc), `a6c1937` (bar store), `91751cf` (`run_research.sh`),
`b0abba4` (walk-forward progress), then S3, A, and (this round) B plus the review fixes.

### 2.1 First real-data results (`run_research.sh` on `b0abba4`, 2026-12-29)

**These predate the review fixes (section 2.2).** None turns a NO-GO into a GO, but the
S1 and S2 numbers would move: entries are now next-bar-or-nothing (S2's capped entries
used to wait), S1 skips a day without its 15:29 bar, and S2's prior close must be the
final minute. S3's rows are full-history backtests, which the walk-forward warm-up bug
didn't affect. The ORB walk-forwards have no lookbacks, so warm-up doesn't change them.

All on Alpaca SIP minute bars. S1 uses SPY 2016-01-01..2026-12-01 (`--adjustment all`).
The rest use 2025-01-01..2026-12-01 (split-adjusted). "100 symbols" is the fixed list in
`run_research.sh`: names large and liquid **today**, so it carries survivorship bias.

| Run | Trades | PF | Per trade | Closed-trade DD | Verdict |
|---|---|---|---|---|---|
| S1 rule, 15:30-15:55 | 1,515 | 0.52 | -$2.51 | 15.2% | NO-GO |
| S1 benchmark, every day | 2,721 | 0.55 | -$2.32 | 25.5% | NO-GO |
| S1 rule, to the close | 1,515 | 0.47 | -$3.05 | 18.5% | NO-GO |
| ORB walk-forward, 5 symbols, OOS | 212 | 0.91 | -$2.60 | 4.5% | NO-GO |
| ORB walk-forward, 100 symbols, OOS | 235 | 0.83 | -$5.17 | 8.4% | NO-GO |
| S2 rule, 100 symbols | 761 | 1.11 | +$2.25 | 4.7% | NO-GO |
| S2 benchmark (`volume_filter=false`) | 4,600 | 1.00 | -$0.02 | 17.7% | NO-GO |
| S3 rule, 100 symbols + SPY, $1M account | 2,280 | 0.79 | -$73.72 | 19.8% | NO-GO |
| S3 benchmark (`benchmark=true`) | 41,158 | 0.75 | -$4.04 | 18.9% | NO-GO |
| A/B benchmark, **preliminary** (see below) | 2,300 | 0.98 | -$0.79 | 20.3% | NO-GO |
| A rule, format 2 store (paired, below) | 592 | 1.28 | +$13.89 | 7.6% | NO-GO (absolute); no evidence vs benchmark |
| A/B benchmark, same store | 2,300 | 0.97 | -$1.08 | 24.7% | NO-GO |
| B rule, same store | 208 | 1.13 | +$3.18 | 3.5% | NO-GO; no evidence vs benchmark |

The A/B benchmark (top 5 positive morning returns at 10:00, held to 15:55) ran on a store
with the wrong symbols. A fetch command given in chat stripped every "U", so UNH, MU,
UBER, UPS and UAL became NH, M, BER, PS and AL. That store was also fetched before trade
counts existed (format 1), so A's rule refused to run on it, as designed. Re-run both on
the corrected format 2 refetch. Inference: -$0.79 on ~$5k positions is about -1.6 bps per
trade after ~4 bps of costs, so roughly +2.4 bps before costs. Plain morning momentum
held to the close is about flat before costs.

**A and B, paired (owner's `./run_ab.sh` on `8ea4ef0`, 2026-12-30,
`results/ab-20261230-0953`).** The store passed the check (exact symbols, format 2, trades
and VWAP on every bar). 480 matched days. Daily difference = rule minus control, bps.

| Rule | vs | Rule | Control | Daily diff | 95% daily / 5-day blocks | Verdict |
|---|---|---|---|---|---|---|
| A | benchmark | +32.89%, 592 tr, 301 days in, 2 LL | -9.91%, 2,300 tr, 460 days in, 55 LL | +7.43 | [-2.85, +17.71] / [-3.61, +18.47] | no evidence |
| A | count only (`use_vwap=false`) | +32.89% | **+41.01%**, 709 tr, 327 days in | -1.26 | [-3.14, +0.62] / [-3.09, +0.56] | no evidence |
| A | VWAP only (`use_trade_count=false`) | +32.89% | -12.16%, 2,294 tr, 51 LL | +7.98 | [-2.14, +18.10] / [-2.58, +18.54] | no evidence |
| B | benchmark | +2.65%, 208 tr, 116 days in | -9.91% | +1.82 | [-10.17, +13.81] / [-9.92, +13.56] | no evidence |
| B | `rank_by=return` | +2.65% | +3.08%, 208 tr | -0.09 | [-0.79, +0.60] | no evidence |

(LL = loss-limit days. Absolute verdicts: all NO-GO; A PF 1.28, count-only 1.29, B 1.13.)

What it says (development data, 2025-2026 has been seen):
- **The trade-count condition carries A; VWAP adds nothing.** VWAP alone looks like the
  benchmark (-12.16%, fully invested). Count alone is the best arm, +41.01%, and the VWAP
  condition on top of it costs -1.26 bps/day (interval just includes zero).
- **No arm beats the benchmark yet**, despite +33% vs -10%. The daily difference is noisy
  (sd ~115 bps) because the benchmark is ~94% invested and the rule ~24%: much of the
  difference is exposure, not selection. Inference from the numbers: the benchmark loses
  about 2 bps/day, so staying in cash alone is worth +2 of the rule's +7.4 bps.
- **B is not distinct from its ranking:** size-rank and return-rank pick the same 208
  trades' days with nearly the same result. The size threshold, not the ranking, makes the
  basket; it trades on 116 of 480 days.
- The 55 loss-limit days are the benchmark's: a 100%-invested basket trips the -2%
  kill switch on about 12% of days, which also truncates its losers and winners.

**D, burst scalp (owner's run on `b24c841`, 2026-12-30, `data/stocks100.db`, 480 days).**

| Arm | Trades | Return | PF | Avg R | Per trade | Notes |
|---|---|---|---|---|---|---|
| Rule | 7,956 | -50.22% | 0.72 | -0.15 | -$1.58 | 1,662 "max trades per day" rejections: ~17 trades a day |
| Benchmark | 9,192 | -50.92% | 0.80 | -0.11 | -$1.38 | 20 a day, every day (the cap) |

Paired: +0.23 bps/day [-4.34, +4.80]; same exposure -1.73 bps [-5.86, +2.41]. NO
EVIDENCE. Inference from the numbers: 25% positions on an account falling from $25k to
$12.5k are ~$3-6k, so -$1.58 is about -3 to -4 bps a trade, about the 4 bps of slippage per
round trip. 17 round trips a day x 25% x 4 bps is ~17 bps a day: 480 days of that is the
-50%. **The volume burst adds nothing before costs, and costs at this turnover are
ruinous.** **Confirmed by the slippage sensitivity below: even at zero cost D loses.** Same lesson
as S1 and S3, stronger: holds of minutes need
several bps of gross edge per trade, and minute bars can't model the spread a real scalp
pays on top.

**Slippage sensitivity (owner's run on `b24c841`, 2026-12-30; its output has the
"Same exposure" line that commit added).** Commission is already $0 in every
config; the cost is `paper.slippage_bps` (default 2 per market fill, standing in for
spread and impact). Re-run at 0 and 1:

| Run | slip 0 | slip 1 | slip 2 (default) |
|---|---|---|---|
| D rule | -8.90%, PF 0.96 | -33.46%, PF 0.82 | -50.22%, PF 0.72 |
| D benchmark | -4.31%, PF 0.99 | -32.40%, PF 0.88 | -50.92%, PF 0.80 |
| S2 rule (763 trades) | +9.63%, PF 1.15 | +8.15%, PF 1.13 | not re-run on `b24c841` (PF 1.11 on pre-review `b0abba4`) |
| S2 benchmark (4,600) | +15.12%, PF 1.06 | +6.62%, PF 1.02 | not re-run (PF 1.00 on `b0abba4`) |

Paired, every run: NO EVIDENCE. S2 same-exposure difference +1.45 bps/day [-1.42, +4.31]
at slip 0 and +1.43 [-1.44, +4.29] at slip 1.
- **D has no gross edge**: it loses with free fills, and the burst does worse than no
  burst. Dead regardless of broker.
- **S2's breakout has a small gross edge** (both arms positive at slip 0-1), and the RVOL
  filter's advantage per unit of exposure is a steady ~+1.4 bps/day, not yet significant.
  The rule trades 0.15x equity a day, so it barely cares about slippage; the benchmark
  (0.91x) does. S2 remains the best candidate for the untouched-range test, alongside A
  count-only.

Next (owner's call): freeze "A, count only" (`use_vwap=false`) as the candidate and
judge it once, `--paired` against the benchmark, on an untouched range (a 2021-2024
fetch), rather than tuning further here. An exposure-matched control (the benchmark at the
rule's daily exposure) would separate selection from exposure; it doesn't exist yet.

**Out of sample: A, count only, on 2021-2024 (owner's run, 2026-12-30).** Frozen rule
(`use_vwap=false`), run once with `--paired` on `data/stocks101_2021_2024.db`: the same
101 symbols, 1,005 sessions. Symbols listed after their IPO have fewer days (ARM 327,
RIVN 789, HOOD 862, COIN 936); the rest have all 1,005.

| 2021-2024 | Return | Trades | PF | Invested | Turnover | LL days |
|---|---|---|---|---|---|---|
| A count-only | +4.76% | 1,372 | 1.02 | 675/1,005 | 0.27x/day | 12 |
| Benchmark | -6.74% | 4,922 | 0.99 | 985/1,005 | 0.96x/day | 113 |

Paired: daily diff +0.39 bps (sd 116.87) [-6.84, +7.62]; 5-day blocks [-6.76, +7.54];
same exposure +0.59 bps [-2.74, +3.93]. **NO EVIDENCE.** In sample the daily diff was
+7.43 bps; out of sample it is +0.39. The 2025-2026 edge didn't carry over: A is dead, and
there's nothing to tune on 2021-2024 without spending the untouched range. That range is
still unseen by every other rule, so S2 (frozen) can be judged on it once.

**Out of sample: S2, frozen, on 2021-2024 (owner's run, 2026-12-30).** `configs/rvol_orb.toml`
unchanged, 2 bps, `--paired`, `data/stocks101_2021_2024.db` (split-adjusted, so the $5
floor stays as in the 2025-2026 runs), run once.

| 2021-2024 | Return | Trades | PF | Invested | Turnover | Closed-trade DD |
|---|---|---|---|---|---|---|
| S2 rule | +21.15% | 1,444 | 1.18 | 651/1,005 | 0.14x/day | 7.10% |
| Benchmark (`volume_filter=false`) | -16.28% | 9,824 | 0.97 | 985/1,005 | 0.94x/day | 32.53% |

Paired: daily diff +3.48 bps (t 1.73) [-0.47, +7.42]; 5-day blocks [-0.64, +7.59]; same
exposure (benchmark x0.15) +2.19 bps [+0.28, +4.11]. **NO EVIDENCE** by the rule set in
advance: two of the three intervals include zero, narrowly.

Unlike A, it didn't shrink. In sample (2025-2026, slip 0-1) the same-exposure difference
was about +1.4 bps/day [-1.4, +4.3]; out of sample, at higher costs, +2.19 [+0.28, +4.11].
PF 1.11-1.15 in sample, 1.18 out. The same-exposure line is the cost-fair one here: it
scales the benchmark's trading (and so its costs) to the rule's. Caveats: absolute return
is small (about 5% a year on $25k, flat overnight, invested on 65% of days, PDT off), and
the 100 names are still a 2026 list.

**Paper trading S2: built.** `paper` now warms the strategy on the 50 sessions before today
from the live feed (cached in `data/warmup/`), so S2 trades from its first live day;
`./run_paper_s2.sh` runs the frozen config on the same names plus SPY. SIP live data
(Alpaca's paid plan) is what was backtested; on the free IEX feed the volume rules see a
few percent of the tape, so an IEX run tests the plumbing, not the strategy. Untested
against a live Alpaca stream from this repo.

**Cost stress: S2 at 5 bps per side on 2021-2024 (owner's run).** Same frozen rule, same data.

| 2021-2024 | 2 bps | 5 bps |
|---|---|---|
| S2 rule | +21.15%, PF 1.18, $3.66/trade | +11.48%, PF 1.10, $1.99/trade |
| Benchmark | -16.28%, PF 0.97 | -48.50%, PF 0.88 |
| Daily diff, 95% | +3.48 [-0.47, +7.42] | +7.48 [+3.54, +11.42] |
| Same exposure, 95% | +2.19 [+0.28, +4.11] | +2.08 [+0.17, +4.00] |
| Verdict | NO EVIDENCE | RULE BEATS BENCHMARK |

**The 5 bps RULE BEATS is not a pass.** Higher costs hurt the benchmark (0.93x turnover a
day) about seven times as much as the rule (0.14x), so the plain daily difference grows
with costs whatever the signal does. The cost-fair line, the benchmark scaled to the
rule's trading, barely moves (+2.19 to +2.08 bps). The judgment stays the 2 bps run,
fixed in advance: NO EVIDENCE, narrowly. What the stress run does show: S2 survives
5 bps, losing about $0.56 a trade per extra bp per side, so it breaks even near 8-9 bps
per side (inference, linear in costs). A paired verdict compares arms with very
different turnover; read its daily line together with the exposure-matched one.

**Rerun after the audit fixes (`b538d6a`, owner's run, same commands and data).**

| 2021-2024 | 2 bps | 5 bps |
|---|---|---|
| Rule / benchmark | +21.15% / -16.28% (unchanged) | +11.48% / -48.50% (unchanged) |
| Exposure, capital-time | 0.09x / 0.48x a day | 0.09x / 0.48x a day |
| Daily diff, 95% (t, 1,005 days) | +3.48 [-0.47, +7.42] | +7.48 [+3.53, +11.43] |
| 5-day blocks, 95% (201 blocks) | [-0.67, +7.62] | [+3.31, +11.65] |
| Same exposure, 95% (refit, x0.18 / x0.19) | +2.25 [+0.57, +4.04] | +2.32 [+0.65, +4.11] |
| Verdict | NO EVIDENCE | RULE BEATS (cost-driven, as before) |

- **Every trade is the same in both arms**, so the inside-bar target fix never fired on
  S2 here: its entries fill at the open or don't fill.
- **The statistics barely moved.** With 1,005 days and 201 blocks the t and normal
  multipliers are nearly equal. The same-exposure interval, now capital-time and refit
  in each block resample, is a little *narrower* and further above zero (+0.57 vs +0.28).
- **The judgment stands:** the 2 bps run, fixed in advance, is NO EVIDENCE (daily and
  block intervals include zero, narrowly); the 5 bps RULE BEATS is still the benchmark
  paying more costs (same-exposure +2.25 -> +2.32). The one interval that is fair on
  both exposure and costs is above zero in both runs: a reason to paper-trade S2, not a
  pass.

Walk-forwards use 120 train / 20 test days with `--grid range_minutes=5,15,30 --grid
reward_risk=1.5,2,3`. S1 and S2 are single backtests of the fixed rule (nothing tuned).

What they say:
- **S1: no edge from the morning signal.** The rule loses about as much per trade as
  buying every day. Inference, not verified: -0.02 R at a 2% stop is about -4 bps per
  trade, close to the 2 bps slippage per market fill (`config.toml`). So the trades are
  roughly flat before costs, and costs are the loss.
- **ORB: the fixes made it less bad, not good.** Old run (`39faf07`): 316 trades, PF 0.75,
  -$7.74 per trade. On the 5 symbols, no train span reaches PF 1.3 even in sample (best
  1.27), and the chosen setting changes nearly every window.
- **ORB trade counts are PDT-capped (inference from the numbers).** The ORB runs use the
  default risk settings, so `enforce_pdt` is on: 3 day trades per 5 business days once
  equity is under $25k, and it starts at exactly $25k. ~360 test days x 3/5 is about 216
  trades, which fits both 212 and 235. So the 100-symbol run is **not** "ORB on 100
  symbols". It is the first breakout the engine sees in about 3 of every 5 days, and
  which one that is depends on processing order. To measure the rule itself, re-run with
  `--set risk.enforce_pdt=false`, like the S1 and S2 configs. The rejection counts aren't
  in the walk-forward report, so this isn't confirmed from output.
- **S3: no edge, and costs explain the whole loss.** The rule returned -16.81% and the
  benchmark -16.65%. Both were about 100% invested in half-hour holds on roughly 460
  days: 2,280 / 460 is about 5 names a day for the rule, and about 89 for the benchmark.
  At about 4 bps of slippage per round trip, that's 460 x 0.04% = about 18% simple
  (about -17% compounded): the whole loss. Per trade: -$73.72 on positions of about
  $200k, and -$4.04 on about $10k, both about -4 bps. So the 14:00 ranking adds nothing
  before costs, the same pattern as S1. **Lesson: half-hour holds need more than 4 bps
  of gross edge per trade.** That's why A, B and C hold until 15:55.
- **S2 beats its benchmark but misses the GO bar.** The benchmark's rejections (8,251 for
  max open positions, 3,286 for max trades per day) mean the position limits, not the
  signal, pick its trades.

### 2.2 Response to the six-strategy review (`HANDOFF_STRATEGIES_REVIEW.md`)

| # | Finding | What changed | Tests |
|---|---|---|---|
| 1 | Walk-forward runs start with empty strategy history (S3: 500 train trades, 0 test) | `Engine.warm_up`: before each train and test run the fresh strategy sees `--warmup-days` (default 50) prior trading days, orders off. `run_backtest(..., warmup=)`. `WalkForwardResult.trades` exposes the test trades. | `test_walkforward.py`: warmed test spans == one continuous replay, for A (20-session baseline) and S3 (monthly freeze); `warmup_days=0` reproduces the bug (no trades) |
| 2 | An absolute GO doesn't show the rule beat its benchmark; the benchmark was accepted as a grid axis | `StrategySpec.benchmark` declares each switch; `parse_grid` refuses it. New `paired.py`: same days, same cash, same costs; per-day net return difference, mean, sd, t, 95% interval, days invested, turnover, its own verdict. `backtest --paired`, `walkforward --paired` (benchmark arm on each window's chosen setting, own account). Plain verdict now "GO (absolute)". | `test_paired.py` (incl. the reviewer's identical-arms case: both GO, NO EVIDENCE) |
| 3 | S1 could buy after its exit; capped entries waited | Risk rejects a signal whose `exit_at` has passed; entry expiry capped at `exit_at`; every research config `entry_ttl_minutes = 1` (next bar or nothing); S1 decides only on the 15:29 bar | `test_spy_momentum.py`, `test_risk.py`, `test_rvol_orb.py::test_research_config_fills_on_the_next_bar_or_not_at_all` |
| 4 | S2's prior close: truncated sessions accepted; not nominal on adjusted data | `DailyLiquidity` prior close = the session's final minute (15:59 / 12:59). **Nominal floor not changed:** documented (README S2); fetch `--adjustment raw` for a nominal floor. Owner's call. | `test_rvol_orb.py`: truncated session, early close |
| 5 | S3 liquidity counted after-hours volume; zero-volume names could win seats | `DailyLiquidity` counts regular-session bars only; S3 needs median dollar volume > 0 | `test_rvol_orb.py`, `test_slot_momentum.py` (reviewer's after-hours case) |
| 6 | A/B failed on irrelevant fields or ignored symbols | `MorningBasket` drops ignored/excluded symbols before reading their data; `require_bar_fields` checks only the fields a condition uses (B: trades; A: per condition) | `test_*_momentum.py`: SPY without counts, B without VWAP |
| 7 | Benchmarks changed eligibility as well as the filter | Both arms need 20 complete prior mornings (`MorningBasket._complete`). Ablations: A `use_trade_count`/`use_vwap`, B `rank_by=return`. Synthetic PF numbers now published with exact seeds, symbols, days and config (README A, B). | `test_rule_and_benchmark_need_the_same_history`, ablation tests |

C: spec frozen in README (return anchor 09:30 open, A's universe, missing SPY = no entry
for either arm and counted, latest fill the 10:30 bar), with its acceptance test defined.

### 2.3 Response to the recheck (`HANDOFF_STRATEGIES_RECHECK.md`)

| # | Finding | What changed | Tests |
|---|---|---|---|
| 1 | A cross-session trade (missed EOD exit) got a clean paired verdict, turnover dated on the exit day | `paired`: any trade closing on a later session than it opened, in either arm, makes the comparison INCOMPLETE (counted per arm, `OVERNIGHT n`). Turnover and days invested are dated on the entry day. Each arm's own report still counts the realized trade. CLI and walk-forward both go through `compare`. | `test_a_trade_held_across_sessions_makes_the_comparison_incomplete` |
| 2 | One 09:29 SPY bar emptied S3's monthly universe | `DailyLiquidity` finalizes the prior session on ANY bar of a new day (pre-market too), still counting only regular-session bars. S3 ignores pre-market batches, so the day and the freeze start at 09:30. | `test_a_premarket_bar_on_the_freeze_day_changes_nothing` |
| 3 | `run_ab.sh` passed a zero-bar symbol | The check starts from the requested list: no bars, >2% of sessions missing (unless named in `ALLOW_PARTIAL`), bars without trades/VWAP, unexpected symbols, or a store period other than 2025-01-01..2026-12-01 all fail before any run | exercised on temporary stores |
| 4 | S2 counted a 09:29 bar in the opening range; `SessionSeries` accepted a weekend and a gap | S2 needs exactly 09:30..09:34 (pre-market bars never collected). `SessionSeries.add` refuses non-trading days; `window` checks every session, not just the ends. | `test_the_opening_range_is_exactly_0930_to_0934`, `test_session_series_needs_every_session_not_just_the_ends` |
| 5 | `walk_forward` (API) could select the benchmark as the rule | `_check_selection`: a grid may not mix rule and benchmark values of the switch; with `benchmark=` no candidate may be the control | `test_walk_forward_refuses_a_grid_that_mixes_rule_and_benchmark` |
| 6 | A zero-print prior morning gated B's rule but not its control; ablations only compared with the benchmark | History eligibility needs a *usable* window (shares and, if counted, prints) in both arms. `backtest --against strategy.NAME.KEY=V` pairs the rule with any variant; `run_ab.sh` compares A with each half and B size-rank with B return-rank directly. | `test_a_zero_print_prior_morning_gates_both_arms`, `test_cli_against_compares_two_variants_directly` |
| — | Independent-days interval; "flattened early" wording; control halts missing | A 5-day-block interval is reported too, and RULE BEATS needs both above zero (the recheck's +10,+10,+10,-5 example gives [+3.33, +9.17] daily vs [-1.10, +13.60] blocked, reproduced). "Loss-limit days ... tripped"; both arms' counts in the paired lines, walk-forward included. | `test_persistent_weekly_differences_widen_the_blocked_interval` |
| F3 | Sub-minute scheduled exits | `Signal` refuses an `exit_at` off a whole minute. Next bar or nothing is a one-minute limit: it may fill inside that minute at the limit. | `test_a_sub_minute_scheduled_exit_is_refused` |

Still open: the S2 price basis (nominal floor on adjusted data, owner's call) and a
point-in-time universe. C's spec now treats zero total SPY volume as missing VWAP.

### 2.4 Paired verdict: exposure check (found building D)

On a random walk the scalp made 2 trades, its benchmark 1,938 (-14.32%, all costs), and the
paired verdict said RULE BEATS BENCHMARK: the rule won by sitting in cash. `paired` now
adds a third interval, rule minus the benchmark scaled to the rule's turnover, and RULE
BEATS needs all three above zero plus 100+ rule trades. Re-reading A with this in mind: its
+7.43 bps/day was already NO EVIDENCE; at the rule's ~24% exposure much of it is cash.
Tests: `test_cash_cannot_beat_a_costly_benchmark`.

### 2.5 Daily strategies, first run (`run_daily.sh` on `5867692`, 2026-12-30)

Daily bars 2016-01-04 .. 2026-12-02 (2,745 days; the extra day past `--end` was a fetch
bug, fixed: Alpaca's `end` is inclusive), the 100 `run_research.sh` names plus SPY,
`--adjustment all`, $25k, defaults, no tuning.

| Run (2 bps) | Return | CAGR | Vol | Sharpe | Max DD | Invested | Turnover |
|---|---|---|---|---|---|---|---|
| Momentum top 10 | +3,821.49% | +40.05% | 34.8% | 1.14 | -37.4% | 90% | 6.1x/yr |
| Equal weight, all eligible | +557.40% | +18.87% | 20.9% | 0.93 | -34.7% | 90% | 0.4x/yr |
| Trend (SPY > 200-day) | +166.34% | +9.41% | 11.7% | 0.83 | -19.4% | 78% | 4.9x/yr |
| Hold SPY | +301.98% | +13.62% | 17.1% | 0.83 | -33.8% | 93% | 0.1x/yr |

Momentum paired: daily diff +8.05 bps [+2.99, +13.10], 21-day blocks [+2.69, +13.22],
same exposure the same (both 90% invested): **RULE BEATS BENCHMARK**. At 0 bps: +8.09 bps,
the same verdict; costs barely matter at 6x a year. Trend paired: -1.81 bps [-4.80, +1.18]:
**NO EVIDENCE**, as expected for a risk filter (same Sharpe, drawdown 19% vs 34%).

**Why the momentum result is not yet credible.** The universe is today's 100 largest,
most-traded names: NVDA, SMCI, PLTR, MSTR, COIN, AVGO, TSLA, ARM... picked in 2026
*because* they became big. A stock that became big by 2026 mostly got there through long
runs up, which is exactly what 12-1 momentum buys, and the equal-weight benchmark dilutes
those runs over 100 names. So this setup favours momentum over its benchmark by
construction. A 21-point-a-year excess return is also several times the published
large-cap momentum premium (a few points a year), which points the same way. Inference,
not measured: how much of the +8 bps a day is selection.

Before believing it:
1. **Point-in-time universe: built, not yet run.** `daytrader universe` fetches every US
   stock Alpaca lists (delisted too), keeps the ever-liquid ones, and `--param
   universe_size=100` makes only the 100 most-traded stocks at each month end eligible,
   for both arms (README "Point-in-time universe"). Run `./run_universe.sh` once: full
   period, each half, and 0 bps. Check its `Universe` line has no WARNING.
2. **Concentration: done (owner's run).** Without NVDA, SMCI, MSTR, PLTR, TSLA, COIN, AVGO
   and ARM in either arm: +1,327.33% vs +504.21%, Sharpe 0.94 vs 0.92, daily diff +4.27
   bps [-0.15, +8.70], blocks [-0.09, +8.42]: **NO EVIDENCE**. Eight hindsight names carry
   about half the edge, the rest isn't significant, and risk-adjusted the two arms are
   about equal. The other 91 names are still a hindsight list.
3. **Halves:** 2016-2021H1 and 2021H2-2026 separately (`daily --start/--end`, in
   `run_universe.sh`); an effect that is real should show in both.

**Point-in-time universe (owner's `run_universe.sh` on `5f07c75`, 2026-12-30).** Every US
stock Alpaca lists, delisted too, kept if ever liquid ($50M pre-filter); each month end
the 100 most-traded as of that day. The `Universe` check passed: the lowest cut-off was
$221.8M (2016-08-31), far above the pre-filter, so the filter dropped nothing that
belonged.

| Run (2 bps) | Rule | Benchmark | Vol | Sharpe | Max DD | Daily diff, 95% | Verdict |
|---|---|---|---|---|---|---|---|
| 2016-2026 | +754.58% | +241.01% | 40.9% / 20.4% | 0.69 / 0.66 | -63.2% / -34.1% | +5.85 [-0.79, +12.50] | NO EVIDENCE |
| to 2021-06-30 | +277.16% | +123.06% | 31.9% / 18.7% | 0.92 / 0.87 | -50.9% / -32.6% | +5.12 [-1.76, +12.00] | NO EVIDENCE |
| from 2021-07-01 | +136.38% | +54.63% | 49.5% / 22.6% | 0.57 / 0.47 | -56.4% / -35.7% | +6.99 [-4.63, +18.61] | NO EVIDENCE |
| 2016-2026, 0 bps | +767.47% | +242.32% | 40.9% / 20.4% | 0.69 / 0.66 | -63.1% / -34.1% | +5.90 [-0.75, +12.54] | NO EVIDENCE |

What it says:
- **The hindsight list likely made the edge (not tested).** On the 2026 list momentum
  beat its benchmark (+8.05 bps/day, significant); on a point-in-time universe it
  doesn't, in the full period or either half. A significant result in one universe and a
  nonsignificant one in another is not itself a test of their difference (the audit's
  point); the intervals overlap. The volatility evidence below points the same way.
- **The extra return is extra risk.** The rule runs at twice the benchmark's volatility,
  with a -63% drawdown, for the same Sharpe. Ten concentrated, high-beta names earn
  more in a rising market and lose more in a falling one. The paired "same exposure"
  line matches invested fraction (both 90%), not volatility, so it can't see this.
- **Costs are irrelevant here** (0 vs 2 bps changes almost nothing); this is not a
  cost problem.
- **Volatility-managed momentum (owner's `run_vol_momentum.sh` on `6fcaeb4`): NO EVIDENCE.**
  The scaling worked: picks held at 55% of equity on average (22-100%), volatility 20.3%
  vs the benchmark's 20.4%.

  | Run (2 bps) | Rule | Benchmark | Sharpe | Max DD | Daily diff, 95% | Same exposure, 95% |
  |---|---|---|---|---|---|---|
  | 2016-2026 | +440.00% | +241.01% | 0.86 / 0.66 | -37.8% / -34.1% | +1.67 [-1.44, +4.78] | +3.92 [+0.81, +7.03] |
  | to 2021-06-30 | +192.99% | +123.06% | 1.12 / 0.87 | -22.0% / -32.6% | +2.00 [-2.26, +6.27] | +4.60 [+0.37, +8.82] |
  | from 2021-07-01 | +85.32% | +54.63% | 0.64 / 0.47 | -30.3% / -35.7% | +1.24 [-3.36, +5.85] | +3.20 [-1.41, +7.81] |
  | 2016-2026, 0 bps | +444.87% | +242.32% | 0.87 / 0.66 | -37.7% / -34.1% | +1.69 [-1.42, +4.80] | +3.95 [+0.84, +7.05] |

  - At equal volatility the daily difference is the fair test, and it includes zero
    (t 1.05). By the rule set before the run, momentum is done.
  - **The "same exposure" interval above zero is not evidence here.** It scales the
    benchmark by invested fraction (x0.57), which leaves it at about 11-12% volatility
    against the rule's 20%: the rule's extra market exposure alone is worth roughly 2
    bps a day (inference: 0.43 x the benchmark's ~4.5 bps/day). That is why RULE BEATS
    needs all three intervals. For daily strategies that hold cash, a volatility-matched
    line would be the right third interval; not built.
  - The direction is consistent: a higher Sharpe in both halves (+0.25, +0.17), in line
    with the published result. Ten years can't confirm a Sharpe gap that size, and
    Alpaca's history starts in 2016, so this data can't settle it.
- Known gaps, unchanged: ticker reuse and missing delisting returns. The second cuts the
  other way: the benchmark holds the losers momentum avoids, so their missing final
  drops flatter the benchmark and the true difference could be somewhat larger. It
  wouldn't change the volatility point. Not measured.

### 2.7 S2 forward test: plan, fixed before the first day

From **2026-12-31** S2 runs forward, frozen: `configs/rvol_orb.toml` unchanged, the 100
`run_research.sh` names plus SPY (chosen before that day, so no hindsight going forward),
$25k, 2 bps. Nothing in the config or the list changes during the test; a change starts a
new test with a new date.

- **The record:** `./run_forward_s2.sh`, each evening after 16:20 ET. It fetches SIP minute
  bars from 2026-10-01 (warm-up) to the last complete day and runs `backtest --paired
  --start 2026-12-31`: both arms, the same fill model as every backtest. Free: historical
  SIP is on the free plan.
- **The live session:** `./run_paper_s2.sh` (SIP, Alpaca's paid live data) or `FEED=iex
  ./run_paper_s2.sh` (free). Since 2026-12-31 (after the first, simulated morning) it
  sends real orders to the Alpaca paper account (`--broker alpaca`) and Alpaca fills
  them. It checks that the system works in real time (warm-up, stream, restarts, EOD
  exits) and measures the fill model: `run_forward_s2.sh` sets its trades against the
  replay's, day by day. On SIP bars the same trades should appear; their P&L gap is
  Alpaca's fills against the backtest model. On IEX bars the signals differ, because the
  volume rules see a few percent of the tape. The forward record stays the SIP replay.
- **What it can show:** out of sample, S2's same-exposure edge was +2.25 bps/day with a
  standard error of about 0.88 bps over 1,005 days. At that size the forward interval
  excludes zero only after about 600 trading days (2.4 years) if the edge holds exactly,
  and about 1,200 (almost 5 years) for an 80% chance. So the next year can catch a broken implementation
  or a collapse, not confirm the edge. Expect NOT ENOUGH DATA until 50 days (10 blocks),
  then most likely NO EVIDENCE.
- **Checkpoints:** at 60 forward days, check that live and replay match (SIP) and that
  trades per day and invested days are like the backtest's (about 1.4 trades a day and
  65% of days invested). At 252 days, record the paired verdict as it stands.
- **Stop early** only if the rule's closed-trade drawdown passes 14.2% (twice the
  2021-2024 maximum of 7.10%), or for an implementation fault. Never because of the
  benchmark, and never by retuning.

### 2.6 Response to the math and logic audit (`HANDOFF_MATH_LOGIC_AUDIT.md`)

Fixed in the audit's order: fills and rebalances, then missing data and the universe, then
the statistics. Each example from the audit is a regression test.

| Finding | What changed | Tests |
|---|---|---|
| Unfilled exit treated as completed | `daily.simulate` keeps an instruction's untraded part outstanding (per symbol) and retries it at the symbol's next open until a new instruction replaces it. `DailyResult.unfilled` (never executed) and `stale` (held at an old close at the end) are printed as a WARNING. | `test_an_exit_without_an_open_is_retried_not_forgotten`, `test_an_instruction_that_never_finds_an_open_is_reported` |
| Monthly benchmark not rebalanced on a repeated target | A non-None target is an explicit rebalance even if the weights are unchanged; None means hold. Momentum instructs every month end; trend only when its signal changes (no churn). | `test_a_repeated_50_50_instruction_trades_the_drift_back` ($100 vs $112.50), `test_momentum_rebalances_its_picks_back_to_equal_weight_every_month_end`, trend `(2, 1)` trades |
| Missing volatility raised the allocation | `vol_scale` is None unless every pick and 90% of the basket have all 127 closes; then last month's scale is kept (cash if none). `daily` counts those months and says they are not risk-matched. | `test_a_missing_close_never_raises_the_vol_managed_allocation` |
| Burst: provable post-fill target ignored | `PaperBroker`: an entry filled inside a bar exits at its target on that bar when the close is through the target and the stop wasn't touched (long and short). A high through the target alone still proves nothing. Affects every limit-entry config, not just D. | `test_a_target_the_close_proves_was_crossed_after_an_inside_bar_fill_is_taken` (the audit's -$22.94 -> +$34.10), `test_an_inside_bar_fill_keeps_the_conservative_rules_when_the_close_proves_nothing` |
| No exposure to match; intraday matched turnover | A zero-exposure arm gives "match unavailable" and NOT ENOUGH DATA ("never invested"), never a scale of 0. Intraday exposure is capital-time (notional x share of the session held), not entry turnover. | `test_verdict_needs_enough_days_and_complete_data`, `test_exposure_is_capital_time_not_entry_turnover`, `test_arms_that_never_invested_are_not_compared` |
| Too much precision from too few blocks | Student t intervals (table to 30 df, Cornish-Fisher beyond); a trailing partial block counts (half a block or more on its own, else merged); fewer than 10 blocks is NOT ENOUGH DATA. Shared by intraday (5-day) and daily (21-day) in `paired.difference`. | `test_too_few_blocks_and_a_trailing_partial_block` ([-2.55, +16.55]), `test_persistent_weekly_differences_widen_the_blocked_interval` |
| Scale fitted on the same sample | The same-exposure interval resamples whole blocks (2,000, fixed seed) and refits the scale in each; percentile interval. | `test_the_exposure_scale_is_refit_in_each_resample` |
| 100-trade gate counted out-of-window trades; direction conflicts called "no evidence" | `Arm.trades` counts trades opened on compared days. Intervals entirely on opposite sides of zero are CONFLICTING. | `test_the_trade_gate_counts_only_trades_on_the_compared_days`, `test_cli_against_compares_two_variants_directly` (now CONFLICTING) |
| Underfilled months certified by a later full month | `Momentum.underfilled` records investable month ends with fewer than N members; the `Universe` line warns. | `test_an_underfilled_month_and_adjusted_only_prices_are_flagged` |
| Adjusted price under the $5 floor; ticker dedup | `universe` fetches unadjusted bars too and stores `raw_close` (plan format 2); the floor uses the as-traded close. A reused ticker is kept if any listing is a stock; `listings` column in `assets.csv`. Histories under one ticker still can't be split (no listing dates). | `test_the_price_floor_uses_the_as_traded_close`, `test_a_delisted_stock_is_kept_when_an_etf_reuses_its_ticker`, `test_raw_closes_come_from_the_raw_fetch_and_the_manifest_checks_the_file` |
| Missing SPY close froze the 200-day SMA; no-SPY gave NO EVIDENCE | Trend averages the last 200 closes within 220 sessions; days without a usable average are held and counted (WARNING). Never-invested arms: NOT ENOUGH DATA. | `test_one_missing_spy_close_costs_one_day_not_two_hundred`, `test_arms_that_never_invested_are_not_compared` |
| Duplicate symbol-days kept silently | Two bars for one symbol on one day is an error ("minute bars?"). | `test_two_bars_for_one_symbol_on_one_day_are_rejected` |
| Warm-up cache leaked constituents | `paper` replays only the current symbols from the cache (`feeds.warmup.replay`). | `test_a_reduced_list_replays_like_a_cold_cache_of_that_list` |
| Burst arms' eligibility; inclusive gate rounding | The 15-bar baseline check applies to both arms; gates compare with a 1e-9 tolerance. | `test_the_baseline_must_be_the_15_minutes_just_before_in_both_arms`, `test_a_move_of_exactly_the_minimum_passes_the_inclusive_gate` |
| Universe published in place; script trusted any nonempty file | Staged `.NAME.tmp` renamed into place; the json manifest (with the CSV's byte size, checked by `load_meta`) written last. `run_universe.sh` rebuilds unless the manifest exists with `"raw_close": true`. | `test_raw_closes_come_from_the_raw_fetch_and_the_manifest_checks_the_file` |

Not changed: no volatility-matched interval for daily strategies (the same-exposure line
still matches invested fraction); reused tickers still join two histories when Alpaca
lists both; delisting returns still missing. No parameter was tuned.

**Rerun list (fix order step 4), each from the same immutable inputs for both arms:**
1. `./run_universe.sh`: rebuilds the universe (format 2, as-traded closes), then plain
   momentum full/halves/0 bps. Check the `Universe` line and that no WARNING is printed.
2. `./run_vol_momentum.sh`: vol-managed momentum on the rebuilt file.
3. `./run_daily.sh`: hindsight momentum and trend (rebalancing and trend inputs changed).
4. **Done** (section 2.1, "Rerun after the audit fixes"): unchanged trades and verdicts.
   S2 2021-2024 `--paired` at 2 bps (and the 5 bps stress): the inside-bar target, the
   capital-time exposure and the new intervals all apply. This is the one that matters.
5. `run_research.sh` / `run_ab.sh` for S1, S3, A, B, D only if a verdict is to be
   quoted again; they were dead on gross edge, which these fixes don't create.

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
  the TOML file. One config file per strategy; `--paired` flips the declared benchmark
  switch (`StrategySpec.benchmark`) itself.
- **Walk-forward warm-up** (`Engine.warm_up`): a strategy's history comes from bars before
  the run, orders off. Any new lookback is covered as long as it fits in `--warmup-days`.
- **`strategies/universe.py`** (point-in-time, from bars already seen):
  - `SessionSeries(n)`: one value per symbol per trading day. `window()` returns values
    only if they cover **exactly** the previous n trading days. A gap gives None, never
    older days.
  - `DailyLiquidity(n)`: prior close (the final minute's) and median daily dollar volume
    (sum of close x volume over the regular-session minute bars).
- **`market.et(day, wall)`**, `trading_day`, `session_close` (early closes),
  `business_days_back`.
- `fetch --adjustment raw|split|dividend|all` (default `split`; use `all` when prices are
  compared across days).
- **Bar sources** (`feeds/store.py`): `BarSource` = `days()` + `bars(first, last)`.
  `MemoryBars` wraps a list (CSV, synthetic). `BarStore` is the on-disk store.
  `backtest`, `walkforward` and `fetch --out` take a `.db` path for a store and any other
  path for a CSV.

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

**Built** (`strategies/slot_momentum.py`, `configs/slot_momentum.toml`,
`tests/test_slot_momentum.py`). How the open issues were settled:
- Slot return = 14:29 close / 13:59 close - 1. The entry decision is at the end of 13:59
  (fills at the 14:00 open); `exit_at` 14:30 fills at the 14:30 open.
- **Full sessions:** `SessionSeries(n, full_sessions_only=True)` counts only 16:00-close
  sessions (`market.full_sessions_back`, `is_full_session`), so an early close isn't a
  gap. A test proves the plain series would break the score.
- SPY is `market_symbol`: it's needed in the data and is never ranked or traded.
- **Benchmark = trades, decided by the owner:** `benchmark=true` buys every eligible stock
  at 100/N % in the same engine, with the same fills and costs. Both runs use a $1M
  research account (`[paper] starting_cash`), so ~1% positions round to whole shares.
  Compare return %, PF and avg R, not $ per trade. `max_position_pct = 20` caps a
  benchmark position only when fewer than 5 names are eligible.
- **Freeze monthly:** the universe is chosen on the first minute of the month's first
  session, from the previous 20 sessions' median dollar volume. A month whose first
  session isn't in the data gets no universe. That's strict, and it costs a walk-forward
  window up to a month of warm-up, but walk-forward isn't needed here: nothing is tuned.
- `top_n` (5) and `universe_size` (100) are settings. The slot (14:00-14:30) and the
  20-session lookback are constants, so nobody can search over them by accident.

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
   - **Memory (CSV path, unchanged):** `load_csv` and `fetch --out x.csv` build one
     in-memory list. Measured **264 bytes per `Bar`**. Your 5-symbol file is about 186k
     bars per symbol, so 500 symbols over the same 23 months is about 93M bars, roughly
     **25 GB of RAM** (and a ~6 GB CSV). Fine for a handful of symbols, not for 100+.
   - **Done: the `.db` bar store** (`feeds/store.py`, `tests/test_store.py`). How it works:
     - One SQLite file. The `bars` table is keyed `(symbol, ts)` (`WITHOUT ROWID`, ts =
       Unix seconds of the bar start). A read opens one cursor per symbol, ordered by
       time, and merges them with `heapq.merge` on `(ts, symbol)`. Memory is about one row
       per symbol, whatever the history length.
     - `fetch --out x.db` downloads and commits **one symbol per transaction**. A rerun of
       the same command skips finished symbols. A failure mid-symbol stores nothing for
       that symbol. A symbol with no bars is stored as empty (with a warning) so it isn't
       retried. Peak memory is one symbol's bars (~186k bars, ~50 MB).
     - `meta` records format, feed, adjustment, start and end. Any mismatch on a later
       `fetch` is an error, so one file can't mix adjustments. A different range needs a
       new file: **appending a later date range isn't supported yet.**
     - `walk_forward` now takes a `BarSource` (or plain bars, wrapped in `MemoryBars`). Each
       train/test run reads only `days[0]..days[-1]` from the source. That's exact because
       window days are a contiguous slice of `source.days()`. Tested: walk-forward on the
       store gives a result **identical** to walk-forward on the same bars in memory, and
       `backtest` on a store prints the same report as on the CSV.
     - Opening a missing file, a journal or a non-store `.db` is an error, never an empty
       store. Reads are read-only (`mode=ro`).
   - **Measured at 100 symbols** (`run_research.sh`, owner's home machine, macOS
     `/usr/bin/time -l`), 100 symbols x 2025-01-01..2026-12-01, about 18.6M bars:

     | | Measured |
     |---|---|
     | Peak memory, ORB 3x3 walk-forward | **42.6 MB** (in memory it would be ~4.9 GB) |
     | Peak memory, S2 backtests | 36-44 MB |
     | Store file | 1.0 GB, about 57 bytes per bar |
     | `fetch`, 100 symbols | 2,267 s (38 min) |
     | S2 backtest | 73-80 s, about 240k bars/s |
     | ORB 3x3 walk-forward (18 windows) | 2,968 s (49.5 min) |
     | S1 backtest, SPY, 1.07M bars | 10.7 s |

     Linear guess for 500 symbols: a ~3 h fetch, ~5 GB file, ~4 h per 3x3 walk-forward,
     memory flat. Reads cost more than the engine: on synthetic data here, about 480k
     bars/s read from the store vs 1.8M bars/s for the engine on in-memory bars. About 40%
     of read time is `Bar` construction and validation; caching timestamps saves only
     ~7%. If 500-symbol walk-forwards are needed, run grid points in parallel processes
     (the speedup is about the core count). Holding a train window in memory to share
     across grid points would cost ~1.2 GB per window at 100 symbols.
   - **No CSV-to-store import.** An existing CSV keeps working as a CSV. To move it to a
     store, refetch it with `--out x.db`.
   - **Point-in-time universe:** there's no list of what was listed and liquid on each past
     date. Fetching today's top 500 builds in survivorship bias. Alpaca's asset list is
     current; whether it serves bars for delisted tickers is unverified.
   - Fetch time: rate-limited pagination (10k bars a page). Expect tens of minutes to hours
     for hundreds of symbols; check Alpaca's current free-plan limit.

## 7. Recommended next steps

1. ~~Run S1 and S2 on real data; re-run the ORB walk-forward~~ **Done** (section 2.1):
   all NO-GO.
2. ~~Measure the store at scale~~ **Done** (section 6): flat memory, ~50 min per
   100-symbol 3x3 walk-forward.
3. ~~Run S3~~ **Done** (section 2.1): NO-GO. Both the rule and its benchmark lose about
   the cost of trading.
   - Optional, cheap: re-run the ORB walk-forward with `--set risk.enforce_pdt=false` to
     see the rule without the PDT cap.
4. **New strategies A, B, C, in that order** (agreed 2026-12-29). Each is simple and
   long-only, holds up to 5 names x 20% until 15:55, and has a benchmark that drops its one
   new filter:
   - **A, participation momentum: built** (`strategies/participation_momentum.py`,
     `configs/participation_momentum.toml`, README section A). At 10:00, the 5 highest
     positive morning returns (09:59 close / 09:30 open - 1) with relative trade count >= 2
     (trades 09:30-09:59 vs the same window over the previous 20 sessions) and the 09:59
     close above session VWAP. Stop at the 09:30-09:59 low, flat at 15:55. Benchmark: top 5
     by morning return, no filters. Details as built:
     - The window must be complete (30 bars); an incomplete one isn't added to the
       baseline, so it's a gap for the next 20 sessions (same as S2).
     - Session VWAP = sum(bar VWAP x volume) / sum(volume) over the window.
     - The rule raises on bars without `trades`/`vwap`, rather than trading unfiltered.
       The benchmark never reads them.
     - `ignored_symbols` (default SPY) keeps index ETFs in the store out of the ranking.
     - To run: refetch into a format 2 store, then rule plus benchmark (README section A).
   - **B, big-print momentum: built** (`strategies/big_print_momentum.py`,
     `configs/big_print_momentum.toml`, README section B). At 10:00, among up-morning
     stocks, the 5 highest ratios of average trade size (volume / trades, 09:30-09:59) to
     its 20-session norm, ratio >= 1.5. Stop at the morning low, flat at 15:55. Benchmark:
     the same stocks ranked by morning return.
     - A and B share `strategies/morning.py` (`MorningBasket`: universe, complete window,
       positive morning, top N, stop, sizing). Subclasses give `_measure`, today's statistic
       recorded for the 20-session baseline, seen for every complete window, and `_judge`,
       which filters and ranks. The refactor left A's tests and two random-walk results
       identical.
     - **B's benchmark = A's benchmark** (tested), so one benchmark run serves both.
     - A window with 0 trades has no size: it isn't added, so it's a gap for 20 sessions.
     - Caveat: one block print (a prearranged cross) can make the average look
       institutional with no buying behind it; minute bars can't separate the two.
   - **C, market-regime trend: spec frozen** (README section C, 2026-12-30). Write the
     matched-basket acceptance test first, then the strategy.
   - **Prerequisite for A and B: done in code, data not refetched yet.** `Bar.trades`
     (Alpaca `n`) and `Bar.vwap` (Alpaca `vw`) are None when the source lacks them, kept
     by `parse_bar` (REST and stream), the CSV (optional `trades`, `vwap` columns) and the
     store (format 2). Format 1 stores still read, with both None, but refuse additions.
     `data/stocks100.db` is format 1, so A and B need a refetch into a new file (~40 min).
     Synthetic bars derive them from values already drawn, so every seed's prices (and
     documented demo numbers) are unchanged. Trade count is trades, not orders: real
     order counts need order-book data Alpaca doesn't provide historically. Live paper
     streams IEX, so its counts are a fraction of the SIP counts in backtests.
   - **Judge on untouched data:** 2025-2026 has been seen. Develop there, then judge on a
     fresh 2021-2024 fetch.
5. **S5 and S4: paused** (owner's decision, 2026-12-29). The specs and blockers in section
   5 still apply. S5 needs historical quotes and an earnings source; S4 needs a separate
   two-leg simulator, industry data and borrow data.
6. Reserve a final date range that **no** strategy is tuned on, and judge all of them there
   once.
7. **Next run (from the review):** S2 and its control, frozen, on one untouched date range
   with `backtest --paired`. Report trade counts, days invested and paired net returns.
   For A/B, first check the refetched symbol list and trade-count/VWAP coverage by symbol
   and session, then rule, ablations and benchmark, each `--paired`.

## 8. Gotchas

- **Paper vs backtest volume:** history is SIP; live paper streams IEX, a few percent of
  volume. Dollar-volume floors and RVOL won't match. A paper session also starts with no
  history, so S1 can't see yesterday's close and S2 needs 20 sessions. Walk-forward warms
  strategies up; paper sessions don't yet.
- **No buying-power check**, and no fractional shares.
- **PDT** is enforced by default (3 day trades per 5 days under $25k); research configs turn it
  off and say so.
- **Calendar:** one-off closures listed from 2001; early-close rules checked against 2025-26.
- Bars are regular-session only; there is no pre-market or closing auction.
- **Lint:** `uvx --index-url <walmart pypi> --native-tls ruff check src tests` reports 35
  findings. Nearly all are I001 import order in tests (the local `helpers` module is sorted
  as third-party), plus a few B008/C408/UP017/SIM117/PLR0402/PYI034. Mostly pre-existing and
  not fixed yet; 29 are auto-fixable. Worth one separate cleanup commit.
