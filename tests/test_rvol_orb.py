from __future__ import annotations

from datetime import date, time, timedelta

import pytest

from daytrader.brokers import PaperBroker
from daytrader.config import Settings
from daytrader.market import et, is_trading_day
from daytrader.models import Bar, BracketOrder, Side
from daytrader.risk import RiskConfig
from daytrader.runner import run_backtest
from daytrader.strategies import RvolOrb, RvolOrbConfig
from daytrader.strategies.universe import DailyLiquidity, SessionSeries

from helpers import minutes


def trading_days(start: date, count: int) -> list[date]:
    days, day = [], start
    while len(days) < count:
        if is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return days


DAYS = trading_days(date(2026, 1, 5), 21)  # 20 history sessions (spans MLK Day) + the test day
TODAY = DAYS[-1]


def bar(symbol, day, hhmm, o, h, l, c, volume=1_000):
    hour, minute = map(int, hhmm.split(":"))
    return Bar(symbol, et(day, time(hour, minute)), o, h, l, c, volume)


def quiet_day(symbol, day, price=100.0, volume=1_000):
    return [bar(symbol, day, m, price, price, price, price, volume) for m in minutes("09:30", "16:00")]


def opening_day(symbol, opening_volume=15_000, *, up=True, breakouts=("09:40",), price=100.0, skip=()):
    """First five minutes: 100 -> 100.5 (or down), range 99.8-100.6; closes of 100.8 at
    ``breakouts``. History has 5 x 1,000 in the first five minutes, so 15,000 is RVOL 3."""
    end = price + 0.5 if up else price - 0.1
    out = [bar(symbol, TODAY, m, price, price + 0.6, price - 0.2, end if m == "09:34" else price, opening_volume / 5)
           for m in minutes("09:30", "09:35") if m not in skip]
    for m in minutes("09:35", "16:00"):
        close = price + 0.8 if m in breakouts else price
        out.append(bar(symbol, TODAY, m, price, max(price, close), price, close))
    return out


def history(*symbols, days=DAYS[:-1], **kwargs):
    return [b for day in days for symbol in symbols for b in quiet_day(symbol, day, **kwargs)]


def signals(strategy, bars):
    by_minute: dict = {}
    for b in sorted(bars, key=lambda b: (b.ts, b.symbol)):
        by_minute.setdefault(b.ts, []).append(b)
    return [(minute, s) for minute, group in by_minute.items() for s in strategy.on_minute(group)]


def test_high_rvol_up_open_breaks_out_with_stop_at_range_low_and_fill_anchored_target():
    ((minute, signal),) = signals(RvolOrb(), history("AAA") + opening_day("AAA"))
    assert minute == et(TODAY, time(9, 40))  # the engine fills it at the 09:41 open
    assert (signal.entry, signal.stop, signal.target_r) == (100.8, pytest.approx(99.8), 2.0)


def test_relative_volume_compares_the_same_five_minutes():
    ((_, signal),) = signals(RvolOrb(), history("AAA") + opening_day("AAA", opening_volume=15_000))
    assert signal.reason.startswith("rvol 3.0")  # 15,000 today vs 5,000 on each prior day


@pytest.mark.parametrize("case", ["low_rvol", "down_open", "incomplete_open", "short_history", "history_gap"])
def test_not_picked(case):
    bars = {
        "low_rvol": history("AAA") + opening_day("AAA", opening_volume=9_000),  # RVOL 1.8
        "down_open": history("AAA") + opening_day("AAA", 15_000, up=False),
        "incomplete_open": history("AAA") + opening_day("AAA", 15_000, skip=["09:32"]),
        "short_history": history("AAA", days=DAYS[1:-1]) + opening_day("AAA", 15_000),
        "history_gap": history("AAA", days=DAYS[:5] + DAYS[6:-1]) + opening_day("AAA", 15_000),
    }[case]
    assert signals(RvolOrb(), bars) == []


def test_top_n_keeps_the_highest_relative_volume():
    bars = history("AAA", "BBB", "CCC") + opening_day("AAA", 15_000) + opening_day("BBB", 25_000) + opening_day("CCC", 20_000)
    picked = signals(RvolOrb(RvolOrbConfig(top_n=2)), bars)
    assert sorted(s.symbol for _, s in picked) == ["BBB", "CCC"]


def test_breakout_bar_must_end_by_1030():
    assert len(signals(RvolOrb(), history("AAA") + opening_day("AAA", breakouts=["10:29"]))) == 1
    assert signals(RvolOrb(), history("AAA") + opening_day("AAA", breakouts=["10:30"])) == []


def test_only_the_first_breakout_signals():
    ((minute, _),) = signals(RvolOrb(), history("AAA") + opening_day("AAA", breakouts=["09:40", "09:50"]))
    assert minute == et(TODAY, time(9, 40))


def test_liquidity_filters_use_prior_close_and_median_dollar_volume():
    cheap = history("AAA", price=4.0, volume=100_000) + opening_day("AAA", 500_000, price=4.0)
    assert signals(RvolOrb(), cheap) == []  # $4 < $5
    thin = history("AAA", volume=100) + opening_day("AAA", 1_500)  # 100 x $100 x 390 = $3.9M a day
    assert signals(RvolOrb(), thin) == []
    assert len(signals(RvolOrb(RvolOrbConfig(min_dollar_volume=3_000_000)), thin)) == 1


def test_excluded_symbols_are_never_picked():
    assert signals(RvolOrb(excluded=frozenset({"AAA"})), history("AAA") + opening_day("AAA", 15_000)) == []


def test_benchmark_trades_the_same_breakout_without_the_volume_filter():
    bars = history("AAA") + opening_day("AAA", opening_volume=5_000)  # RVOL 1.0
    assert signals(RvolOrb(), bars) == []
    ((_, signal),) = signals(RvolOrb(RvolOrbConfig(volume_filter=False)), bars)
    assert signal.reason.startswith("no volume filter")


def test_take_profit_is_anchored_to_the_actual_fill():
    broker = PaperBroker()
    broker.submit_bracket(BracketOrder("AAA", Side.LONG, 10, stop=99.0, target=104.0, target_r=2.0))
    broker.process_bar(bar("AAA", TODAY, "09:41", 101.0, 101.0, 101.0, 101.0))
    (position,) = broker.positions()
    fill = position.entry_price  # 101 plus slippage
    assert position.target == pytest.approx(fill + 2 * (fill - 99.0))


def test_end_to_end_through_the_engine():
    settings = Settings(strategy="rvol_orb", risk=RiskConfig(enforce_pdt=False))
    result = run_backtest(settings, history("AAA") + opening_day("AAA", 15_000))
    (trade,) = result.trades
    assert trade.opened_at == et(TODAY, time(9, 41)) and trade.stop == pytest.approx(99.8)


def test_session_window_requires_exactly_the_previous_sessions():
    series = SessionSeries(2)
    series.add("A", DAYS[0], 1.0)
    series.add("A", DAYS[1], 2.0)
    assert series.window("A", DAYS[2]) == [1.0, 2.0]
    assert series.window("A", DAYS[3]) is None  # DAYS[2] missing
    with pytest.raises(ValueError):
        series.add("A", DAYS[1], 3.0)


def test_daily_liquidity_finalizes_a_day_only_when_the_next_one_starts():
    liquidity = DailyLiquidity(sessions=1)
    liquidity.observe(bar("A", DAYS[0], "15:59", 10, 10, 10, 10, volume=50))
    assert liquidity.prior_close("A", DAYS[1]) is None  # DAYS[0] not final yet
    liquidity.observe(bar("A", DAYS[1], "09:30", 11, 11, 11, 11))
    assert liquidity.prior_close("A", DAYS[1]) == 10 and liquidity.median_dollar_volume("A", DAYS[1]) == 500
