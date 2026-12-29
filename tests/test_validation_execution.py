"""Offline counterexamples for the calendar and paper-execution review."""

from dataclasses import replace
from datetime import date

import pytest

from daytrader.brokers import PaperBroker, PaperConfig
from daytrader.journal import Journal
from daytrader.market import is_trading_day
from daytrader.models import BracketOrder, Side

from helpers import at, make_bar
from test_recheck import engine_with
from test_replays import breakout


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="W13: missing Bush mourning-day closure")
def test_december_5_2018_is_not_a_trading_day():
    assert not is_trading_day(date(2018, 12, 5))


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="EOD request misses the last available bar")
def test_early_close_after_a_feed_gap_uses_the_remaining_regular_bar():
    day = date(2026, 11, 27)
    bars = [replace(b, ts=b.ts.replace(year=day.year, month=day.month, day=day.day)) for b in breakout()]
    bars += [make_bar("09:46", 101.5, 101.6, 101.4, 101.5, day=day),
             make_bar("12:53", 102, 102, 102, 102, day=day),
             make_bar("12:59", 103, 103, 103, 103, day=day)]
    with Journal() as journal:
        engine = engine_with(journal, slippage_bps=0)
        engine.run(bars)
        exits = [(t.exit_reason, t.closed_at, t.exit_price) for t in engine.trades]
    assert exits == [("eod", at("12:59", day), 103)]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="target gap uses an opening print before entry")
def test_resting_entry_cannot_sell_at_the_earlier_bar_open():
    broker = PaperBroker(PaperConfig(slippage_bps=0))
    broker.submit_bracket(BracketOrder("TEST", Side.LONG, 10, stop=99, target=104, limit=100))
    # The open is also the high. Only later does the price reach the buy limit.
    broker.process_bar(make_bar("10:00", 106, 106, 99.90, 100))
    # A later rally is possible, but a resting target would fill at 104, not the old open.
    assert all(t.exit_price <= 104 for t in broker.drain_closed_trades())


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="risk sizing omits round-trip commissions")
def test_non_gapping_stop_with_fees_respects_net_risk_budget():
    bars = breakout() + [make_bar("09:46", 101.75, 102, 101, 101.75),
                         make_bar("09:47", 101, 101, 98.90, 99)]
    with Journal() as journal:
        engine = engine_with(journal, slippage_bps=0, commission_per_share=0.05)
        engine.run(bars)
        (trade,) = engine.trades
    assert -trade.pnl <= 125  # $25,000 x 0.5%; no gap or stop slippage
