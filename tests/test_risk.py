from dataclasses import replace
from datetime import date, timedelta

import pytest

from daytrader.models import AccountSnapshot, Side, Signal
from daytrader.risk import RiskConfig, RiskManager

from helpers import MONDAY, at

LONG = Signal("AAPL", Side.LONG, entry=100.0, stop=99.5, target=101.0)
NO_PDT = RiskConfig(enforce_pdt=False)


def account(equity: float = 25_000, *symbols: str) -> AccountSnapshot:
    return AccountSnapshot(equity, frozenset(symbols))


def manager(config: RiskConfig = NO_PDT, equity: float = 25_000, day: date = MONDAY) -> RiskManager:
    risk = RiskManager(config)
    risk.start_day(day, equity)
    return risk


def test_size_is_capped_by_notional():
    # risk: 125 / 0.5 = 250 shares; notional cap: 6250 / 100 = 62 shares
    assert manager().evaluate(LONG, account(), at("10:00")).qty == 62


def test_size_is_capped_by_risk():
    config = replace(NO_PDT, max_position_pct=100)
    # 0.5% of 25,000 = 125 at risk; sized from the entry limit (0.1 R worse): 125 / 0.55 = 227.3
    assert manager(config).evaluate(LONG, account(), at("10:00")).qty == 227


def test_tiny_account_rounds_to_zero():
    decision = manager(equity=50).evaluate(LONG, account(50), at("10:00"))
    assert (decision.approved, decision.reason) == (False, "size rounds to 0 shares")


@pytest.mark.parametrize(
    ("hhmm", "approved"),
    [("09:30", False), ("09:34", False), ("09:35", True), ("15:44", True), ("15:45", False), ("15:56", False), ("08:00", False)],
)
def test_entry_window(hhmm, approved):
    assert manager().evaluate(LONG, account(), at(hhmm)).approved is approved


def test_daily_loss_halts_trading():
    risk = manager()
    assert risk.update_equity(24_600) is False
    assert risk.update_equity(24_500) is True  # -2%
    assert risk.update_equity(24_000) is False  # only trips once
    assert risk.evaluate(LONG, account(24_000), at("10:00")).reason == "halted: daily loss limit"
    risk.start_day(date(2026, 1, 6), 24_000)
    assert risk.evaluate(LONG, account(24_000), at("10:00", date(2026, 1, 6))).approved


@pytest.mark.parametrize(
    ("signal", "acct", "reason"),
    [
        (replace(LONG, symbol="WMT"), account(), "excluded symbol"),
        (Signal("AAPL", Side.SHORT, entry=100, stop=100.5, target=99), account(), "shorting disabled"),
        (LONG, account(25_000, "AAPL"), "already in symbol"),
        (LONG, account(25_000, "MSFT", "NVDA"), "max open positions"),
    ],
)
def test_rejections(signal, acct, reason):
    assert manager().evaluate(signal, acct, at("10:00")).reason == reason


def test_max_trades_per_day():
    risk = manager(replace(NO_PDT, max_trades_per_day=2))
    risk.record_entry(MONDAY)
    risk.record_entry(MONDAY)
    assert risk.evaluate(LONG, account(), at("10:00")).reason == "max trades per day"


def test_restored_entries_count_toward_limits():
    risk = RiskManager(RiskConfig(max_trades_per_day=1))
    risk.restore_entries([MONDAY])
    risk.start_day(MONDAY, 20_000)
    assert risk.evaluate(LONG, account(20_000), at("10:00")).reason == "max trades per day"


def test_pdt_blocks_fourth_day_trade_under_25k():
    risk = manager(RiskConfig(), equity=20_000)
    for day in (date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)):
        risk.start_day(day, 20_000)
        risk.record_entry(day)
    risk.start_day(date(2026, 1, 8), 20_000)
    assert risk.evaluate(LONG, account(20_000), at("10:00", date(2026, 1, 8))).reason == "PDT limit"
    assert risk.evaluate(LONG, account(30_000), at("10:00", date(2026, 1, 8))).approved  # >= 25k: no PDT


def test_pdt_window_rolls_after_five_business_days():
    risk = manager(RiskConfig(), equity=20_000)
    for _ in range(3):
        risk.record_entry(MONDAY)
    risk.start_day(date(2026, 1, 9), 20_000)  # Friday: Monday still in window
    assert risk.evaluate(LONG, account(20_000), at("10:00", date(2026, 1, 9))).reason == "PDT limit"
    risk.start_day(date(2026, 1, 12), 20_000)  # next Monday: window is Tue..Mon
    assert risk.evaluate(LONG, account(20_000), at("10:00", date(2026, 1, 12))).approved


def test_a_signal_whose_scheduled_exit_has_passed_is_rejected():
    late = replace(LONG, exit_at=at("15:35"))
    assert manager().evaluate(late, account(), at("15:35")).reason == "scheduled exit already passed"
    assert manager().evaluate(late, account(), at("15:34")).approved


def test_a_sub_minute_scheduled_exit_is_refused():
    """Recheck (F3): minute bars have no intrabar timing to fill a 15:35:30 exit at."""
    with pytest.raises(ValueError, match="whole minute"):
        replace(LONG, exit_at=at("15:35") + timedelta(seconds=30))


def test_an_entry_can_never_fill_at_or_after_its_own_exit():
    risk = manager(replace(NO_PDT, entry_ttl_minutes=5))
    assert risk.entry_expiry(at("15:30")) == at("15:35")
    assert risk.entry_expiry(at("15:30"), exit_at=at("15:31")) == at("15:31")  # only the 15:30 bar may fill it
