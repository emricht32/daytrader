"""Open items after the review rounds: R1, early closes, R2 (fills and sizing), resume point.

Each was committed as a strict xfail against the unfixed code; every marker came off with its fix.
Times ET, default settings unless stated.
"""

from datetime import date

import pytest

from daytrader.brokers import PaperBroker, PaperConfig
from daytrader.config import Settings
from daytrader.feeds import synthetic_bars
from daytrader.feeds.alpaca import _regular_session
from daytrader.journal import Journal
from daytrader.models import AccountSnapshot, BracketOrder, Side, Signal
from daytrader.risk import RiskManager
from daytrader.runner import build_engine
from daytrader.strategies import OpeningRangeBreakout

from helpers import at, make_bar, minutes
from test_recheck import engine_with
from test_replays import AFTER_ENTRY, breakout

EARLY = date(2026, 11, 27)  # day after Thanksgiving: closes 13:00
NO_SLIP = PaperConfig(starting_cash=10_000, slippage_bps=0)
SIGNAL = Signal("TEST", Side.LONG, entry=101.5, stop=99.0, target=106.5)
FLAT = AccountSnapshot(equity=25_000, open_symbols=frozenset())


# -- R1: an incomplete opening range is not traded -------------------------------------


def test_opening_range_with_a_missing_minute_is_not_traded():
    orb = OpeningRangeBreakout()
    gappy = [make_bar(m, 100, 101, 99, 100) for m in minutes("09:30", "09:45") if m != "09:37"]
    signals = [orb.on_bar(bar) for bar in gappy + [make_bar("09:45", 100.5, 101.6, 100.4, 101.5)]]
    assert signals[-1] is None


# -- Early closes ------------------------------------------------------------------------


def early_risk() -> RiskManager:
    risk = RiskManager()
    risk.start_day(EARLY, 25_000)
    return risk


def test_early_close_flattens_five_minutes_before_the_1300_close():
    risk = early_risk()
    assert not risk.should_flatten(at("12:54", EARLY)) and risk.should_flatten(at("12:55", EARLY))


def test_early_close_entry_window_and_expiry_end_15_minutes_before_1300():
    risk = early_risk()
    assert risk.evaluate(SIGNAL, FLAT, at("12:44", EARLY)).approved
    assert risk.evaluate(SIGNAL, FLAT, at("12:45", EARLY)).reason == "outside entry window"
    assert risk.entry_expiry(at("12:44", EARLY)) == at("12:45", EARLY)


def test_position_is_flattened_on_the_1255_bar_of_an_early_close_day():
    bars = (
        [make_bar(m, 100, 101, 99, 100, day=EARLY) for m in minutes("09:30", "09:45")]
        + [make_bar("09:45", 100.5, 101.6, 100.4, 101.5, day=EARLY)]
        + [make_bar(m, 101, 101.2, 100.8, 101, day=EARLY) for m in minutes("09:46", "12:57")]
    )
    with Journal() as journal:
        engine = engine_with(journal)
        engine.run(bars)
        (trade,) = engine.trades
        assert (trade.exit_reason, trade.closed_at) == ("eod", at("12:55", EARLY))


def test_synthetic_bars_follow_the_calendar():
    first = next(iter(synthetic_bars(["A"], 1, start=date(2026, 1, 19))))  # MLK day
    assert first.ts.date() == date(2026, 1, 20)
    *_, last = synthetic_bars(["A"], 1, start=EARLY)
    assert last.ts == at("12:59", EARLY)


def test_alpaca_regular_session_filter_uses_the_early_close():
    assert _regular_session(make_bar("12:59", 1, 1, 1, 1, day=EARLY))
    assert not _regular_session(make_bar("13:30", 1, 1, 1, 1, day=EARLY))


# -- R2a: a take-profit fills only when price trades THROUGH the target ------------------


def filled_long(target: float = 102.0) -> PaperBroker:
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(BracketOrder("TEST", Side.LONG, 10, stop=99.0, target=target))
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.2))
    return broker


def test_target_touch_does_not_fill():
    broker = filled_long()
    broker.process_bar(make_bar("10:01", 100.2, 102.0, 100.1, 101.9))  # high == target
    assert broker.drain_closed_trades() == [] and broker.positions()[0].mark == 101.9


def test_target_traded_through_by_one_tick_fills_at_the_limit():  # guard
    broker = filled_long()
    broker.process_bar(make_bar("10:01", 100.2, 102.01, 100.1, 101.9))
    (trade,) = broker.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason) == (102.0, "target")


# -- R2b: entries are marketable limits; size assumes the worst (limit) fill --------------


def test_entry_limit_is_a_tenth_of_r_beyond_the_signal_and_sizing_uses_it():
    decision = early_risk().evaluate(SIGNAL, FLAT, at("10:00", date(2026, 1, 5)))
    assert decision.entry_limit == pytest.approx(101.75)  # 101.50 + 0.1 x 2.50
    assert decision.qty == 45  # 125 risk / (101.75 - 99), not 125 / 2.50 = 50


def limit_order(limit: float = 100.5) -> BracketOrder:
    return BracketOrder("TEST", Side.LONG, 10, stop=99.0, target=104.0, limit=limit)


def test_limit_entry_waits_while_price_is_above_the_limit_then_fills_at_it():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(limit_order())
    broker.process_bar(make_bar("10:00", 101, 101.2, 100.5, 101))  # low only touches the limit
    assert broker.positions() == [] and broker.account().open_symbols == {"TEST"}
    broker.process_bar(make_bar("10:01", 101, 101.2, 100.49, 100.8))  # trades through
    assert broker.positions()[0].entry_price == 100.5


@pytest.mark.parametrize("open_, filled", [(100.2, 100.2 * 1.001), (100.45, 100.5)])
def test_marketable_limit_fills_at_the_open_plus_slippage_capped_at_the_limit(open_, filled):
    broker = PaperBroker(PaperConfig(slippage_bps=10))
    broker.submit_bracket(limit_order())
    broker.process_bar(make_bar("10:00", open_, open_ + 0.3, open_ - 0.1, open_))
    assert broker.positions()[0].entry_price == pytest.approx(filled)


def test_stop_loss_stays_within_the_risk_budget_when_the_entry_fills_worse_than_the_signal():
    worse_fill = make_bar("09:46", 101.7, 101.8, 101.6, 101.7)  # signal said 101.50
    stopped = make_bar("09:47", 101.5, 101.6, 98.9, 99.2)  # trades through the 99 stop, no gap
    with Journal() as journal:
        engine = engine_with(journal)
        engine.run(breakout() + [worse_fill, stopped])
        (trade,) = engine.trades
        assert trade.exit_reason == "stop" and -trade.pnl <= 125  # 0.5% of 25,000


# -- Resume point: saved every minute in live mode -------------------------------------------


def test_live_clock_saves_the_resume_point_every_minute():
    with Journal() as journal:
        engine = engine_with(journal)
        for bar in breakout() + [AFTER_ENTRY]:
            engine.on_bar(bar)
        engine.close_due(at("10:30"))  # minutes through 10:28 are over; nothing about the position changed
        assert journal.resume_point() == at("10:28")


def test_restart_after_a_quiet_hour_rejects_a_replayed_bar_from_that_hour(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:  # TEST held from 09:46, the live clock runs to 10:30, then a crash
        engine = build_engine(Settings(), journal, resume=True)
        for bar in breakout() + [AFTER_ENTRY]:
            engine.on_bar(bar)
        engine.close_due(at("10:30"))
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.run([make_bar("10:15", 90, 91, 89, 90)])  # a stale 10:15 bar that gaps through the stop
        assert resumed.trades == []  # not stopped out on a minute that was already over
        assert resumed.late_held_bars == 1  # TEST was held at 10:15: the run is INCOMPLETE, not clean
