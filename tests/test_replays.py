"""The two replays from HANDOFF_RESPONSE.md, as regression tests.

Times ET, default settings, reusing stopped_out_day()[:16]: the 09:30-09:44 range bars plus
the 09:45 TEST breakout bar (open 100.50, close 101.50) whose close generates the signal.
"""

import pytest

from daytrader.brokers import PaperBroker
from daytrader.engine import Engine
from daytrader.journal import Journal
from daytrader.risk import RiskConfig, RiskManager
from daytrader.strategies import OpeningRangeBreakout

from helpers import make_bar
from test_engine import stopped_out_day


def replay(bars):
    """Run bars through a fresh engine; return (trades, halted, journaled trade count)."""
    risk = RiskManager(RiskConfig())
    with Journal() as journal:
        engine = Engine(OpeningRangeBreakout(), risk, PaperBroker(), journal)
        engine.run(bars)
        return engine.trades, risk.halted, len(journal.trades())


def breakout():
    return stopped_out_day()[:16]


# -- B1: a bar that is not strictly newer must not fill anything ---------------------


@pytest.mark.xfail(strict=True, reason="B1: duplicate/older bar fills the pending entry")
@pytest.mark.parametrize(
    "late_bar",
    [
        pytest.param(lambda bars: bars[15], id="duplicate-of-breakout"),
        pytest.param(lambda bars: bars[14], id="older-0944-bar"),
    ],
)
def test_b1_bar_that_is_not_newer_cannot_fill_an_entry(late_bar):
    bars = breakout()
    trades, halted, journaled = replay(bars + [late_bar(bars)])
    assert trades == [] and journaled == 0  # no strictly newer bar -> no fill, no trade
    assert not halted


# -- B2: same-minute delivery order must not change the outcome ----------------------

AFTER_ENTRY = make_bar("09:46", 101.5, 102, 101, 101.5)  # entry fills at 101.50, stop 99 untouched
OTHER_1555 = make_bar("15:55", 100, 100, 100, 100, symbol="OTHER")
TEST_1555 = make_bar("15:55", 90, 91, 89, 90)  # gaps through TEST's stop


@pytest.mark.xfail(strict=True, reason="B2: EOD flatten runs before TEST's 15:55 bar is seen")
def test_b2_same_minute_arrival_order_does_not_change_fills_pnl_or_halt():
    other_first = replay(breakout() + [AFTER_ENTRY, OTHER_1555, TEST_1555])
    test_first = replay(breakout() + [AFTER_ENTRY, TEST_1555, OTHER_1555])

    assert other_first == test_first
    (trade,), halted, _ = test_first
    assert trade.exit_reason == "stop_gap"
    assert trade.pnl == pytest.approx(-576.91, abs=0.01)  # 50 x (90 slipped - 101.52 slipped)
    assert halted  # $25,000 -> $24,423 is past the 2% ($500) daily loss limit
