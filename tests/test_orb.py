from datetime import date

import pytest

from daytrader.models import Side
from daytrader.strategies import OpeningRangeBreakout, OrbConfig

from helpers import make_bar, minutes


def feed_range(strategy, day=date(2026, 1, 5), low=99.0, high=101.0):
    for hhmm in minutes("09:30", "09:45"):
        assert strategy.on_bar(make_bar(hhmm, 100, high, low, 100, day=day)) is None


def test_ignores_premarket_bars():
    strategy = OpeningRangeBreakout()
    assert strategy.on_bar(make_bar("09:00", 100, 200, 1, 150)) is None


def test_long_breakout_signal():
    strategy = OpeningRangeBreakout()
    feed_range(strategy)
    signal = strategy.on_bar(make_bar("09:45", 100.5, 101.6, 100.4, 101.5))
    assert signal.side is Side.LONG
    assert (signal.entry, signal.stop) == (101.5, 99.0)
    assert signal.target == pytest.approx(106.5)  # 101.5 + 2 * 2.5


def test_short_breakout_signal():
    strategy = OpeningRangeBreakout()
    feed_range(strategy)
    signal = strategy.on_bar(make_bar("09:50", 99.2, 99.3, 98.4, 98.5))
    assert (signal.side, signal.stop) == (Side.SHORT, 101.0)


def test_waits_inside_range_then_fires_once_per_day():
    strategy = OpeningRangeBreakout()
    feed_range(strategy)
    assert strategy.on_bar(make_bar("09:45", 100, 100.8, 99.6, 100.5)) is None
    assert strategy.on_bar(make_bar("09:46", 100.5, 101.6, 100.4, 101.5)) is not None
    assert strategy.on_bar(make_bar("09:47", 101.5, 103, 101.4, 102.5)) is None


def test_resets_next_day():
    strategy = OpeningRangeBreakout()
    feed_range(strategy)
    assert strategy.on_bar(make_bar("09:45", 100.5, 101.6, 100.4, 101.5)) is not None
    tuesday = date(2026, 1, 6)
    feed_range(strategy, day=tuesday)
    assert strategy.on_bar(make_bar("09:45", 100.5, 101.6, 100.4, 101.5, day=tuesday)) is not None


@pytest.mark.parametrize(("low", "high"), [(99.95, 100.05), (95.0, 105.0)])
def test_skips_ranges_too_narrow_or_too_wide(low, high):
    strategy = OpeningRangeBreakout(OrbConfig())
    feed_range(strategy, low=low, high=high)
    assert strategy.on_bar(make_bar("09:45", 100, 110, 100, 110)) is None


def test_skips_day_when_data_starts_after_range():
    strategy = OpeningRangeBreakout()
    assert strategy.on_bar(make_bar("10:00", 100, 110, 100, 110)) is None
