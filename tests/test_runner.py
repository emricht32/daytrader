"""Live-mode wiring: resuming from the journal and running off an async feed."""

import asyncio
import math
import os
from dataclasses import replace
from datetime import timedelta

import pytest

from daytrader.config import Settings, load_dotenv
from daytrader.feeds import load_csv, save_csv, synthetic_bars
from daytrader.journal import Journal
from daytrader.runner import build_engine, run_live

from helpers import MONDAY, at, make_bar, minutes
from test_engine import stopped_out_day
from test_replays import AFTER_ENTRY, TEST_1555, breakout


class ListFeed:
    def __init__(self, bars):
        self._bars = bars

    async def bars(self):
        for bar in self._bars:
            yield bar


def test_run_live_trades_and_flattens_on_shutdown():
    bars = stopped_out_day()[:17]  # breakout + stop, then the feed just ends
    with Journal() as journal:
        engine = build_engine(Settings(), journal)
        asyncio.run(run_live(engine, ListFeed(bars), clock=lambda: at("09:30")))  # pre-market: the clock closes nothing
        assert [t.exit_reason for t in engine.trades] == ["stop"]


class SilentAfterBars:
    """Delivers bars, then goes silent for a while, recording what the journal saw."""

    def __init__(self, bars, journal):
        self._bars, self._journal = bars, journal
        self.decisions_during_silence = None

    async def bars(self):
        for bar in self._bars:
            yield bar
        await asyncio.sleep(0.2)
        self.decisions_during_silence = len(self._journal._db.execute("SELECT * FROM decisions").fetchall())


def test_run_live_closes_the_last_minute_during_feed_silence():
    with Journal() as journal:
        engine = build_engine(Settings(), journal)
        feed = SilentAfterBars(stopped_out_day()[:16], journal)  # ends with the 09:45 breakout
        clock = lambda: stopped_out_day()[16].ts + timedelta(seconds=20)  # 09:46:20, past 09:45 + 75 s
        asyncio.run(run_live(engine, feed, clock=clock, tick_seconds=0.02))
        assert feed.decisions_during_silence == 1  # decided by the clock, before the feed ended


def test_run_live_surfaces_feed_errors_and_still_finishes():
    class Broken:
        async def bars(self):
            yield stopped_out_day()[0]
            raise RuntimeError("auth failed")

    with Journal() as journal:
        engine = build_engine(Settings(), journal)
        with pytest.raises(RuntimeError, match="auth failed"):
            asyncio.run(run_live(engine, Broken(), tick_seconds=0.02))
        assert engine._open == {}  # finish() still ran


def test_resume_restores_equity_and_entry_history(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        first = build_engine(Settings(), journal, resume=True)
        first.run(stopped_out_day())
        loss = first.trades[0].pnl

    with Journal(path) as journal:
        assert journal.realized_pnl() == pytest.approx(loss)
        assert len(journal.entry_days()) == 1
        resumed = build_engine(Settings(), journal, resume=True)
        equity = resumed._broker.account().equity
        assert equity == pytest.approx(Settings().paper.starting_cash + loss)
        tuesday = [replace(bar, ts=bar.ts + timedelta(days=1)) for bar in stopped_out_day()]
        resumed.run(tuesday)  # replaying Monday would be rejected as stale
        # Sized off the resumed equity. The two days' sizes can round to the same share count,
        # so pin the formula instead: entry limit 101.50 + 0.1 x 2.50 = 101.75, stop 99.00.
        risk_budget = equity * Settings().risk.risk_per_trade_pct / 100
        assert resumed.trades[0].qty == math.floor(risk_budget / (101.75 - 99.0))
        assert len(journal.entry_days()) == 2


def test_next_day_resume_gets_a_fresh_baseline_after_a_halt(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:  # Monday ends halted
        monday = build_engine(Settings(), journal, resume=True)
        monday.run(breakout() + [AFTER_ENTRY, TEST_1555])
        assert monday._risk.halted
    tuesday = MONDAY + timedelta(days=1)
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.run([make_bar(m, 100, 101, 99, 100, day=tuesday) for m in minutes("09:30", "09:35")])
        assert not resumed._risk.halted
        assert journal.last_session()[0] == tuesday


def test_leftover_position_exits_at_the_next_days_first_bar(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        build_engine(Settings(), journal, resume=True).run(breakout() + [AFTER_ENTRY])  # left unresolved
    tuesday = MONDAY + timedelta(days=1)
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.run([make_bar("09:30", 103, 103.5, 102.5, 103, day=tuesday)])
        (trade,) = resumed.trades
        assert (trade.closed_at.date(), trade.exit_reason) == (tuesday, "end_of_data")
        assert journal.open_positions() == [] and resumed.unresolved == []


def test_a_position_is_never_both_closed_and_open_in_the_journal(tmp_path):
    held_then_stopped = breakout() + [
        AFTER_ENTRY,  # 09:46 entry fills, held
        make_bar("09:47", 101.5, 101.6, 98.5, 98.8),  # stop hit
        make_bar("09:48", 99, 99, 99, 99),  # closes the 09:47 minute
    ]
    seen_open = False
    with Journal(tmp_path / "paper.db") as journal:
        engine = build_engine(Settings(), journal, resume=True)
        for bar in held_then_stopped:
            engine.on_bar(bar)
            open_symbols = {p.symbol for p in journal.open_positions()}
            closed_symbols = {t["symbol"] for t in journal.trades()}
            assert not open_symbols & closed_symbols
            seen_open |= bool(open_symbols)
        assert seen_open and len(journal.trades()) == 1 and journal.open_positions() == []


def test_csv_round_trip(tmp_path):
    bars = list(synthetic_bars(["AAA", "BBB"], days=1, seed=1))
    path = tmp_path / "bars.csv"
    assert save_csv(bars, path) == len(bars)
    assert load_csv(path) == sorted(bars, key=lambda b: (b.ts, b.symbol))


def test_load_dotenv_does_not_override_real_env(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# comment\nDT_TEST_A=from_file\nDT_TEST_B='quoted'\n")
    monkeypatch.setenv("DT_TEST_A", "from_env")
    monkeypatch.delenv("DT_TEST_B", raising=False)
    load_dotenv(path)
    assert (os.environ["DT_TEST_A"], os.environ["DT_TEST_B"]) == ("from_env", "quoted")


class OpenEnded:
    """A live feed that delivers its bars, then stays connected (quiet) for ``linger`` s."""

    def __init__(self, bars, linger=30.0):
        self._bars, self._linger = bars, linger

    async def bars(self):
        for bar in self._bars:
            yield bar
        await asyncio.sleep(self._linger)


def test_run_live_stops_by_itself_once_past_stop_after_and_flat():
    """Auto-stop: no Ctrl-C. A quiet afternoon feed would otherwise run forever."""
    bars = stopped_out_day()[:17]  # breakout + stop: flat again
    with Journal() as journal:
        engine = build_engine(Settings(), journal)
        asyncio.run(asyncio.wait_for(
            run_live(engine, OpenEnded(bars), clock=lambda: at("16:06"), tick_seconds=0.01, stop_at=at("16:05")), 5))
        assert engine.flat and [t.exit_reason for t in engine.trades] == ["stop"]


def test_run_live_keeps_running_past_stop_after_while_a_position_is_open(caplog):
    bars = breakout() + [AFTER_ENTRY]  # long, still open
    with Journal() as journal:
        engine = build_engine(Settings(), journal)
        asyncio.run(run_live(engine, OpenEnded(bars, linger=0.1), clock=lambda: at("09:30"), tick_seconds=0.01,
                             stop_at=at("09:00")))
        assert "still open (TEST): waiting for the exits before stopping" in caplog.text  # ran until the feed ended
