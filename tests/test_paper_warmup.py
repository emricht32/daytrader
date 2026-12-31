"""Paper trading starts with full lookbacks: the sessions before today are fetched from the
live feed, cached for same-day restarts, and shown to the strategy with orders off."""

from __future__ import annotations

from datetime import datetime, time
from pathlib import Path

import pytest

from daytrader import cli
from daytrader.feeds import alpaca
from daytrader.feeds.warmup import replay, warmup_store
from daytrader.market import ET, business_days_back

from test_rvol_orb import DAYS, TODAY, history, opening_day

CONFIG = Path(__file__).parents[1] / "configs" / "rvol_orb.toml"


class FakeHistory:
    """Alpaca REST stand-in: the quiet 20-session history for each requested symbol."""

    def __init__(self, symbols=("AAA",)):
        self.bars = {s: history(s) for s in symbols}
        self.calls = []

    def __call__(self, batch, start, end):
        self.calls.append((list(batch), start, end))
        return [b for s in batch for b in self.bars.get(s, []) if start <= b.ts < end]


def test_the_store_holds_the_sessions_before_today_and_is_reused_the_same_day(tmp_path):
    fetch = FakeHistory(("AAA", "BBB"))
    stale = tmp_path / "warmup_sip_split_2025-01-01_2025-02-01.db"
    stale.write_bytes(b"")
    kwargs = {"today": TODAY, "sessions": 20, "feed": "sip", "adjustment": "split", "directory": tmp_path,
              "progress": lambda _: None}
    with warmup_store(fetch, ["AAA", "BBB"], **kwargs) as store:
        assert store.days() == DAYS[:-1]  # 20 sessions, not today
        bars = list(store.bars())
    assert bars == sorted(fetch.bars["AAA"] + fetch.bars["BBB"], key=lambda b: (b.ts, b.symbol))
    (_, start, end), _ = fetch.calls
    assert (start, end) == (datetime.combine(business_days_back(TODAY, 20), time(0), ET), datetime.combine(TODAY, time(0), ET))
    assert not stale.exists()  # yesterday's cache is gone

    again = FakeHistory(("AAA", "BBB", "CCC"))
    with warmup_store(again, ["AAA", "BBB", "CCC"], **kwargs):
        pass
    assert [batch for batch, _, _ in again.calls] == [["CCC"]]  # a restart fetches only what's missing


def test_a_reduced_list_replays_like_a_cold_cache_of_that_list(tmp_path):
    """Audit: a cache filled for AAA and BBB replayed BBB to a run that asked for AAA only."""
    kwargs = {"today": TODAY, "sessions": 20, "feed": "sip", "adjustment": "split", "progress": lambda _: None}
    with warmup_store(FakeHistory(("AAA", "BBB")), ["AAA", "BBB"], directory=tmp_path / "warm", **kwargs):
        pass
    with warmup_store(FakeHistory(("AAA", "BBB")), ["AAA"], directory=tmp_path / "warm", **kwargs) as reused:
        warm = list(replay(reused, ["AAA"]))
    with warmup_store(FakeHistory(("AAA", "BBB")), ["AAA"], directory=tmp_path / "cold", **kwargs) as cold:
        assert warm == list(replay(cold, ["AAA"])) == list(cold.bars())
    assert {b.symbol for b in warm} == {"AAA"}


class FakeStream:
    """The live feed: today's bars, then the end of the stream."""

    refuse: str | None = None  # an error the subscription check raises

    def __init__(self, credentials, symbols, *, feed):
        self.feed = feed

    async def check(self):
        if self.refuse:
            raise alpaca.AlpacaError(self.refuse)

    async def bars(self):
        for bar in opening_day("AAA"):  # RVOL 3, breakout at 09:40
            yield bar


@pytest.fixture
def paper_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APCA_API_KEY_ID", "key-id")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "secret")
    monkeypatch.setattr(alpaca, "BarStream", FakeStream)
    monkeypatch.setattr(cli, "_today", lambda: TODAY)
    fetches = []

    def fake_fetch(credentials, symbols, start, end, *, feed, adjustment):
        fetches.append(feed)
        return FakeHistory()(symbols, start, end)

    monkeypatch.setattr(alpaca, "fetch_bars", fake_fetch)
    return fetches


def run_paper(journal, *extra):
    cli.main(["--config", str(CONFIG), "--journal", journal, "paper", "--symbols", "AAA", "--feed", "sip", *extra])


def test_rvol_orb_trades_its_first_live_day_only_when_warmed_up(paper_env, capsys):
    """Without the 20 prior sessions it has no volume norm, so a day S2 trades in every
    backtest would be skipped for the first four weeks of paper trading."""
    run_paper("cold.db", "--warmup-days", "0")
    assert "session: 0 closed trades" in capsys.readouterr().out
    run_paper("warm.db")
    assert "session: 1 closed trades" in capsys.readouterr().out
    assert paper_env == ["sip"]  # history from the live feed, one symbol, fetched once


def test_paper_on_iex_warns_that_volume_rules_see_a_fraction_of_the_tape(paper_env, capsys):
    cli.main(["--config", str(CONFIG), "--journal", "iex.db", "paper", "--symbols", "AAA", "--feed", "iex",
              "--warmup-days", "0"])
    assert "feed iex: volume is IEX's share of the tape" in capsys.readouterr().err


# -- forward test: backtest --start -----------------------------------------------------


def test_backtest_start_warms_on_earlier_days_and_trades_only_from_start(tmp_path, capsys):
    """The nightly forward test replays the file from a fixed first day: the days before
    it fill S2's 20-session lookbacks with orders off, and only the days from it count."""
    from daytrader.feeds import save_csv

    csv = tmp_path / "forward.csv"
    save_csv(sorted(history("AAA") + opening_day("AAA"), key=lambda b: (b.ts, b.symbol)), csv)
    cli.main(["--config", str(CONFIG), "backtest", str(csv), "--paired", "--start", TODAY.isoformat()])
    out = capsys.readouterr().out
    assert out.startswith("Trades          1\n")  # the breakout on the first counted day, warmed
    assert "PAIRED vs BENCHMARK (1 matched days" in out  # the 20 warm-up days are not compared
    save_csv(opening_day("AAA"), csv)  # the same day with no history: no volume norm, no trade
    cli.main(["--config", str(CONFIG), "backtest", str(csv), "--start", TODAY.isoformat()])
    assert capsys.readouterr().out.startswith("Trades          0\n")
    with pytest.raises(SystemExit, match="no trading days"):
        cli.main(["--config", str(CONFIG), "backtest", str(csv), "--start", "2030-01-02"])


def test_a_feed_the_plan_doesnt_include_fails_before_the_warm_up(paper_env, monkeypatch):
    """Owner's first run: 5 minutes of SIP warm-up, then 409 insufficient subscription."""
    monkeypatch.setattr(FakeStream, "refuse", "Alpaca stream error 409: insufficient subscription")
    with pytest.raises(SystemExit, match="insufficient subscription"):
        run_paper("refused.db")
    assert paper_env == []  # no history fetched


def test_auto_stop_skips_a_day_the_market_is_closed(paper_env, monkeypatch, capsys):
    from datetime import date

    monkeypatch.setattr(cli, "_today", lambda: date(2027, 1, 1))  # New Year's Day
    monkeypatch.setattr(FakeStream, "refuse", "must not even connect")
    run_paper("holiday.db", "--stop-after", "16:05")
    assert "2027-01-01 is not a trading day: nothing to do" in capsys.readouterr().out and paper_env == []
