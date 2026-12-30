from __future__ import annotations

from dataclasses import fields
from datetime import date

import pytest

from daytrader.config import Settings, load_settings
from daytrader.runner import run_backtest
from daytrader.strategies import STRATEGIES, SpyLastHalfHour, SpyMomentumConfig

from helpers import at, make_bar, minutes

FRIDAY, MONDAY, TUESDAY = date(2026, 1, 2), date(2026, 1, 5), date(2026, 1, 6)
BLACK_FRIDAY = date(2026, 11, 27)  # 13:00 close


def session(day, prices=None, *, end="16:00", skip=()):
    """Flat SPY bars at 100 except ``prices`` {hh:mm: close}."""
    prices = prices or {}
    return [
        make_bar(m, prices.get(m, 100), max(100, prices.get(m, 100)), min(100, prices.get(m, 100)),
                 prices.get(m, 100), symbol="SPY", day=day)
        for m in minutes("09:30", end) if m not in skip
    ]


def signals(strategy, bars):
    out = []
    for bar in bars:
        out += [(bar.end, s) for s in strategy.on_minute([bar])]
    return out


def test_buys_at_1530_when_the_morning_is_up():
    bars = session(FRIDAY, {"15:59": 100}) + session(MONDAY, {"09:59": 100.5})
    ((decided, signal),) = signals(SpyLastHalfHour(), bars)
    assert decided == at("15:30", MONDAY)  # close of the 15:29 bar: fills at the 15:30 open
    assert signal.exit_at == at("15:55", MONDAY) and signal.size_pct == 25.0
    assert signal.reason == "morning +0.50%"
    assert signal.stop == pytest.approx(98.0)


def test_morning_return_uses_the_0959_close_over_the_prior_final_minute_close():
    bars = session(FRIDAY, {"15:58": 90, "15:59": 101}) + session(MONDAY, {"09:58": 200, "09:59": 100.0})
    assert signals(SpyLastHalfHour(), bars) == []  # 100/101 - 1 < 0: the 15:58 and 09:58 bars don't count


def test_flat_morning_is_not_positive():
    assert signals(SpyLastHalfHour(), session(FRIDAY) + session(MONDAY)) == []


def test_benchmark_buys_every_eligible_day_regardless_of_the_morning():
    bars = session(FRIDAY) + session(MONDAY, {"09:59": 99}) + session(TUESDAY, {"09:59": 101})
    benchmark = SpyLastHalfHour(SpyMomentumConfig(require_positive_morning=False))
    assert [d for d, _ in signals(benchmark, bars)] == [at("15:30", MONDAY), at("15:30", TUESDAY)]
    # FRIDAY has no prior close in the data: not eligible for the rule OR the benchmark


def test_missing_prior_final_minute_skips_the_day():
    bars = session(FRIDAY, skip=["15:59"]) + session(MONDAY, {"09:59": 101})
    assert signals(SpyLastHalfHour(), bars) == []


def test_missing_0959_bar_skips_the_day():
    bars = session(FRIDAY) + session(MONDAY, {"10:00": 101}, skip=["09:59"])
    assert signals(SpyLastHalfHour(), bars) == []


def test_a_whole_missing_session_is_not_a_prior_close():
    bars = session(date(2025, 12, 31)) + session(MONDAY, {"09:59": 101})  # FRIDAY Jan 2 absent
    assert signals(SpyLastHalfHour(), bars) == []


def test_early_close_days_are_skipped_but_their_close_is_the_next_prior_close():
    bars = session(BLACK_FRIDAY, end="13:00") + session(date(2026, 11, 30), {"09:59": 101})
    benchmark = SpyLastHalfHour(SpyMomentumConfig(require_positive_morning=False))
    ((decided, _),) = signals(benchmark, session(date(2026, 11, 25)) + bars)
    assert decided == at("15:30", date(2026, 11, 30))  # Black Friday itself: no entry


def test_missing_1529_bar_skips_the_day():
    bars = session(FRIDAY) + session(MONDAY, {"09:59": 101}, skip=["15:29"])
    assert signals(SpyLastHalfHour(), bars) == []  # no late entry at 15:31


def test_never_buys_after_its_own_exit(tmp_path):
    """Review finding 3: with 15:29-15:38 missing it used to decide at 15:40 and, with
    exit_at 15:35, buy at 15:40 and sell at 15:41."""
    path = tmp_path / "s.toml"
    path.write_text('[risk]\nenforce_pdt = false\n[strategy]\nname = "spy_momentum"\n[strategy.spy_momentum]\nexit_at = "15:35"\n')
    gap = [f"15:{m:02d}" for m in range(29, 39)]
    bars = session(FRIDAY) + session(MONDAY, {"09:59": 101}, skip=gap)
    assert run_backtest(load_settings(path), bars).trades == ()


def test_other_symbols_are_ignored():
    strategy = SpyLastHalfHour()
    assert strategy.on_minute([make_bar("15:29", 100, 101, 99, 100, symbol="QQQ")]) == []


def test_exit_must_be_after_entry_and_before_the_close():
    with pytest.raises(ValueError, match="exit_at"):
        SpyMomentumConfig(exit_at=at("15:30").time())


def test_end_to_end_fill_and_timed_exit_through_the_engine(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text('[risk]\nenforce_pdt = false\n[strategy]\nname = "spy_momentum"\n')
    bars = session(FRIDAY) + session(MONDAY, {"09:59": 101, "15:30": 100.1, "15:55": 103})
    result = run_backtest(load_settings(path), bars)
    (trade,) = result.trades
    assert (trade.opened_at, trade.closed_at, trade.exit_reason) == (at("15:30", MONDAY), at("15:55", MONDAY), "time_exit")
    assert trade.entry_price == pytest.approx(100.1 * 1.0002)  # market-ish fill at the open, plus slippage
    assert trade.qty == 62  # 25% of 25,000 at the 100.20 entry limit (signal 100, stop 98, 0.1R)


def test_every_registered_strategy_has_a_settings_field_of_its_config_type():
    settings = {f.name: f for f in fields(Settings)}
    for name, spec in STRATEGIES.items():
        assert isinstance(getattr(Settings(), name), spec.config), name
        assert name in settings
