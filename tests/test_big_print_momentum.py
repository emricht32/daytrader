"""Strategy B: big-print momentum (average trade size vs its norm, 10:00 to 15:55)."""

from __future__ import annotations

from dataclasses import replace
from datetime import time
from pathlib import Path

import pytest

from daytrader.config import apply_overrides, load_settings
from daytrader.market import et
from daytrader.models import Bar
from daytrader.runner import run_backtest
from daytrader.strategies import (
    BigPrintMomentum, BigPrintMomentumConfig, ParticipationMomentum, ParticipationMomentumConfig,
)

from test_participation_momentum import DAYS, TODAY, history, morning, picked, signals

CONFIG = Path(__file__).parents[1] / "configs" / "big_print_momentum.toml"
BENCHMARK = BigPrintMomentumConfig(size_filter=False)
# history(): 10,000 shares and 10 trades a bar, so 1,000 shares a print is every day's norm.
# Today with trades=4 is 2,500 a print: ratio 2.5.


def test_buys_up_mornings_with_big_prints_ranked_by_the_size_ratio():
    bars = history("AAA", "BBB") + morning("AAA", end=101.0, trades=4) + morning("BBB", end=102.0, trades=6)
    picks = signals(BigPrintMomentum(), bars)
    assert [(minute, s.symbol) for minute, s in picks] == [(et(TODAY, time(9, 59)), "AAA"), (et(TODAY, time(9, 59)), "BBB")]
    # AAA first: ratio 2.5 beats BBB's 1.67, though BBB's morning (+2%) is stronger
    aaa = picks[0][1]
    assert aaa.reason == "morning +1.00%, trade size x2.5"
    assert aaa.size_pct == 20.0 and aaa.stop == pytest.approx(100.0) and aaa.target == float("inf")


@pytest.mark.parametrize(
    ("case", "bars"),
    [
        ("small prints", history("AAA") + morning("AAA", trades=8)),  # 1,250 a print: ratio 1.25
        ("down morning", history("AAA") + morning("AAA", end=99.0, trades=4)),
        ("incomplete window", history("AAA") + morning("AAA", trades=4, skip=("09:59",))),
        ("19 sessions of history", history("AAA", days=DAYS[1:-1]) + morning("AAA", trades=4)),
        ("no prints today", history("AAA") + morning("AAA", trades=0)),
        ("illiquid", history("AAA", volume=1_000, trades=1) + morning("AAA", trades=1, volume=1_000)),
    ],
)
def test_not_picked(case, bars):
    assert picked(BigPrintMomentum(), bars) == [], case


def test_no_vwap_condition_unlike_a():
    bars = history("AAA") + morning("AAA", trades=4, vwap_offset=5.0)  # 09:59 close far below VWAP
    assert picked(BigPrintMomentum(), bars) == ["AAA"]


def test_ignored_and_excluded_symbols_are_never_picked():
    bars = history("SPY", "WMT", "AAA") + [b for s in ("SPY", "WMT", "AAA") for b in morning(s, trades=4)]
    assert picked(BigPrintMomentum(excluded=frozenset({"WMT"})), bars) == ["AAA"]


def test_benchmark_ranks_by_morning_return_and_matches_a_s_benchmark():
    symbols = [f"S{n}" for n in range(1, 8)]
    today = [b for n, s in enumerate(symbols, start=1) for b in morning(s, end=100 + n / 10, trades=n)]
    today += morning("DOWN", end=99.0, trades=1)
    bars = history(*symbols, "DOWN") + today
    b_benchmark = picked(BigPrintMomentum(BENCHMARK), bars)
    assert b_benchmark == ["S7", "S6", "S5", "S4", "S3"]  # by return; the size rule would pick S1 first
    assert b_benchmark == picked(ParticipationMomentum(ParticipationMomentumConfig(participation_filter=False)), bars)
    # the rule: ratios 10, 5, 3.3, 2.5, 2.0 (S6's 1.67 also qualifies, but top 5; S7's 1.43 doesn't)
    assert picked(BigPrintMomentum(), bars) == ["S1", "S2", "S3", "S4", "S5"]


def test_without_trade_counts_the_rule_stops_but_the_benchmark_runs():
    blind = [replace(b, trades=None, vwap=None) for b in history("AAA") + morning("AAA", trades=4)]
    with pytest.raises(ValueError, match="big_print_momentum needs"):
        picked(BigPrintMomentum(), blind)
    assert picked(BigPrintMomentum(BENCHMARK), blind) == ["AAA"]


def test_end_to_end_with_the_research_config():
    later = [Bar("AAA", et(TODAY, time(h, m)), o, o, o, o, 10_000, 10, o)
             for (h, m), o in (((10, 0), 101.05), ((15, 55), 103.0))]
    bars = sorted(history("AAA", "BBB") + morning("AAA", trades=4) + morning("BBB", end=100.5) + later,
                  key=lambda b: (b.ts, b.symbol))
    settings = load_settings(CONFIG)
    (trade,) = run_backtest(settings, bars).trades  # BBB: normal print size, not picked
    assert (trade.symbol, trade.opened_at, trade.closed_at, trade.exit_reason) == (
        "AAA", et(TODAY, time(10)), et(TODAY, time(15, 55)), "eod")
    assert trade.qty == 49  # 20% of $25,000 at the 101.10 entry limit

    benchmark = run_backtest(apply_overrides(settings, ["strategy.big_print_momentum.size_filter=false"]), bars)
    assert [t.symbol for t in benchmark.trades] == ["AAA"]  # BBB is picked but has no 10:00 bar to fill on


def test_needs_trade_counts_but_not_vwap():
    """Review F6: a valid volume/count window was rejected only because VWAP was absent."""
    bars = [replace(b, vwap=None) for b in history("AAA") + morning("AAA", trades=4)]
    assert picked(BigPrintMomentum(), bars) == ["AAA"]


def test_an_ignored_symbol_without_trade_counts_never_stops_the_run():
    """Review F6: SPY with no trade counts aborted an otherwise eligible AAA pick."""
    spy = [replace(b, trades=None, vwap=None) for b in history("SPY") + morning("SPY", trades=4)]
    assert picked(BigPrintMomentum(), spy + history("AAA") + morning("AAA", trades=4)) == ["AAA"]


def test_rule_and_benchmark_need_the_same_history():
    """Review F7: with one prior morning incomplete, the rule skipped AAA but the benchmark
    bought it, so the comparison mixed the filter with an eligibility change."""
    gap = DAYS[5]
    bars = history("AAA", days=[d for d in DAYS[:-1] if d != gap]) + morning("AAA", gap, end=100.0, skip=("09:45",))
    bars += morning("AAA", trades=4)
    assert picked(BigPrintMomentum(), bars) == [] and picked(BigPrintMomentum(BENCHMARK), bars) == []


def test_a_zero_print_prior_morning_gates_both_arms():
    """Recheck 6: all timestamps present, one prior morning with no shares or prints. The
    rule skipped AAA (no trade size that day) but the benchmark bought it."""
    silent = DAYS[5]
    bars = [replace(b, volume=0, trades=0) if b.ts.date() == silent and b.ts.hour < 10 else b for b in history("AAA")]
    bars += morning("AAA", trades=4)
    assert picked(BigPrintMomentum(), bars) == [] and picked(BigPrintMomentum(BENCHMARK), bars) == []


def test_rank_by_return_ablation_keeps_the_threshold_and_changes_only_the_ranking():
    symbols = [f"S{n}" for n in range(1, 8)]
    bars = history(*symbols) + [b for n, s in enumerate(symbols, start=1) for b in morning(s, end=100 + n / 10, trades=n)]
    # ratios 10, 5, 3.3, 2.5, 2.0, 1.67 pass 1.5 (S7's 1.43 doesn't); ranked by return instead
    assert picked(BigPrintMomentum(BigPrintMomentumConfig(rank_by="return")), bars) == ["S6", "S5", "S4", "S3", "S2"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [({"top_n": 0}, "top_n"), ({"min_size_ratio": 0}, "min_size_ratio"), ({"rank_by": "volume"}, "rank_by")],
)
def test_bad_settings_are_errors(kwargs, message):
    with pytest.raises(ValueError, match=message):
        BigPrintMomentumConfig(**kwargs)
