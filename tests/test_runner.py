"""Live-mode wiring: resuming from the journal and running off an async feed."""

import asyncio
import os
from datetime import timedelta

import pytest

from daytrader.config import Settings, load_dotenv
from daytrader.feeds import load_csv, save_csv, synthetic_bars
from daytrader.journal import Journal
from daytrader.runner import build_engine, run_live

from test_engine import stopped_out_day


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
        asyncio.run(run_live(engine, ListFeed(bars)))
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
        resumed.run(stopped_out_day())  # same day again: strategy re-fires, risk sees 2 entries today
        assert resumed.trades[0].qty < first.trades[0].qty  # sized off the smaller equity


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
