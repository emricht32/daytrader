"""Engine support every research strategy relies on: whole-minute strategy calls, scheduled
(timed) exits, equal-dollar sizing, no-take-profit brackets, and strategy selection."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, time

import pytest

from daytrader.brokers import PaperBroker
from daytrader.config import Settings, apply_overrides, load_settings
from daytrader.engine import Engine
from daytrader.journal import Journal
from daytrader.models import AccountSnapshot, Side, Signal, no_target
from daytrader.risk import RiskConfig, RiskManager

from helpers import at, make_bar, minutes


class Scripted:
    """Emits ``signal`` when the minute ending at ``when`` closes; records what it saw."""

    def __init__(self, signal: Signal, when: datetime) -> None:
        self.signal, self.when, self.seen = signal, when, []

    def on_minute(self, bars):
        self.seen.append(sorted(bar.symbol for bar in bars))
        return [self.signal] if bars and bars[0].end == self.when else []


def timed_signal(exit_at: datetime, **overrides) -> Signal:
    fields = dict(symbol="TEST", side=Side.LONG, entry=100.0, stop=98.0, target=no_target(Side.LONG),
                  reason="timed", exit_at=exit_at, size_pct=20.0)
    return Signal(**(fields | overrides))


def run(strategy, bars, risk=RiskConfig(enforce_pdt=False)):
    with Journal() as journal:
        engine = Engine(strategy, RiskManager(risk), PaperBroker(), journal)
        engine.run(bars)
        return engine, journal.trades()


def flat_day(start="09:30", end="16:00", skip=()):
    return [make_bar(m, 100, 100.5, 99.5, 100) for m in minutes(start, end) if m not in skip]


def test_strategy_sees_every_symbol_of_a_minute_at_once():
    bars = [make_bar("09:30", 100, 101, 99, 100, symbol=s) for s in ("MSFT", "AAPL")]
    bars += [make_bar("09:31", 100, 101, 99, 100, symbol="AAPL")]
    strategy = Scripted(timed_signal(at("15:00")), at("23:00"))
    run(strategy, bars)
    assert strategy.seen[0] == ["AAPL", "MSFT"]


def test_timed_exit_fills_at_the_open_of_the_first_bar_starting_at_the_exit_time():
    strategy = Scripted(timed_signal(at("14:30")), at("14:00"))  # decided 14:00 -> fills at the 14:00 open
    engine, trades = run(strategy, flat_day())
    (trade,) = engine.trades
    assert (trade.opened_at, trade.closed_at, trade.exit_reason) == (at("14:00"), at("14:30"), "time_exit")
    assert trades[0]["exit_reason"] == "time_exit"


def test_timed_exit_that_falls_in_a_gap_fills_at_the_next_real_bar():
    strategy = Scripted(timed_signal(at("14:30")), at("14:00"))
    engine, _ = run(strategy, flat_day(skip=minutes("14:28", "14:33")))
    assert engine.trades[0].closed_at == at("14:33")


def test_protective_stop_still_fires_before_the_scheduled_exit():
    bars = flat_day()
    bars[minutes("09:30", "16:00").index("14:10")] = make_bar("14:10", 99, 99, 97, 97.5)
    engine, _ = run(Scripted(timed_signal(at("14:30")), at("14:00")), bars)
    assert engine.trades[0].exit_reason == "stop"
    assert engine.trades[0].exit_price == pytest.approx(98.0 * (1 - 2 / 10_000))  # market stop pays slippage


def test_eod_flatten_still_wins_over_a_later_scheduled_exit():
    engine, _ = run(Scripted(timed_signal(at("15:59")), at("15:30")), flat_day())
    assert engine.trades[0].exit_reason == "eod"


def test_equal_dollar_size_is_a_share_of_equity_capped_by_max_position_pct():
    risk = RiskManager(RiskConfig(enforce_pdt=False))
    risk.start_day(at("10:00").date(), 25_000)
    account = AccountSnapshot(equity=25_000, open_symbols=frozenset())
    sized = risk.evaluate(timed_signal(at("14:30")), account, at("10:00"))
    assert sized.qty == math.floor(25_000 * 0.20 / sized.entry_limit)
    capped = risk.evaluate(timed_signal(at("14:30"), size_pct=60.0), account, at("10:00"))
    assert capped.qty == math.floor(25_000 * 0.25 / capped.entry_limit)  # max_position_pct 25


def test_size_pct_out_of_range_is_rejected():
    with pytest.raises(ValueError, match="size_pct"):
        timed_signal(at("14:30"), size_pct=0.0)


def test_no_target_and_scheduled_exit_survive_a_restart():
    signal = timed_signal(at("14:30"))
    with Journal() as journal:
        engine = Engine(Scripted(signal, at("14:00")), RiskManager(RiskConfig(enforce_pdt=False)), PaperBroker(), journal)
        for bar in flat_day(end="14:05"):
            engine.on_bar(bar)
        (saved,) = journal.open_positions()
        assert saved.exit_at == at("14:30") and saved.target == math.inf


def test_unknown_strategy_name_is_an_error(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text('[strategy]\nname = "nope"\n')
    with pytest.raises(ValueError, match="strategy"):
        load_settings(path)


def test_strategy_name_must_be_a_string(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text("[strategy]\nname = 3\n")
    with pytest.raises(ValueError, match="expected str"):
        load_settings(path)


def test_active_config_follows_the_strategy_name():
    settings = Settings()
    assert settings.active_config is settings.orb
    changed = settings.with_active_config(replace(settings.orb, range_minutes=5))
    assert changed.orb.range_minutes == 5


def test_strategy_sees_bars_after_the_eod_flatten_but_its_signals_are_dropped():
    strategy = Scripted(timed_signal(at("15:58")), at("15:57"))
    engine, _ = run(strategy, flat_day())
    assert len(strategy.seen) == len(minutes("09:30", "16:00"))  # incl. 15:55-15:59: e.g. the prior close
    assert engine.trades == [] and engine.rejections == {}


def test_set_overrides_any_section_with_the_toml_checks():
    settings = apply_overrides(Settings(), [
        "strategy.name=spy_momentum", "strategy.spy_momentum.require_positive_morning=false",
        "risk.flatten_at=15:59", "risk.max_open_positions=5", "paper.slippage_bps=0",
    ])
    assert settings.strategy == "spy_momentum" and settings.spy_momentum.require_positive_morning is False
    assert settings.risk.flatten_at == time(15, 59) and settings.risk.max_open_positions == 5
    assert settings.paper.slippage_bps == 0.0


@pytest.mark.parametrize("spec", [
    "risk.max_open_positions=5x", "risk.nope=1", "strategy.nope.x=1", "riskmax=1", "strategy.name=nope", "risk.max_open_positions",
])
def test_bad_set_is_an_error(spec):
    with pytest.raises(ValueError):
        apply_overrides(Settings(), [spec])
