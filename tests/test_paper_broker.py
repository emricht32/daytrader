import pytest

from daytrader.brokers import BarDriven, PaperBroker, PaperConfig
from daytrader.models import BracketOrder, Side

from helpers import at, make_bar

NO_SLIP = PaperConfig(starting_cash=10_000, slippage_bps=0)


def long_order(qty: int = 10) -> BracketOrder:
    return BracketOrder("TEST", Side.LONG, qty, stop=99.0, target=102.0)


def short_order(qty: int = 10) -> BracketOrder:
    return BracketOrder("TEST", Side.SHORT, qty, stop=101.0, target=98.0)


def test_is_bar_driven():
    assert isinstance(PaperBroker(), BarDriven)


def test_entry_fills_at_next_open_with_slippage():
    broker = PaperBroker(PaperConfig(slippage_bps=10))
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.2))
    assert broker.account().open_symbols == {"TEST"}
    broker.flatten_all("test", at("10:01"))
    broker.process_bar(make_bar("10:01", 100.2, 100.5, 100, 100.3))
    (trade,) = broker.drain_closed_trades()
    assert trade.entry_price == pytest.approx(100.1)


def test_target_hit_fills_at_limit_without_slippage():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.2))
    broker.process_bar(make_bar("10:01", 100.2, 102.5, 100.1, 102.3))
    (trade,) = broker.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason) == (102.0, "target")
    assert trade.pnl == pytest.approx(20.0)
    assert trade.r_multiple == pytest.approx(2.0)
    assert broker.account().equity == pytest.approx(10_020)


def test_stop_wins_when_bar_touches_both():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.2))
    broker.process_bar(make_bar("10:01", 100.2, 102.5, 98.5, 101))
    (trade,) = broker.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason) == (99.0, "stop")


def test_gap_through_stop_fills_at_open():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.2))
    broker.process_bar(make_bar("10:01", 97, 97.5, 96, 97))
    (trade,) = broker.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason) == (97.0, "stop_gap")


def test_short_stop_and_pnl_are_mirrored():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(short_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.2))
    broker.process_bar(make_bar("10:01", 100.2, 101.5, 100, 101))
    (trade,) = broker.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason) == (101.0, "stop")
    assert trade.pnl == pytest.approx(-10.0)


def test_unrealized_pnl_marks_to_last_close():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.8, 99.5, 100.5))
    assert broker.account().equity == pytest.approx(10_005)


def test_flatten_exits_at_next_open_and_cancels_pending():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.4))
    broker.submit_bracket(BracketOrder("OTHER", Side.LONG, 5, stop=9, target=12))
    assert broker.flatten_all("eod", at("10:01")) == 2  # one pending entry canceled, one exit requested
    assert broker.drain_closed_trades() == []  # nothing sold at the remembered 100.4 close
    broker.process_bar(make_bar("10:01", 100.1, 100.2, 98.0, 98.5))  # would hit the stop too
    (trade,) = broker.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason) == (100.1, "eod")  # market exit at the open
    assert broker.account().open_symbols == frozenset()


def test_flatten_is_idempotent_and_needs_a_later_bar():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.4))
    assert broker.flatten_all("eod", at("10:01")) == 1
    assert broker.flatten_all("eod", at("10:01")) == 0
    assert broker.account().open_symbols == {"TEST"}  # no later bar yet: still open, not sold


def test_requested_exit_ignores_bars_that_started_before_the_request():  # C2
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.4))
    broker.flatten_all("manual", at("10:05"))
    broker.process_bar(make_bar("10:03", 100.4, 100.6, 100.2, 100.5))  # backlog: printed before the request
    assert broker.drain_closed_trades() == []
    broker.process_bar(make_bar("10:04", 100.5, 100.5, 90, 91))  # still before it, but the stop protects
    (trade,) = broker.drain_closed_trades()
    assert trade.exit_reason == "stop"


def test_resting_stop_beats_a_requested_exit_when_the_open_gaps_through_it():
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(long_order())
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.4))
    broker.flatten_all("eod", at("10:01"))
    broker.process_bar(make_bar("10:01", 90, 91, 89, 90))
    (trade,) = broker.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason) == (90, "stop_gap")  # same price, truthful label


def test_commissions_reconcile_with_equity():
    broker = PaperBroker(PaperConfig(starting_cash=10_000, slippage_bps=5, commission_per_share=0.01))
    broker.submit_bracket(long_order(qty=100))
    broker.process_bar(make_bar("10:00", 100, 100.5, 99.5, 100.2))
    broker.process_bar(make_bar("10:01", 100.2, 102.5, 100.1, 102.3))
    (trade,) = broker.drain_closed_trades()
    assert trade.commission == pytest.approx(2.0)
    assert broker.account().equity == pytest.approx(10_000 + trade.pnl)


def test_rejects_duplicate_symbol_and_zero_qty():
    broker = PaperBroker()
    broker.submit_bracket(long_order())
    with pytest.raises(ValueError):
        broker.submit_bracket(long_order())
    with pytest.raises(ValueError):
        broker.submit_bracket(BracketOrder("NEW", Side.LONG, 0, stop=9, target=12))


@pytest.mark.parametrize(
    ("side", "bar", "stop", "target", "pnl"),
    [
        # the audit's case: filled at the 100.35 limit on the way down to 100.32, closed at 101.10
        (Side.LONG, (101.00, 101.20, 100.32, 101.10), 99.80, 100.90, 62 * 0.55),
        (Side.SHORT, (99.00, 99.68, 98.80, 98.90), 100.20, 99.10, 62 * 0.55),  # the mirror image
    ],
)
def test_a_target_the_close_proves_was_crossed_after_an_inside_bar_fill_is_taken(side, bar, stop, target, pnl):
    limit = 100.35 if side is Side.LONG else 99.65
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(BracketOrder("TEST", side, 62, stop=stop, target=target, limit=limit))
    broker.process_bar(make_bar("10:00", *bar))
    (trade,) = broker.drain_closed_trades()
    assert (trade.entry_price, trade.exit_price, trade.exit_reason) == (limit, target, "target")
    assert trade.pnl == pytest.approx(pnl)


def test_an_inside_bar_fill_keeps_the_conservative_rules_when_the_close_proves_nothing():
    broker = PaperBroker(NO_SLIP)
    # the high went through the target but the close is back below it: the high may have come first
    broker.submit_bracket(BracketOrder("TEST", Side.LONG, 10, stop=99.80, target=100.90, limit=100.35))
    broker.process_bar(make_bar("10:00", 101.00, 101.20, 100.32, 100.60))
    assert broker.drain_closed_trades() == [] and broker.account().open_symbols == {"TEST"}
    # a stop touched in the same bar wins even when the close is through the target
    broker = PaperBroker(NO_SLIP)
    broker.submit_bracket(BracketOrder("TEST", Side.LONG, 10, stop=99.80, target=100.90, limit=100.35))
    broker.process_bar(make_bar("10:00", 101.00, 101.20, 99.70, 101.10))
    (trade,) = broker.drain_closed_trades()
    assert trade.exit_reason == "stop"
