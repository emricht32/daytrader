"""Scalp: volume-burst continuation (1-minute burst above VWAP, out within 5 minutes)."""

from __future__ import annotations

from datetime import date, time, timedelta
from pathlib import Path

import pytest

from daytrader.config import load_settings
from daytrader.market import et, is_trading_day
from daytrader.models import Bar
from daytrader.runner import run_backtest
from daytrader.strategies import BurstScalp, BurstScalpConfig

from helpers import minutes

CONFIG = Path(__file__).parents[1] / "configs" / "burst_scalp.toml"


def trading_days(start: date, count: int) -> list[date]:
    days, day = [], start
    while len(days) < count:
        if is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return days


DAYS = trading_days(date(2026, 1, 5), 21)  # 20 history sessions + the test day
TODAY = DAYS[-1]
BENCHMARK = BurstScalpConfig(burst_filter=False)


def flat(symbol, day, hhmm, price=100.0, volume=1_000):
    hour, minute = map(int, hhmm.split(":"))
    return Bar(symbol, et(day, time(hour, minute)), price, price, price, price, volume, 10, price)


def burst(symbol, hhmm, *, open_=100.0, close=100.3, low=99.8, volume=5_000, day=TODAY):
    """An up bar from 100: +0.3% on 5x the flat bars' volume, stop 0.5% below the close."""
    hour, minute = map(int, hhmm.split(":"))
    return Bar(symbol, et(day, time(hour, minute)), open_, close, low, close, volume, 50, (open_ + close) / 2)


def session(symbol, day=TODAY, *, price=100.0, bursts=(), skip=()):
    """A full flat session ($39M of dollar volume: liquid), with ``bursts`` replacing bars."""
    replaced = {b.ts: b for b in bursts}
    return [
        replaced.get(et(day, time(*map(int, m.split(":")))), flat(symbol, day, m, price))
        for m in minutes("09:30", "16:00") if m not in skip
    ]


def history(*symbols):
    return [b for day in DAYS[:-1] for s in symbols for b in session(s, day)]


def signals(strategy, bars):
    by_minute: dict = {}
    for b in sorted(bars, key=lambda b: (b.ts, b.symbol)):
        by_minute.setdefault(b.ts, []).append(b)
    return [(minute, s) for minute, group in by_minute.items() for s in strategy.on_minute(group)]


def picked(config, bars, excluded=frozenset()):
    return [(m.strftime("%H:%M"), s.symbol) for m, s in signals(BurstScalp(config, excluded), bars)]


# -- the rule --------------------------------------------------------------------------


def test_a_volume_burst_above_vwap_is_bought_with_a_1r_target_and_a_5_minute_time_stop():
    ((minute, signal),) = signals(BurstScalp(), history("AAA") + session("AAA", bursts=[burst("AAA", "10:00")]))
    assert minute == et(TODAY, time(10))  # decided on the 10:00 close: fills at the 10:01 open
    assert (signal.entry, signal.stop, signal.target_r) == (100.3, 99.8, 1.0)
    assert signal.exit_at == et(TODAY, time(10, 6))  # out at the 10:06 open: a 5-minute hold
    assert signal.size_pct == 25.0
    assert signal.reason == "bar +0.30%, volume x5.0, above VWAP 100.02"  # the session VWAP includes this bar


@pytest.mark.parametrize(
    ("case", "today"),
    [
        ("volume only 2x", [burst("AAA", "10:00", volume=2_000)]),
        ("stop too close (0.12%)", [burst("AAA", "10:00", open_=100.18, low=100.18)]),  # bar +0.12%
        ("move too small (0.05%)", [burst("AAA", "10:00", close=100.05, low=99.5)]),
        ("before 09:45: no 15-minute baseline", [burst("AAA", "09:44")]),
        ("ends after 11:30", [burst("AAA", "11:30")]),
    ],
)
def test_not_signalled(case, today):
    assert picked(BurstScalpConfig(), history("AAA") + session("AAA", bursts=today)) == [], case


def test_a_close_below_session_vwap_is_not_bought():
    bars = history("AAA") + session("AAA", price=101.0, bursts=[burst("AAA", "10:00")])  # VWAP ~101
    assert picked(BurstScalpConfig(), bars) == []


def test_the_baseline_must_be_the_15_minutes_just_before_in_both_arms():
    """Audit: without 09:52 the rule dropped the 10:00 bar and the benchmark still traded
    it, so the two arms traded different eligible sets."""
    bars = history("AAA") + session("AAA", bursts=[burst("AAA", "10:00")], skip=("09:52",))
    assert picked(BurstScalpConfig(), bars) == [] and picked(BENCHMARK, bars) == []


def test_a_move_of_exactly_the_minimum_passes_the_inclusive_gate():
    """Audit: 100 -> 100.10 is 0.1% but computes as 0.0999...%, and was rejected."""
    exact = burst("AAA", "10:00", close=100.10, low=99.8)
    assert (100.10 / 100.0 - 1) * 100 < 0.1  # the float error the gate must absorb
    assert picked(BurstScalpConfig(), history("AAA") + session("AAA", bursts=[exact])) == [("10:00", "AAA")]


def test_window_edges():
    for hhmm, expected in (("09:45", [("09:45", "AAA")]), ("11:29", [("11:29", "AAA")])):
        assert picked(BurstScalpConfig(), history("AAA") + session("AAA", bursts=[burst("AAA", hhmm)])) == expected


def test_illiquid_ignored_and_excluded_symbols_are_never_traded():
    today = [b for s in ("AAA", "SPY", "WMT", "NEW") for b in session(s, bursts=[burst(s, "10:00")])]
    assert picked(BurstScalpConfig(), history("AAA", "SPY", "WMT") + today, frozenset({"WMT"})) == [("10:00", "AAA")]


def test_cooldown_and_ranking_by_bar_return():
    bursts = [burst("AAA", "10:00"), burst("AAA", "10:05"), burst("AAA", "10:10")]
    bars = history("AAA", "BBB") + session("AAA", bursts=bursts)
    bars += session("BBB", bursts=[burst("BBB", "10:00", close=100.6)])
    # BBB's +0.6% ranks first in the 10:00 minute; AAA's 10:05 burst is inside its cooldown
    assert picked(BurstScalpConfig(), bars) == [("10:00", "BBB"), ("10:00", "AAA"), ("10:10", "AAA")]


# -- the benchmark ---------------------------------------------------------------------


def test_benchmark_drops_only_the_volume_condition():
    plain = [burst("AAA", "10:00", volume=1_000)]  # same up bar, normal volume
    assert picked(BurstScalpConfig(), history("AAA") + session("AAA", bursts=plain)) == []
    ((_, signal),) = signals(BurstScalp(BENCHMARK), history("AAA") + session("AAA", bursts=plain))
    assert signal.reason.startswith("bar +0.30%, no burst filter")
    assert (signal.stop, signal.exit_at, signal.size_pct) == (99.8, et(TODAY, time(10, 6)), 25.0)


# -- through the engine ----------------------------------------------------------------


def _engine_day(after):
    """A burst at 10:00, then ``after`` replacing the flat bars that follow."""
    bars = history("AAA") + session("AAA", bursts=[burst("AAA", "10:00"), *after])
    return run_backtest(load_settings(CONFIG), sorted(bars, key=lambda b: (b.ts, b.symbol)))


def test_time_stop_exits_at_the_open_5_minutes_after_entry():
    entry = Bar("AAA", et(TODAY, time(10, 1)), 100.3, 100.35, 100.25, 100.3, 1_000, 10, 100.3)
    (trade,) = _engine_day([entry]).trades
    assert (trade.opened_at, trade.closed_at, trade.exit_reason) == (et(TODAY, time(10, 1)), et(TODAY, time(10, 6)), "time_exit")


def test_target_exits_first_when_reached():
    entry = Bar("AAA", et(TODAY, time(10, 1)), 100.3, 100.35, 100.25, 100.3, 1_000, 10, 100.3)
    pop = Bar("AAA", et(TODAY, time(10, 3)), 100.3, 101.0, 100.3, 100.9, 1_000, 10, 100.7)
    (trade,) = _engine_day([entry, pop]).trades
    assert (trade.closed_at, trade.exit_reason) == (et(TODAY, time(10, 3)), "target")
    # the entry fills at the 100.30 open plus 2 bps slippage (100.32); 1R above that fill
    assert (trade.entry_price, trade.exit_price) == pytest.approx((100.32006, 100.84012))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [({"hold_minutes": 0}, "hold_minutes"), ({"min_risk_pct": 0}, "min_risk_pct"), ({"position_pct": 101}, "position_pct")],
)
def test_bad_settings_are_errors(kwargs, message):
    with pytest.raises(ValueError, match=message):
        BurstScalpConfig(**kwargs)
