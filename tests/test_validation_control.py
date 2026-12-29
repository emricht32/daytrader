"""Material control-plane regressions. All journals are disposable."""

import asyncio
import sqlite3

import pytest

from daytrader.config import Settings
from daytrader.control import Inbox, apply_command
from daytrader.journal import Journal
from daytrader.mcp_server import read_status
from daytrader.runner import build_engine, run_live

from helpers import at, make_bar
from test_control import holding
from test_replays import AFTER_ENTRY, TEST_1555, breakout
from test_runner import ListFeed


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="pause gates signal approval, not a pending fill")
def test_pause_blocks_unfilled_entry(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as writer:
        engine = build_engine(Settings(), writer, resume=True)
        for bar in breakout():
            engine.on_bar(bar)
        engine.close_due(at("09:47"))  # 09:45 breakout approved; no fill bar yet
        apply_command(engine, "pause", at("09:47"))
        engine.on_bar(make_bar("09:47", AFTER_ENTRY.open, 102, 101, 101.5))
        engine.close_due(at("09:49"))
        assert read_status(path)["positions"] == []


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="manual flatten consumes a pre-request backlog bar")
def test_manual_flatten_waits_for_post_request_bar(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as writer, Inbox(path) as inbox:
        engine = holding(writer)
        now = at("10:00")
        inbox.send("flatten_all", now)
        bars = [make_bar("09:49", 101.5, 102, 101, 101.5), make_bar("10:01", 103, 103, 103, 103)]
        asyncio.run(run_live(engine, ListFeed(bars), clock=lambda: now, inbox=inbox))
        (trade,) = engine.trades
        assert (trade.exit_reason, trade.closed_at) == ("manual", bars[1].ts)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="status combines positions and cash from different commits")
def test_status_is_one_committed_account_state(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    with Journal(path) as writer:
        engine = holding(writer)
        before = read_status(path)
        # Commit a real stop between two reads, not before or after the whole response.
        # WAL lets the commit proceed even if the reader correctly pins its snapshot.
        writer._db.execute("PRAGMA journal_mode=WAL").fetchone()
        original = Journal.open_positions

        def positions_then_stop(reader):
            positions = original(reader)
            engine.on_bar(TEST_1555)
            engine.close_due(at("15:57"))
            return positions

        with monkeypatch.context() as patch:
            patch.setattr(Journal, "open_positions", positions_then_stop)
            observed = read_status(path)
        after = read_status(path)
        assert observed in (before, after)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="an inbox acknowledgement timeout aborts bar processing")
def test_busy_inbox_does_not_drop_protective_stop(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as writer, Inbox(path) as inbox, Inbox(path) as sender:
        engine = holding(writer)
        inbox.send("pause", at("15:56"))
        inbox._db.execute("PRAGMA busy_timeout=10")  # same error as the default 5 s, without the wait
        sender._db.execute("BEGIN IMMEDIATE")
        try:
            asyncio.run(run_live(engine, ListFeed([TEST_1555]), clock=lambda: at("15:56"), inbox=inbox))
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
        assert [t.exit_reason for t in engine.trades] == ["stop_gap"]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="resume authorizes an entry from the paused interval")
def test_resume_does_not_buy_a_historical_breakout(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as writer, Inbox(path) as inbox:
        engine = build_engine(Settings(), writer, resume=True)
        apply_command(engine, "pause", at("09:30"))
        now = at("10:00")
        inbox.send("resume", now)
        asyncio.run(run_live(engine, ListFeed(breakout() + [AFTER_ENTRY]), clock=lambda: now, inbox=inbox))
        assert writer.entry_days() == []  # every bar predates the resume
