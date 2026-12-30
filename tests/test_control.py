"""Operator control: pause / resume / flatten_all through the inbox, and the MCP read side."""

import asyncio
import sqlite3

import pytest

from daytrader.config import Settings
from daytrader.control import Inbox, SessionControl, apply_command
from daytrader.journal import Journal, in_use
from daytrader.mcp_server import read_pnl, read_status, send_command
from daytrader.runner import build_engine, run_live

from helpers import MONDAY, at, make_bar
from test_engine import stopped_out_day
from test_replays import AFTER_ENTRY, TEST_1555, breakout
from test_runner import ListFeed


def holding(journal):
    """An engine holding TEST x45 from 101.50 (stop 99), entry filled at 09:46."""
    engine = build_engine(Settings(), journal, resume=True)
    for bar in breakout() + [AFTER_ENTRY]:
        engine.on_bar(bar)
    engine.close_due(at("09:48"))  # the clock closes 09:46: the entry fills
    assert [p.symbol for p in engine._broker.positions()] == ["TEST"]
    return engine


# -- pause / resume / flatten_all -------------------------------------------------------


def test_paused_engine_opens_nothing():
    with Journal() as journal:
        engine = build_engine(Settings(), journal)
        engine.set_paused(True, at("09:30"))
        engine.run(breakout() + [AFTER_ENTRY])
        assert engine.rejections["paused by operator"] == 1
        assert engine.trades == [] and journal.open_positions() == []


def test_pause_keeps_protecting_open_positions():
    with Journal() as journal:
        engine = holding(journal)
        apply_command(engine, "pause", at("10:00"))
        engine.on_bar(TEST_1555)
        engine.close_due(at("15:57"))
        assert [t.exit_reason for t in engine.trades] == ["stop_gap"]


def test_pause_survives_a_restart(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        apply_command(build_engine(Settings(), journal, resume=True), "pause", at("09:31"))
    with Journal(path) as journal:
        engine = build_engine(Settings(), journal, resume=True)
        engine.run(breakout() + [AFTER_ENTRY])
        assert engine.rejections["paused by operator"] == 1
        assert [kind for _, kind, _ in journal.events()] == ["pause"]


def test_resume_allows_entries_again():
    with Journal() as journal:
        engine = build_engine(Settings(), journal)
        apply_command(engine, "pause", at("09:30"))
        apply_command(engine, "resume", at("09:31"))
        engine.run(breakout() + [AFTER_ENTRY])
        assert engine.rejections["paused by operator"] == 0
        assert journal.paused() is False


def test_flatten_all_pauses_and_exits_on_the_next_bar():
    with Journal() as journal:
        engine = holding(journal)
        result = apply_command(engine, "flatten_all", at("10:00"))
        assert "1 exit(s)/cancel(s)" in result
        assert [p.exit_requested for p in journal.open_positions()] == ["manual"]  # journaled before any fill
        engine.on_bar(make_bar("10:00", 101.8, 102, 101.7, 101.9))
        engine.close_due(at("10:02"))
        assert [t.exit_reason for t in engine.trades] == ["manual"]
        assert journal.paused() is True  # or the next breakout buys straight back in


# -- inbox -----------------------------------------------------------------------------


def test_inbox_round_trip_and_unknown_commands(tmp_path):
    with Inbox(tmp_path / "paper.db") as inbox:
        with pytest.raises(ValueError, match="unknown command"):
            inbox.send("buy_everything")
        first, second = inbox.send("pause"), inbox.send("resume")
        assert [c.command for c in inbox.pending()] == ["pause", "resume"]
        inbox.complete(first, "ok", at("09:31"))
        assert inbox.result(first) == "ok" and inbox.result(second) is None
        assert [c.id for c in inbox.pending()] == [second]


def test_run_live_applies_queued_commands_before_that_ticks_bars(tmp_path):
    with Journal() as journal, Inbox(tmp_path / "paper.db") as inbox:
        inbox.send("pause")
        engine = build_engine(Settings(), journal)
        asyncio.run(run_live(engine, ListFeed(breakout() + [AFTER_ENTRY]), clock=lambda: at("09:30"), inbox=inbox))
        assert engine.rejections["paused by operator"] == 1
        assert inbox.pending() == []


# -- read side: read-only journal, lock probe, fresh marks ------------------------------


def test_read_only_journal_reads_while_the_session_writes_and_cannot_write(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as writer:
        holding(writer)
        with Journal.read_only(path) as reader:
            assert [p.symbol for p in reader.open_positions()] == ["TEST"]
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                reader.save_paused(True)
    with pytest.raises(FileNotFoundError, match="daytrader paper"):
        Journal.read_only(tmp_path / "missing.db")


def test_in_use_tells_whether_a_session_holds_the_journal(tmp_path):
    path = tmp_path / "paper.db"
    assert in_use(path) is False
    with Journal(path):
        assert in_use(path) is True
    assert in_use(path) is False


def test_live_checkpoints_refresh_the_saved_mark_every_minute():
    with Journal() as journal:
        engine = holding(journal)
        engine.on_bar(make_bar("09:47", 101.5, 102, 101.4, 101.9))  # price-only change
        engine.close_due(at("09:49"))
        assert [p.mark for p in journal.open_positions()] == [101.9]


def test_status_matches_the_engines_own_equity(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        engine = holding(journal)
        status = read_status(path)
        assert status["session_running"] is True and status["paused"] is False
        assert status["equity"] == pytest.approx(engine._broker.account().equity, abs=0.01)
        (position,) = status["positions"]
        assert (position["symbol"], position["qty"], position["exit_requested"]) == ("TEST", 45, None)
        assert status["as_of"] == f"{MONDAY} 09:46 ET"
    assert read_status(path)["session_running"] is False


def test_pnl_lists_todays_trades(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        engine = build_engine(Settings(), journal, resume=True)
        engine.run(stopped_out_day())
        (trade,) = engine.trades
    pnl = read_pnl(path)
    assert pnl["day"] == MONDAY.isoformat()
    assert pnl["realized_today"] == pnl["day_pnl"] == pnl["total_pnl"] == round(trade.pnl, 2)
    assert [(t["symbol"], t["exit"]) for t in pnl["trades_today"]] == [("TEST", "stop")]


# -- send_command ----------------------------------------------------------------------


def test_commands_need_a_journal(tmp_path):
    with pytest.raises(FileNotFoundError):
        send_command(tmp_path / "missing.db", "pause")


def test_with_no_session_running_a_command_is_queued_without_waiting(tmp_path):
    path = tmp_path / "paper.db"
    Journal(path).close()
    naps = []
    reply = send_command(path, "pause", sleep=naps.append)
    assert reply["applied"] is False and "next starts" in reply["note"] and naps == []
    assert read_status(path)["queued_commands"] == 1


def test_a_running_session_applies_the_command_and_the_sender_sees_the_result(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal, Inbox(path) as session_inbox:
        engine = holding(journal)

        control = SessionControl(session_inbox, engine)

        def session_tick(_seconds):  # stands in for run_live's next tick
            control.drain(at("10:00"))

        reply = send_command(path, "flatten_all", sleep=session_tick)
        assert reply["applied"] is True
        assert reply["result"].startswith("paused and flattening: 1 exit")
        assert journal.paused() is True


# -- MCP wiring ------------------------------------------------------------------------


def test_server_exposes_five_tools_with_honest_hints(tmp_path):
    pytest.importorskip("mcp")
    from daytrader.mcp_server import build_server

    path = tmp_path / "paper.db"
    Journal(path).close()
    server = build_server(path)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert set(tools) == {"status", "pnl", "pause", "resume", "flatten_all"}
    assert tools["status"].annotations.read_only_hint and tools["pnl"].annotations.read_only_hint
    assert tools["flatten_all"].annotations.destructive_hint and not tools["pause"].annotations.destructive_hint
    result = asyncio.run(server.call_tool("status", {}))
    assert '"session_running":false' in result.content[0].text.replace(" ", "")
