"""Guards added with the fixes for HANDOFF_VALIDATION_REVIEW.md, beyond its own counterexamples."""

import shutil
import sqlite3
from datetime import date, timedelta

import pytest

from daytrader.config import Settings
from daytrader.control import Inbox, SessionControl, apply_command
from daytrader.journal import Journal
from daytrader.market import SPECIAL_CLOSURES, is_trading_day
from daytrader.mcp_server import read_status
from daytrader.models import AccountSnapshot, Side, Signal
from daytrader.risk import RiskConfig, RiskManager
from daytrader.runner import build_engine

from helpers import MONDAY, at, make_bar
from test_control import holding
from test_replays import AFTER_ENTRY, breakout


# -- C1 / W10: pause cancels pending entries, stamped with the command's time ---------


def test_pause_cancel_is_journaled_at_the_command_time_and_frees_the_slot(tmp_path):
    with Journal(tmp_path / "paper.db") as journal:
        engine = build_engine(Settings(), journal, resume=True)
        for bar in breakout():
            engine.on_bar(bar)
        engine.close_due(at("09:47"))  # the 09:45 breakout is approved, not filled
        paused_at = at("09:47") + timedelta(seconds=30)
        reply = apply_command(engine, "pause", paused_at)
        assert "1 pending entry(ies) canceled" in reply
        canceled = [(ts, d) for ts, kind, d in journal.events() if kind == "entry_canceled"]
        assert canceled == [(paused_at.isoformat(), "TEST x45: paused")]
        assert engine._risk._entry_days == []  # the canceled approval no longer counts


# -- C2: resume time is saved, so a restart can't buy the paused backlog either --------


def run_breakout_after_restart(path):
    with Journal(path) as journal:
        engine = build_engine(Settings(), journal, resume=True)
        engine.run(breakout() + [AFTER_ENTRY])
        return journal.entry_days()


def test_resume_time_survives_a_restart(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        engine = build_engine(Settings(), journal, resume=True)
        apply_command(engine, "pause", at("09:30"))
        apply_command(engine, "resume", at("10:00"))
    assert run_breakout_after_restart(path) == []


def test_without_commands_the_same_bars_do_buy(tmp_path):  # control for the test above
    assert run_breakout_after_restart(tmp_path / "paper.db") == [MONDAY]


# -- C2 migration: journals written before exit_requested_at existed -------------------

OLD_POSITIONS = """
CREATE TABLE positions (
    symbol TEXT PRIMARY KEY, side TEXT NOT NULL, qty INTEGER NOT NULL,
    entry_price REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL,
    opened_at TEXT NOT NULL, mark REAL NOT NULL, entry_commission REAL NOT NULL,
    exit_requested TEXT
);
INSERT INTO positions VALUES ('TEST', 'LONG', 45, 101.5, 99, 106.5, '2025-03-03T09:46:00-05:00', 101.5, 0, 'eod');
"""


def test_an_older_journal_is_readable_and_upgraded_in_place(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.executescript(OLD_POSITIONS)
    with Journal.read_only(path) as reader:  # can't migrate: a missing column reads as "no time saved"
        (position,) = reader.open_positions()
        assert (position.exit_requested, position.exit_requested_at) == ("eod", None)
    with Journal(path) as journal:
        columns = {row[1] for row in journal._db.execute("PRAGMA table_info(positions)")}
        assert "exit_requested_at" in columns
        assert [p.symbol for p in journal.open_positions()] == ["TEST"]


# -- C3: a command is applied once, even when its acknowledgement has to be retried ----


def test_command_is_applied_once_while_its_acknowledgement_retries(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal, Inbox(path, busy_timeout=0.01) as inbox, Inbox(path) as sender:
        engine = holding(journal)
        control = SessionControl(inbox, engine)
        command_id = inbox.send("flatten_all", at("10:00"))
        sender._db.execute("BEGIN IMMEDIATE")  # another process holds the inbox's write lock
        control.drain(at("10:00"))  # applied; the acknowledgement fails and is logged
        assert inbox.result(command_id) is None
        sender._db.rollback()
        control.drain(at("10:01"))  # acknowledged now, not applied a second time
        assert inbox.result(command_id).startswith("paused and flattening: 1 exit")
        flattens = [(ts, d) for ts, kind, d in journal.events() if kind == "flatten"]
        assert flattens == [(at("10:00").isoformat(), "manual")]
        engine.on_bar(make_bar("10:01", 103, 103, 103, 103))
        engine.close_due(at("10:03"))
        assert [(t.exit_reason, t.closed_at) for t in engine.trades] == [("manual", at("10:01"))]


# -- W7 / W8: status explains a crashed writer and dates each mark ---------------------


def test_status_reports_each_marks_own_time_next_to_the_checkpoint_time(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        engine = holding(journal)
        engine.close_due(at("10:00"))  # feed silent since 09:46: the checkpoint moves, the mark doesn't
        status = read_status(path)
    assert status["as_of"] == "2026-01-05 09:58 ET"
    assert [p["mark_at"] for p in status["positions"]] == ["2026-01-05 09:47 ET"]


def test_status_explains_an_unfinished_write_instead_of_a_bare_readonly_error(tmp_path):
    src, crashed = tmp_path / "paper.db", tmp_path / "crashed.db"
    with Journal(src) as journal:
        holding(journal)
    # Copy the journal mid-commit (after SQLite synced its rollback journal): what a crash leaves.
    db = sqlite3.connect(src)
    db.execute("PRAGMA cache_size=2")
    db.execute("CREATE TABLE filler (x)")
    db.executemany("INSERT INTO filler VALUES (?)", [("a" * 500,)] * 200)
    db.commit()
    db.execute("BEGIN")
    db.execute("UPDATE filler SET x = 'b' || x")  # touches every page: the cache must spill
    shutil.copy(src, crashed)
    shutil.copy(f"{src}-journal", f"{crashed}-journal")
    db.rollback()
    db.close()
    with pytest.raises(RuntimeError, match="unfinished write.*Start `daytrader paper` once"):
        read_status(crashed)
    Journal(crashed).close()  # what starting a session does first: a writer rolls it back
    assert [p["symbol"] for p in read_status(crashed)["positions"]] == ["TEST"]


# -- E3: position size budgets the round-trip fees ------------------------------------


@pytest.mark.parametrize(("fee", "qty"), [(0.0, 22), (0.25, 20)])
def test_size_budgets_both_commissions(fee, qty):
    """Stop 5 below a 100 signal; the limit sits 0.1R above: 100.50. Budget: $125.
    No fee: 125 / 5.50 = 22.7 -> 22. $0.25 a side: 125 / (5.50 + 0.50) = 20.8 -> 20."""
    risk = RiskManager(RiskConfig(enforce_pdt=False))
    risk.start_day(MONDAY, 25_000)
    signal = Signal("AAPL", Side.LONG, entry=100.0, stop=95.0, target=110.0)
    decision = risk.evaluate(signal, AccountSnapshot(25_000, frozenset(), fee_per_share=fee), at("10:00"))
    assert decision.qty == qty
    assert decision.qty * (5.50 + 2 * fee) <= 125  # planned loss at the stop, fees included


# -- E4 / W13: sourced one-off closures --------------------------------------------------


@pytest.mark.parametrize("day", sorted(SPECIAL_CLOSURES))
def test_one_off_closures_are_weekdays_and_closed(day):
    assert day.weekday() < 5  # a weekend entry would be a typo: the market is closed anyway
    assert not is_trading_day(day)


def test_the_day_after_a_one_off_closure_trades():
    assert is_trading_day(date(2018, 12, 6)) and is_trading_day(date(2012, 10, 31))
