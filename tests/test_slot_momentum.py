"""Strategy 3: same-time-of-day momentum, 14:00-14:30."""

from __future__ import annotations

from datetime import date, time, timedelta
from pathlib import Path

import pytest

from daytrader.config import apply_overrides, load_settings
from daytrader.market import business_days_back, et, full_sessions_back, is_full_session, is_trading_day
from daytrader.models import Bar
from daytrader.runner import run_backtest
from daytrader.strategies import SlotMomentum, SlotMomentumConfig
from daytrader.strategies.universe import SessionSeries

CONFIG = Path(__file__).parents[1] / "configs" / "slot_momentum.toml"


def trading_days(start: date, end: date) -> list[date]:
    return [start + timedelta(n) for n in range((end - start).days + 1) if is_trading_day(start + timedelta(n))]


JAN = trading_days(date(2026, 1, 2), date(2026, 1, 30))  # exactly the 20 sessions before Feb 2
FEB = trading_days(date(2026, 2, 2), date(2026, 2, 27))
FEB2, FEB3, MAR2 = FEB[0], FEB[1], date(2026, 3, 2)
RETURNS = {"SPY": 0.001, "AAA": 0.005, "BBB": 0.002, "CCC": -0.001}  # residuals +0.4%, +0.1%, -0.2%


def bar(symbol, day, hhmm, price, volume=1_000, *, open_=None):
    hour, minute = map(int, hhmm.split(":"))
    o = price if open_ is None else open_
    return Bar(symbol, et(day, time(hour, minute)), o, max(o, price), min(o, price), price, volume)


def day_bars(symbol, day, ret=0.0, *, price=100.0, volume=1_000, skip=()):
    """Bars at 13:59 and 14:00 at ``price``, then 14:29 and 14:30 at ``price`` x (1 + ret):
    the slot return is ``ret``."""
    end = price * (1 + ret)
    closes = {"13:59": price, "14:00": price, "14:29": end, "14:30": end}
    return [bar(symbol, day, m, close, volume) for m, close in closes.items() if m not in skip]


def history(returns, days=JAN, volumes=None, gaps=()):
    """``gaps``: (symbol, day) pairs whose 14:29 bar is missing (no slot observation)."""
    volumes = volumes or {}
    return [
        b for day in days for symbol, ret in returns.items()
        for b in day_bars(symbol, day, ret, volume=volumes.get(symbol, 1_000), skip=("14:29",) if (symbol, day) in gaps else ())
    ]


def signals(strategy, bars):
    by_minute: dict = {}
    for b in sorted(bars, key=lambda b: (b.ts, b.symbol)):
        by_minute.setdefault(b.ts, []).append(b)
    return [(minute, s) for minute, group in by_minute.items() for s in strategy.on_minute(group)]


def traded(strategy, bars):
    return [s.symbol for _, s in signals(strategy, bars)]


# -- the rule --------------------------------------------------------------------------


def test_buys_the_positive_scores_at_1400_with_equal_dollars_and_a_1430_exit():
    picks = signals(SlotMomentum(), history(RETURNS) + history(RETURNS, days=[FEB2]))
    assert [(minute, s.symbol) for minute, s in picks] == [(et(FEB2, time(13, 59)), "AAA"), (et(FEB2, time(13, 59)), "BBB")]
    # decided on the 13:59 close (at 14:00): fills at the 14:00 open. CCC's score is negative.
    aaa = picks[0][1]
    assert aaa.size_pct == 20.0  # 1/5 of equity each: 3 unused slots stay in cash
    assert aaa.exit_at == et(FEB2, time(14, 30)) and aaa.stop == pytest.approx(98.0)
    assert aaa.reason == "slot score +0.400% vs SPY"


def test_top_n_keeps_the_highest_scores_in_score_order():
    returns = {"SPY": 0.0} | {f"S{n}": n / 1000 for n in range(1, 8)}
    assert traded(SlotMomentum(), history(returns) + history(returns, days=[FEB2])) == ["S7", "S6", "S5", "S4", "S3"]


def test_scores_are_relative_to_the_market():
    returns = {"SPY": 0.01, "AAA": 0.005, "BBB": 0.005}  # up every day, but less than the market
    assert traded(SlotMomentum(), history(returns) + history(returns, days=[FEB2])) == []


@pytest.mark.parametrize(("gap", "expected"), [("AAA", ["BBB"]), ("SPY", [])])
def test_all_20_observations_are_required(gap, expected):
    bars = history(RETURNS, gaps={(gap, JAN[7])}) + history(RETURNS, days=[FEB2])
    assert traded(SlotMomentum(), bars) == expected


def test_an_early_close_is_skipped_not_a_gap():
    """Black Friday (13:00 close) has no 14:00 slot. The 20 full sessions before Dec 1 reach
    back past it to Oct 30; with plain trading-day counting it would break every score."""
    days = trading_days(date(2026, 10, 30), date(2026, 11, 30))
    black_friday = date(2026, 11, 27)
    returns = {"SPY": 0.0, "AAA": 0.003}
    bars = history(returns, days=[d for d in days if d != black_friday])
    bars += [bar(symbol, black_friday, "12:59", 100.0) for symbol in returns]  # traded, but no slot
    assert traded(SlotMomentum(), bars + history(returns, days=[date(2026, 12, 1)])) == ["AAA"]


def test_no_trade_on_an_early_close_day():
    strategy = SlotMomentum()
    signals(strategy, history(RETURNS) + history(RETURNS, days=[FEB2]))
    assert strategy.on_minute([bar("AAA", date(2026, 11, 27), "12:59", 100.0)]) == []


# -- universe --------------------------------------------------------------------------


def test_universe_is_frozen_for_the_month_and_reselected_on_the_next_first_session():
    returns = {"SPY": 0.0, "AAA": 0.001, "BBB": 0.002}
    strategy = SlotMomentum(SlotMomentumConfig(universe_size=1, top_n=1))
    jan = history(returns, volumes={"SPY": 9_000, "AAA": 2_000, "BBB": 1_000})
    feb = history(returns, days=FEB, volumes={"SPY": 9_000, "AAA": 1_000, "BBB": 2_000})
    february = traded(strategy, jan + feb)
    assert february == ["AAA"] * len(FEB)  # every February day, though BBB has led on volume since Feb 2
    assert strategy.universe == {"AAA"}
    assert traded(strategy, history(returns, days=[MAR2])) == ["BBB"]
    assert strategy.universe == {"BBB"}


def test_after_hours_volume_does_not_buy_a_universe_seat():
    """Review F5: identical regular sessions, plus after-hours BBB volume, moved the pick."""
    returns = {"SPY": 0.0, "AAA": 0.001, "BBB": 0.002}
    jan = history(returns, volumes={"SPY": 9_000, "AAA": 2_000, "BBB": 1_000})
    jan += [bar("BBB", day, "17:00", 100.0, 1_000_000) for day in JAN]
    strategy = SlotMomentum(SlotMomentumConfig(universe_size=1, top_n=1))
    signals(strategy, jan + history(returns, days=[FEB2]))
    assert strategy.universe == {"AAA"}


def test_a_premarket_bar_on_the_freeze_day_changes_nothing():
    """Recheck 2: one 09:29 SPY bar on February's first session froze an EMPTY universe,
    because the freeze ran before January's last session was finalized."""
    returns = {"SPY": 0.0, "AAA": 0.001}

    def universe(extra):
        strategy = SlotMomentum(SlotMomentumConfig(universe_size=1, top_n=1))
        signals(strategy, history(returns) + extra + history(returns, days=[FEB2]))
        return strategy.universe

    assert universe([bar("SPY", FEB2, "09:29", 100.0)]) == universe([]) == {"AAA"}


def test_a_symbol_that_never_trades_is_never_a_member():
    """Review F5: zero-volume histories could win a seat by ticker order."""
    returns = {"SPY": 0.0, "AAA": 0.001}
    strategy = SlotMomentum(SlotMomentumConfig(universe_size=2, top_n=1))
    silent = history({"ZZZ": 0.001, "000": 0.001}, volumes={"ZZZ": 0, "000": 0})
    signals(strategy, history(returns) + silent + history(returns, days=[FEB2]))
    assert strategy.universe == {"AAA"}  # not "000", which sorts first among the zero-volume ties


def test_a_month_whose_first_session_is_missing_has_no_universe():
    strategy = SlotMomentum()
    assert traded(strategy, history(RETURNS) + history(RETURNS, days=[FEB3])) == []  # FEB2 absent
    assert strategy.universe == frozenset()


def test_the_market_and_excluded_symbols_are_never_ranked_or_traded():
    returns = {"SPY": 0.0, "WMT": 0.01, "AAA": 0.001}
    volumes = {"SPY": 9_000, "WMT": 5_000, "AAA": 1_000}
    strategy = SlotMomentum(SlotMomentumConfig(universe_size=1, top_n=1), excluded=frozenset({"WMT"}))
    assert traded(strategy, history(returns, volumes=volumes) + history(returns, days=[FEB2])) == ["AAA"]
    assert strategy.universe == {"AAA"}


# -- benchmark -------------------------------------------------------------------------


def test_benchmark_buys_every_eligible_stock_with_equal_dollars():
    returns = RETURNS | {"DDD": 0.004}
    bars = history(returns, gaps={("DDD", JAN[3])}) + history(returns, days=[FEB2])
    picks = signals(SlotMomentum(SlotMomentumConfig(benchmark=True)), bars)
    assert sorted(s.symbol for _, s in picks) == ["AAA", "BBB", "CCC"]  # DDD: no full score; SPY: the market
    assert [s.size_pct for _, s in picks] == pytest.approx([100 / 3] * 3)  # split over the 3, not 4 or 5


# -- through the engine ----------------------------------------------------------------


def test_end_to_end_with_the_research_config():
    settings = load_settings(CONFIG)
    today = [b for b in history(RETURNS, days=[FEB2]) if b.symbol != "AAA"] + [
        bar("AAA", FEB2, "13:59", 100.0), bar("AAA", FEB2, "14:00", 100.0, open_=100.1),
        bar("AAA", FEB2, "14:29", 101.0), bar("AAA", FEB2, "14:30", 101.0, open_=101.0),
    ]
    bars = sorted(history(RETURNS) + today, key=lambda b: (b.ts, b.symbol))
    trades = {t.symbol: t for t in run_backtest(settings, bars).trades}
    assert set(trades) == {"AAA", "BBB"}
    aaa = trades["AAA"]
    assert (aaa.opened_at, aaa.closed_at, aaa.exit_reason) == (et(FEB2, time(14)), et(FEB2, time(14, 30)), "time_exit")
    assert aaa.entry_price == pytest.approx(100.1 * 1.0002)  # the 14:00 open plus slippage
    assert aaa.qty == 1996  # 20% of $1M at the 100.20 entry limit (signal 100, stop 98, 0.1 R)

    benchmark = run_backtest(apply_overrides(settings, ["strategy.slot_momentum.benchmark=true"]), bars)
    assert sorted(t.symbol for t in benchmark.trades) == ["AAA", "BBB", "CCC"]
    # 100/3 % each, capped at max_position_pct 20%. With ~100 eligible names (1% each) the
    # cap never binds; it does here, with only 3.
    assert {t.qty for t in benchmark.trades} == {1996}


# -- config and calendar ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [({"top_n": 6, "universe_size": 5}, "top_n"), ({"market_symbol": "spy"}, "market_symbol"), ({"stop_pct": 0}, "stop_pct")],
)
def test_bad_settings_are_errors(kwargs, message):
    with pytest.raises(ValueError, match=message):
        SlotMomentumConfig(**kwargs)


def test_full_sessions_skip_early_closes():
    dec1, black_friday = date(2026, 12, 1), date(2026, 11, 27)
    assert not is_full_session(black_friday) and is_full_session(dec1)
    assert business_days_back(dec1, 2) == black_friday
    assert full_sessions_back(dec1, 2) == date(2026, 11, 25)  # Nov 26 is Thanksgiving

    full, plain = SessionSeries(2, full_sessions_only=True), SessionSeries(2)
    with pytest.raises(ValueError, match="not a full session"):
        full.add("AAA", black_friday, 0.0)
    for series in (full, plain):
        series.add("AAA", date(2026, 11, 25), 0.1)
        series.add("AAA", date(2026, 11, 30), 0.2)
    assert full.window("AAA", dec1) == [0.1, 0.2]
    assert plain.window("AAA", dec1) is None  # counting trading days, Black Friday is a gap
