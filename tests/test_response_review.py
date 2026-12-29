"""Every finding in HANDOFF_RECHECK_RESPONSE_REVIEW.md as a test of the DESIRED behavior.

Committed as strict xfail against the unfixed code; each marker is removed by the commit
that fixes it. Times ET, default settings unless stated.
"""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta

import pytest

from daytrader.config import Settings
from daytrader.feeds.alpaca import parse_stream_message
from daytrader.journal import Journal
from daytrader.metrics import verdict
from daytrader.risk import RiskConfig
from daytrader.runner import build_engine, run_backtest, run_live

from helpers import MONDAY, at, make_bar, minutes
from test_recheck import engine_with
from test_replays import AFTER_ENTRY, OTHER_1555, TEST_1555, breakout, replay
from test_runner import ListFeed

xfail = pytest.mark.xfail(strict=True, reason="HANDOFF_RECHECK_RESPONSE_REVIEW.md finding, not fixed yet")
TUESDAY = MONDAY + timedelta(days=1)


def other(start: str, end: str):
    return [make_bar(m, 100, 100, 100, 100, symbol="OTHER") for m in minutes(start, end)]


# -- High: completeness, classified by exposure DURING the missing minute -----------------

TEST_0947_GAP = make_bar("09:47", 90, 91, 89, 90)  # gaps through the 99 stop
TEST_0950_TARGET = make_bar("09:50", 110, 110, 110, 110)  # gaps through the 106.50 target
FLAT_BEFORE_GAP = breakout() + [AFTER_ENTRY, *other("09:47", "09:50"), TEST_0950_TARGET, *other("09:50", "09:54")]


@xfail
def test_late_bar_for_a_minute_when_the_symbol_was_held_is_incomplete_even_if_flat_now():
    arrival = FLAT_BEFORE_GAP + [TEST_0947_GAP]  # TEST already exited at 110 when the gap shows up
    (sorted_trade,), sorted_halted, _ = replay(sorted(arrival, key=lambda b: (b.ts, b.symbol)))
    assert (sorted_trade.exit_reason, round(sorted_trade.pnl, 2), sorted_halted) == ("stop_gap", -576.91, True)
    result = run_backtest(Settings(), arrival)
    assert result.report.late_held_bars == 1
    assert verdict(result.report).startswith("INCOMPLETE")


@xfail
def test_identical_repeat_of_a_processed_held_bar_is_not_incomplete():
    with Journal() as journal:
        engine = engine_with(journal)
        engine.run(breakout() + [AFTER_ENTRY, *other("09:47", "09:50"), AFTER_ENTRY])
        assert (engine.ignored_bars, engine.late_held_bars) == (1, 0)


# -- High: live queue, bars already available are ingested before the clock closes ------


@pytest.mark.parametrize("order", [pytest.param("other-first", marks=xfail), "test-first"])  # test-first: guard
def test_queued_same_minute_bars_give_the_same_risk_result(order):
    pair = [OTHER_1555, TEST_1555] if order == "other-first" else [TEST_1555, OTHER_1555]
    with Journal() as journal:
        engine = engine_with(journal)
        asyncio.run(run_live(engine, ListFeed(breakout() + [AFTER_ENTRY, *pair]), clock=lambda: at("15:57"), tick_seconds=0.01))
        assert [(t.exit_reason, round(t.pnl, 2)) for t in engine.trades] == [("stop_gap", -576.91)]
        assert engine._risk.halted and engine.late_held_bars == 0


# -- High: the wall clock requests EOD even with an empty buffer -------------------------


@xfail
def test_wall_clock_requests_eod_exit_with_no_buffered_minutes():
    with Journal() as journal:
        engine = engine_with(journal)
        for bar in breakout() + [AFTER_ENTRY]:
            engine.on_bar(bar)
        engine.close_due(at("09:47") + timedelta(seconds=20))  # 09:46 closes: TEST held, buffer empty
        engine.close_due(at("15:55") + timedelta(seconds=20))  # nothing buffered, but it's EOD
        engine.on_bar(make_bar("15:56", 101, 101, 101, 101))
        engine.close_due(at("15:57") + timedelta(seconds=20))
        (trade,) = engine.trades
        assert (trade.exit_reason, trade.closed_at) == ("eod", at("15:56"))


# -- High: crash between the saved halt and the flatten request --------------------------


def crash_while_holding(path):
    """Monday: TEST entered at 09:46, the minute closed (09:47 OTHER arrived), then a crash."""
    with Journal(path) as journal:
        engine = build_engine(Settings(), journal, resume=True)
        for bar in breakout() + [AFTER_ENTRY, make_bar("09:47", 100, 100, 100, 100, symbol="OTHER")]:
            engine.on_bar(bar)


@xfail
def test_restored_halt_exits_restored_positions(tmp_path):
    path = tmp_path / "paper.db"
    crash_while_holding(path)
    with Journal(path) as journal:
        journal.save_session(MONDAY, 25_000, halted=True)  # halt saved, flatten never requested
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.run([make_bar("09:48", 100, 100, 100, 100)])
        assert [t.exit_reason for t in resumed.trades] == ["halted"]


# -- High: resume chronology --------------------------------------------------------------


@xfail
def test_resume_rejects_bars_older_than_the_saved_state(tmp_path):
    path = tmp_path / "paper.db"
    crash_while_holding(path)
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.run([make_bar("09:40", 90, 91, 89, 90)])  # before the 09:46 entry
        assert resumed.trades == [] and resumed.ignored_bars == 1


@xfail
def test_crash_then_next_day_open_enforces_the_missed_flatten(tmp_path):
    path = tmp_path / "paper.db"
    crash_while_holding(path)
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.run([make_bar("09:30", 103, 103.5, 102.5, 103, day=TUESDAY)])
        (trade,) = resumed.trades
        assert (trade.exit_reason, trade.closed_at) == ("missed_eod", at("09:30", TUESDAY))


# -- High if sessions overlap: one writer per journal -------------------------------------


@xfail
def test_second_writer_on_the_same_journal_is_refused(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path, mode="paper"):
        with pytest.raises(RuntimeError, match="in use"):
            Journal(path, mode="paper")
    with Journal(path, mode="paper"):  # released on close
        pass


# -- Other findings -------------------------------------------------------------------------


@xfail
def test_expired_entry_frees_its_slot_without_waiting_for_its_symbol():
    other_range = [make_bar(m, 100, 101, 99, 100, symbol="OTHER") for m in minutes("09:30", "09:45")]
    other_wait = [make_bar(m, 100, 100.5, 99.5, 100, symbol="OTHER") for m in minutes("09:45", "09:59")]
    other_break = [make_bar("09:59", 100.5, 101.6, 100.4, 101.5, symbol="OTHER"), *other("10:00", "10:02")]
    test_signal_then_silent = breakout()  # TEST approved at 09:46, never reports again
    bars = sorted(test_signal_then_silent + other_range + other_wait + other_break, key=lambda b: (b.ts, b.symbol))
    settings = replace(Settings(), risk=RiskConfig(max_trades_per_day=1))
    with Journal() as journal:
        build_engine(settings, journal).run(bars)
        approved = [row[0] for row in journal._db.execute("SELECT symbol FROM decisions WHERE approved = 1")]
        assert approved == ["TEST", "OTHER"]


GOOD = {"T": "b", "S": "AAPL", "t": "2026-01-05T14:45:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}


@xfail
@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(None, id="null-record"),
        pytest.param({**GOOD, "t": "2026-01-05T14:45:00"}, id="timestamp-without-offset"),
        pytest.param({**GOOD, "c": 10**400}, id="integer-overflow"),
    ],
)
def test_malformed_record_is_skipped_and_the_next_bar_delivered(bad):
    message = "[" + json.dumps(bad) + "," + json.dumps(GOOD) + "]"
    assert [bar.symbol for bar in parse_stream_message(message)] == ["AAPL"]


@xfail
def test_shutdown_before_any_resumed_bar_still_reports_the_open_position(tmp_path):
    path = tmp_path / "paper.db"
    crash_while_holding(path)
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.finish("shutdown")
        assert resumed.unresolved == ["TEST"]


@xfail
def test_resume_with_a_different_starting_cash_is_refused(tmp_path):
    path = tmp_path / "paper.db"
    crash_while_holding(path)
    richer = replace(Settings(), paper=replace(Settings().paper, starting_cash=30_000))
    with Journal(path) as journal, pytest.raises(ValueError, match="starting_cash"):
        build_engine(richer, journal, resume=True)


@xfail
def test_populated_legacy_journal_without_a_mode_must_be_claimed_explicitly(tmp_path):
    path = tmp_path / "old.db"
    with Journal(path) as journal:  # an older version: no mode stamp, but real history
        journal.record_event(at("09:30"), "halt", "legacy")
    with pytest.raises(ValueError, match="no mode"):
        Journal(path, mode="backtest")
