"""Guards added with the fixes for HANDOFF_VALIDATION_REVIEW.md, beyond its own counterexamples."""

import sqlite3
from datetime import timedelta

from daytrader.config import Settings
from daytrader.control import Inbox, SessionControl, apply_command
from daytrader.journal import Journal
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
