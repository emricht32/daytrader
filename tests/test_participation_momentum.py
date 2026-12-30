"""Strategy A: participation momentum (relative trade count + VWAP, 10:00 to 15:55)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, time, timedelta
from pathlib import Path

import pytest

from daytrader.config import apply_overrides, load_settings
from daytrader.market import et, is_trading_day
from daytrader.models import Bar
from daytrader.runner import run_backtest
from daytrader.strategies import ParticipationMomentum, ParticipationMomentumConfig

from helpers import minutes

CONFIG = Path(__file__).parents[1] / "configs" / "participation_momentum.toml"


def trading_days(start: date, count: int) -> list[date]:
    days, day = [], start
    while len(days) < count:
        if is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return days


DAYS = trading_days(date(2026, 1, 5), 21)  # 20 history sessions (spans MLK Day) + the test day
TODAY = DAYS[-1]
BENCHMARK = ParticipationMomentumConfig(participation_filter=False)


def morning(symbol, day=TODAY, *, start=100.0, end=101.0, trades=10, vwap_offset=0.0, volume=10_000, skip=()):
    """The 30 bars 09:30-09:59, drifting from ``start`` (09:30 open) to ``end`` (09:59
    close). Each bar's VWAP is its midpoint plus ``vwap_offset``. 30 x 10,000 shares x ~$100
    is ~$30M a day, enough for the $25M liquidity floor."""
    out = []
    for i, m in enumerate(minutes("09:30", "10:00")):
        o, c = start + (end - start) * i / 30, start + (end - start) * (i + 1) / 30
        hour, minute = map(int, m.split(":"))
        if m not in skip:
            out.append(Bar(symbol, et(day, time(hour, minute)), o, max(o, c), min(o, c), c, volume, trades, (o + c) / 2 + vwap_offset))
    return out


def closing_bar(symbol, day, price=100.0, *, volume=10_000, trades=10, **_):
    """The session's final minute (15:59): the prior close the liquidity filter needs."""
    return Bar(symbol, et(day, time(15, 59)), price, price, price, price, volume, trades, price)


def history(*symbols, days=DAYS[:-1], **kwargs):
    """Flat mornings at 100 with 10 trades a bar (300 trades is each window's baseline), and
    each session's 15:59 closing bar."""
    return [
        b for day in days for symbol in symbols
        for b in [*morning(symbol, day, start=100.0, end=100.0, **kwargs), closing_bar(symbol, day, **kwargs)]
    ]


def signals(strategy, bars):
    by_minute: dict = {}
    for b in sorted(bars, key=lambda b: (b.ts, b.symbol)):
        by_minute.setdefault(b.ts, []).append(b)
    return [(minute, s) for minute, group in by_minute.items() for s in strategy.on_minute(group)]


def picked(strategy, bars):
    return [s.symbol for _, s in signals(strategy, bars)]


# -- the rule --------------------------------------------------------------------------


def test_buys_up_mornings_with_heavy_trading_above_vwap_ranked_by_return():
    bars = history("AAA", "BBB") + morning("AAA", end=101.0, trades=25) + morning("BBB", end=102.0, trades=25)
    picks = signals(ParticipationMomentum(), bars)
    assert [(minute, s.symbol) for minute, s in picks] == [(et(TODAY, time(9, 59)), "BBB"), (et(TODAY, time(9, 59)), "AAA")]
    # decided on the 09:59 close (at 10:00): fills at the 10:00 open; BBB's morning is stronger
    aaa = picks[1][1]
    assert aaa.size_pct == 20.0 and aaa.stop == pytest.approx(100.0)  # 1/5 of equity, stop at the morning low
    assert aaa.exit_at is None and aaa.target == float("inf")  # no take-profit: the 15:55 flatten exits
    assert aaa.reason.startswith("morning +1.00%, trades x2.5, above VWAP")  # 750 trades vs 300 on each prior day


@pytest.mark.parametrize(
    ("case", "bars"),
    [
        ("few trades", history("AAA") + morning("AAA", trades=15)),  # 1.5x the norm
        ("below VWAP", history("AAA") + morning("AAA", trades=25, vwap_offset=2.0)),
        ("down morning", history("AAA") + morning("AAA", end=99.0, trades=25)),
        ("incomplete window", history("AAA") + morning("AAA", trades=25, skip=("09:45",))),
        ("19 sessions of history", history("AAA", days=DAYS[1:-1]) + morning("AAA", trades=25)),
        ("history gap", [b for b in history("AAA") if not (b.ts.date() == DAYS[5] and b.ts.minute == 40)]
         + morning("AAA", trades=25)),
        ("illiquid", history("AAA", volume=1_000) + morning("AAA", trades=25, volume=1_000)),  # ~$3M a day
    ],
)
def test_not_picked(case, bars):
    assert picked(ParticipationMomentum(), bars) == [], case


def test_top_n_ranks_by_morning_return_not_by_trade_count():
    symbols = [f"S{n}" for n in range(1, 8)]
    today = [b for n, s in enumerate(symbols, start=1) for b in morning(s, end=100 + n / 10, trades=100 - n * 5)]
    assert picked(ParticipationMomentum(), history(*symbols) + today) == ["S7", "S6", "S5", "S4", "S3"]


def test_ignored_and_excluded_symbols_are_never_picked():
    bars = history("SPY", "WMT", "AAA") + [
        b for s, end in (("SPY", 105.0), ("WMT", 104.0), ("AAA", 101.0)) for b in morning(s, end=end, trades=25)
    ]
    assert picked(ParticipationMomentum(excluded=frozenset({"WMT"})), bars) == ["AAA"]


# -- benchmark -------------------------------------------------------------------------


def test_benchmark_drops_the_trade_count_and_vwap_conditions_only():
    bars = history("AAA", "BBB", "CCC", "DDD") + morning("AAA", trades=10) + morning("BBB", end=102.0, vwap_offset=5.0) \
        + morning("CCC", end=99.0, trades=25) + morning("DDD", end=103.0, skip=("09:31",))
    assert picked(ParticipationMomentum(BENCHMARK), bars) == ["BBB", "AAA"]  # CCC: down; DDD: incomplete
    assert picked(ParticipationMomentum(), bars) == []


def test_without_trade_counts_the_rule_stops_but_the_benchmark_runs():
    blind = [replace(b, trades=None, vwap=None) for b in history("AAA") + morning("AAA", trades=25)]
    with pytest.raises(ValueError, match="participation_momentum needs each bar's trades"):
        picked(ParticipationMomentum(), blind)
    assert picked(ParticipationMomentum(BENCHMARK), blind) == ["AAA"]


def test_an_ignored_symbol_without_trade_counts_never_stops_the_run():
    spy = [replace(b, trades=None, vwap=None) for b in history("SPY") + morning("SPY", trades=25)]
    assert picked(ParticipationMomentum(), spy + history("AAA") + morning("AAA", trades=25)) == ["AAA"]


def test_rule_and_benchmark_need_the_same_history():
    gap = DAYS[5]
    bars = history("AAA", days=[d for d in DAYS[:-1] if d != gap]) + morning("AAA", gap, end=100.0, skip=("09:45",))
    bars += morning("AAA", trades=25)
    assert picked(ParticipationMomentum(), bars) == [] and picked(ParticipationMomentum(BENCHMARK), bars) == []


@pytest.mark.parametrize(
    ("ablation", "today", "drop", "expected"),
    [
        # trade count only: heavy trading, close BELOW VWAP; runs without VWAP data
        ({"use_vwap": False}, {"trades": 25, "vwap_offset": 5.0}, "vwap", ["AAA"]),
        # VWAP only: normal trading, close above VWAP; runs without trade counts
        ({"use_trade_count": False}, {"trades": 10}, "trades", ["AAA"]),
        ({"use_vwap": False}, {"trades": 10}, "vwap", []),  # the trade-count half still applies
        ({"use_trade_count": False}, {"trades": 25, "vwap_offset": 5.0}, "trades", []),  # the VWAP half still applies
    ],
)
def test_ablations_drop_one_condition_and_its_data_need(ablation, today, drop, expected):
    bars = [replace(b, **{drop: None}) for b in history("AAA") + morning("AAA", **today)]
    assert picked(ParticipationMomentum(ParticipationMomentumConfig(**ablation)), bars) == expected
    with pytest.raises(ValueError, match=f"needs each bar's {drop}"):
        picked(ParticipationMomentum(), bars)  # the full rule needs both


# -- through the engine ----------------------------------------------------------------


def test_end_to_end_with_the_research_config():
    later = [Bar("AAA", et(TODAY, time(h, m)), o, o, o, o, 10_000, 10, o)
             for (h, m), o in (((10, 0), 101.05), ((12, 0), 102.0), ((15, 55), 103.0))]
    bars = sorted(history("AAA", "BBB") + morning("AAA", trades=25) + morning("BBB", end=100.5) + later,
                  key=lambda b: (b.ts, b.symbol))
    settings = load_settings(CONFIG)
    (trade,) = run_backtest(settings, bars).trades  # BBB: 1x trades, not picked
    assert (trade.symbol, trade.opened_at, trade.closed_at, trade.exit_reason) == (
        "AAA", et(TODAY, time(10)), et(TODAY, time(15, 55)), "eod")
    assert trade.entry_price == pytest.approx(101.05 * 1.0002)  # the 10:00 open plus slippage
    assert trade.qty == 49  # 20% of $25,000 at the 101.10 entry limit (signal 101, stop 100, 0.1 R)

    benchmark = run_backtest(apply_overrides(settings, ["strategy.participation_momentum.participation_filter=false"]), bars)
    assert sorted(t.symbol for t in benchmark.trades) == ["AAA"]  # BBB has no 10:00 bar to fill on


@pytest.mark.parametrize(("kwargs", "message"), [({"top_n": 0}, "top_n"), ({"min_relative_trades": 0}, "min_relative_trades")])
def test_bad_settings_are_errors(kwargs, message):
    with pytest.raises(ValueError, match=message):
        ParticipationMomentumConfig(**kwargs)


def test_ignored_symbols_load_from_toml(tmp_path):
    path = tmp_path / "a.toml"
    path.write_text('[strategy]\nname = "participation_momentum"\n[strategy.participation_momentum]\nignored_symbols = ["spy", "qqq"]\n')
    assert load_settings(path).participation_momentum.ignored_symbols == {"SPY", "QQQ"}
