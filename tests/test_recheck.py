"""Every finding in HANDOFF_RECHECK.md as a regression test of the DESIRED behavior.

Each was committed as a strict xfail against the unfixed code, and its marker was removed by
the commit that fixed it. Times ET, default settings unless stated.
"""

import json
import math
from dataclasses import replace
from datetime import timedelta

import pytest

from daytrader.brokers import PaperBroker, PaperConfig
from daytrader.config import Settings, load_settings
from daytrader.engine import Engine
from daytrader.feeds.alpaca import AlpacaError, parse_stream_message
from daytrader.journal import Journal
from daytrader.metrics import format_report, summarize, verdict
from daytrader.models import Side, Signal, Trade
from daytrader.risk import RiskConfig, RiskManager
from daytrader.runner import build_engine, run_backtest
from daytrader.strategies import OpeningRangeBreakout

from helpers import MONDAY, at, make_bar, minutes
from test_replays import AFTER_ENTRY, OTHER_1555, TEST_1555, breakout, replay


def engine_with(journal, **paper):
    return Engine(OpeningRangeBreakout(), RiskManager(RiskConfig()), PaperBroker(PaperConfig(**paper)), journal)


# -- High: B2, a late bar for a HELD symbol -----------------------------------------------

OTHER_1556 = make_bar("15:56", 100, 100, 100, 100, symbol="OTHER")
TEST_1556 = make_bar("15:56", 101.5, 101.5, 101.5, 101.5)  # recovery


def test_late_held_bar_inside_the_lateness_window_matches_the_sorted_replay():
    arrival = breakout() + [AFTER_ENTRY, OTHER_1555, OTHER_1556, TEST_1555, TEST_1556]
    sorted_like_csv = sorted(arrival, key=lambda bar: (bar.ts, bar.symbol))
    assert replay(arrival) == replay(sorted_like_csv)
    (trade,), halted, _ = replay(arrival)
    assert (trade.exit_reason, round(trade.pnl, 2), halted) == ("stop_gap", -519.22, True)


def test_held_bar_after_the_deadline_makes_the_run_incomplete_not_clean():
    other = [make_bar(m, 100, 100, 100, 100, symbol="OTHER") for m in minutes("15:55", "15:59")]
    with Journal() as journal:
        engine = engine_with(journal)
        engine.run(breakout() + [AFTER_ENTRY, *other, TEST_1555])  # TEST 15:55 arrives after 15:58
        assert engine.late_held_bars == 1
        assert any(kind == "late_held_bar" for _, kind, _ in journal.events())


def test_wall_clock_closes_a_minute_during_feed_silence():
    with Journal() as journal:
        engine = engine_with(journal)
        for bar in breakout():  # ends with the 09:45 breakout; no later bar ever arrives
            engine.on_bar(bar)
        engine.close_due(at("09:46") + timedelta(seconds=30))
        assert len(journal._db.execute("SELECT * FROM decisions").fetchall()) == 1


# -- High: B1, off-minute timestamps ------------------------------------------------------


def test_bar_off_the_minute_grid_is_rejected_at_ingestion():
    shifted = breakout()[15]
    with pytest.raises(ValueError, match="minute"):
        replace(shifted, ts=shifted.ts + timedelta(seconds=1))
    with pytest.raises(ValueError, match="minute"):
        replace(shifted, ts=shifted.ts + timedelta(microseconds=1))


# -- High: B6, expired entries ------------------------------------------------------------


def day_with_breakout_at(hhmm):
    bars = [make_bar(m, 100, 101, 99, 100) for m in minutes("09:30", "09:45")]
    bars += [make_bar(m, 100, 100.5, 99.5, 100) for m in minutes("09:45", hhmm)]
    bars.append(make_bar(hhmm, 100.5, 101.6, 100.4, 101.5))
    after = (at(hhmm) + timedelta(minutes=1)).strftime("%H:%M")
    return bars + [make_bar(m, 101.5, 101.6, 101.4, 101.5) for m in minutes(after, "16:00")]


def test_signal_decided_at_1545_is_outside_the_entry_window():
    trades, _, _ = replay(day_with_breakout_at("15:44"))
    assert trades == []


def test_signal_decided_at_1544_still_enters_at_the_1544_open():  # boundary guard (passes today)
    (trade,), _, _ = replay(day_with_breakout_at("15:43"))
    assert trade.opened_at == at("15:44")


def test_morning_entry_whose_next_bar_is_at_flatten_time_expires_unfilled():
    with Journal() as journal:
        engine = engine_with(journal)
        engine.run(breakout() + [TEST_1555])
        assert engine.trades == [] and engine.unresolved == []
        assert any(kind == "entry_canceled" for _, kind, _ in journal.events())


# -- High: reporting ----------------------------------------------------------------------


def winner(i):
    t0 = at("10:00") + timedelta(days=i)
    return Trade("TEST", Side.LONG, 10, 100, 102, 99, t0, t0 + timedelta(minutes=5), "target")


def test_unresolved_exposure_makes_the_verdict_incomplete_never_go():
    report = summarize([winner(i) for i in range(100)], 25_000, unresolved=1)
    assert verdict(report).startswith("INCOMPLETE")
    assert "Closed P&L" in format_report(report)


def test_backtest_wiring_carries_unresolved_and_late_bars_into_the_verdict():
    late_other = [make_bar(m, 100, 100, 100, 100, symbol="OTHER") for m in minutes("15:55", "15:59")]
    result = run_backtest(Settings(), breakout() + [AFTER_ENTRY, *late_other, TEST_1555])
    assert (result.report.unresolved, result.report.late_held_bars) == (1, 1)
    assert verdict(result.report).startswith("INCOMPLETE")


# -- High: R3, malformed live records -----------------------------------------------------

GOOD = {"T": "b", "S": "AAPL", "t": "2026-01-05T15:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}


def test_malformed_stream_records_are_skipped_and_good_bars_still_delivered():
    missing_close = {k: v for k, v in GOOD.items() if k != "c"} | {"S": "MSFT"}
    null_close = GOOD | {"S": "NVDA", "c": None}
    no_symbol = {k: v for k, v in GOOD.items() if k != "S"}
    frame = json.dumps([missing_close, null_close, no_symbol, GOOD])
    assert [bar.symbol for bar in parse_stream_message(frame)] == ["AAPL"]


def test_real_alpaca_errors_still_raise():  # guard (passes today)
    with pytest.raises(AlpacaError, match="402"):
        parse_stream_message(json.dumps([{"T": "error", "code": 402, "msg": "auth failed"}, GOOD]))


# -- High: B4, restart must not erase risk state, positions or fees --------------------------


def test_restart_after_a_halt_stays_halted(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        first = build_engine(Settings(), journal, resume=True)
        first.run(breakout() + [AFTER_ENTRY, make_bar("09:47", 90, 91, 89, 90)])  # gap -> halt at 09:47
        assert first._risk.halted
    with Journal(path) as journal:
        again = build_engine(Settings(), journal, resume=True)
        again.run([make_bar("09:48", 100, 100, 100, 100)])  # same day, after the saved state
        assert again._risk.halted
        signal = Signal("OTHER", Side.LONG, entry=50, stop=49, target=52)
        decision = again._risk.evaluate(signal, again._broker.account(), at("09:49"))
        assert not decision.approved and decision.reason.startswith("halted")


def test_unresolved_position_and_its_paid_fees_survive_a_restart(tmp_path):
    path = tmp_path / "paper.db"
    settings = Settings(paper=PaperConfig(commission_per_share=0.05))
    with Journal(path) as journal:
        build_engine(settings, journal, resume=True).run(breakout() + [AFTER_ENTRY])  # 43 sh (fees budgeted), $2.15 paid
    with Journal(path) as journal:
        resumed = build_engine(settings, journal, resume=True)
        resumed.run([make_bar("09:47", 101.5, 101.6, 101.4, 101.5)])
        (trade,) = resumed.trades
        assert (trade.qty, trade.exit_reason, trade.commission) == (43, "end_of_data", pytest.approx(4.3))
        assert journal.realized_pnl() == pytest.approx(trade.pnl)  # both fees counted, once


def test_position_survives_a_crash_without_finish(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        crashed = build_engine(Settings(), journal, resume=True)
        for bar in breakout() + [AFTER_ENTRY, make_bar("09:47", 101.5, 101.6, 101.4, 101.5)]:
            crashed.on_bar(bar)  # no finish(): the process dies here
    with Journal(path) as journal:
        resumed = build_engine(Settings(), journal, resume=True)
        resumed.run([make_bar("09:48", 101.5, 101.6, 101.4, 101.5)])
        assert resumed.unresolved == ["TEST"]


def test_canceled_entry_does_not_consume_quota_after_restart(tmp_path):  # B7
    path = tmp_path / "paper.db"
    with Journal(path) as journal:
        build_engine(Settings(), journal, resume=True).run(breakout())  # approved, never filled
    with Journal(path) as journal:
        assert journal.entry_days() == []


# -- Smaller corrections ------------------------------------------------------------------


def test_offset_bearing_time_setting_is_rejected(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[risk]\nflatten_at = "15:55-05:00"\n')
    with pytest.raises(ValueError, match="flatten_at"):
        load_settings(path)


def test_nonfinite_day_baseline_fails_closed():
    risk = RiskManager(RiskConfig())
    risk.start_day(MONDAY, math.nan)
    assert risk.halted
    risk.update_equity(25_000)
    assert risk.halted


def test_backtest_refuses_a_paper_journal(tmp_path):
    path = tmp_path / "paper.db"
    with Journal(path, mode="paper"):
        pass
    with pytest.raises(ValueError, match="paper"):
        run_backtest(Settings(), [], path)


def test_unresolved_event_keeps_the_original_exit_reason():
    with Journal() as journal:
        engine = engine_with(journal)
        # EOD is requested when the 15:54 bar closes, and no bar follows it. (A 15:55 bar
        # would now fill it: an exit that came due in a gap fills at the next open, E2.)
        engine.run(breakout() + [AFTER_ENTRY, make_bar("15:54", 101.5, 101.6, 101.4, 101.5)])
        (detail,) = [d for _, kind, d in journal.events() if kind == "unresolved"]
        assert "eod" in detail
