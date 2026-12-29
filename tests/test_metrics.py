import math
from datetime import timedelta

import pytest

from daytrader.metrics import summarize, verdict
from daytrader.models import Side, Trade

from helpers import at


def trade(pnl_per_share: float, minute: int) -> Trade:
    opened = at("10:00") + timedelta(minutes=minute)
    return Trade("T", Side.LONG, 10, 100, 100 + pnl_per_share, 99, opened, opened + timedelta(minutes=1), "x")


def test_summary_stats():
    report = summarize([trade(2, 0), trade(-1, 1), trade(-1, 2), trade(2, 3)], starting_equity=10_000)
    assert report.trades == 4
    assert report.win_rate == 0.5
    assert report.net_pnl == pytest.approx(20)
    assert report.profit_factor == pytest.approx(2.0)
    assert report.avg_r == pytest.approx(0.5)
    assert report.closed_drawdown == pytest.approx(20)


def test_empty_and_lossless():
    assert summarize([], 10_000).trades == 0
    assert math.isinf(summarize([trade(1, 0)], 10_000).profit_factor)


def test_verdict_demands_enough_trades():
    assert verdict(summarize([trade(2, 0)], 10_000)).startswith("NOT ENOUGH DATA")
    losers = [trade(-1, i) for i in range(120)]
    assert verdict(summarize(losers, 10_000)).startswith("NO-GO")
    winners = [trade(2 if i % 2 else -1, i) for i in range(120)]
    assert verdict(summarize(winners, 10_000)).startswith("GO")
