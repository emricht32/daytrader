from dataclasses import replace

import pytest

from daytrader.backtest import run_backtest
from daytrader.brokers import PaperBroker
from daytrader.config import Settings
from daytrader.engine import Engine
from daytrader.feeds import synthetic_bars
from daytrader.journal import Journal
from daytrader.market import ET
from daytrader.metrics import MIN_TRADES, verdict
from daytrader.risk import RiskConfig, RiskManager
from daytrader.strategies import OpeningRangeBreakout

from helpers import make_bar, minutes


def stopped_out_day():
    bars = [make_bar(m, 100, 101, 99, 100) for m in minutes("09:30", "09:45")]
    bars.append(make_bar("09:45", 100.5, 101.6, 100.4, 101.5))  # breakout -> signal
    bars.append(make_bar("09:46", 101.5, 101.7, 98.5, 98.8))  # fills at open, stop at 99 hit
    bars += [make_bar(m, 99.5, 99.6, 99.4, 99.5) for m in minutes("09:47", "16:00")]
    return bars


def make_engine(journal, risk_config=RiskConfig()):
    return Engine(OpeningRangeBreakout(), RiskManager(risk_config), PaperBroker(), journal)


def test_breakout_then_stop_is_traded_and_journaled():
    with Journal() as journal:
        engine = make_engine(journal)
        engine.run(stopped_out_day())
        (trade,) = engine.trades
        assert trade.exit_reason == "stop"
        assert trade.qty == 50  # 125 risk / 2.5 per share
        assert trade.r_multiple == pytest.approx(-1.0, abs=0.01)
        assert len(journal.trades()) == 1


def test_daily_loss_limit_flattens_and_halts():
    tight = replace(RiskConfig(), max_daily_loss_pct=0.1, risk_per_trade_pct=1.0)
    bars = stopped_out_day()
    bars[16] = make_bar("09:46", 101.5, 101.7, 100.0, 100.2)  # drawdown without hitting the stop
    with Journal() as journal:
        engine = make_engine(journal, tight)
        engine.run(bars)
        (trade,) = engine.trades
        assert trade.exit_reason == "daily_loss_limit"


def test_synthetic_backtest_is_deterministic_and_always_flat_by_close():
    settings = Settings()
    bars = list(synthetic_bars(["AAA", "BBB", "CCC"], days=20, seed=3))
    with Journal() as journal:
        engine = Engine(OpeningRangeBreakout(), RiskManager(settings.risk), PaperBroker(), journal)
        engine.run(bars)
    assert engine.trades, "expected the synthetic data to produce some trades"
    for trade in engine.trades:
        assert trade.closed_at.astimezone(ET).date() == trade.opened_at.astimezone(ET).date()
        assert trade.closed_at.astimezone(ET).time() <= settings.risk.flatten_at
    first = run_backtest(settings, bars)
    second = run_backtest(settings, bars)
    assert first == second


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_no_edge_on_a_random_walk(seed):
    """Honesty check: if this fails, the backtester or the data has a lookahead leak."""
    bars = synthetic_bars(["AAA", "BBB", "CCC", "DDD", "EEE"], days=250, seed=seed)
    report = run_backtest(Settings(), bars).report
    assert report.trades >= MIN_TRADES
    assert not verdict(report).startswith("GO"), verdict(report)
