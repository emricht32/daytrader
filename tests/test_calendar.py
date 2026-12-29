"""NYSE calendar: holidays (with weekend observance), Good Friday, early closes, one-off closures."""

from datetime import date, time, timedelta

import pytest

import daytrader.market as market

xfail = pytest.mark.xfail(strict=True, reason="NYSE calendar not implemented yet")


HOLIDAYS_2025 = [
    date(2025, 1, 1), date(2025, 1, 9),  # 01-09: national day of mourning (President Carter)
    date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18), date(2025, 5, 26), date(2025, 6, 19),
    date(2025, 7, 4), date(2025, 9, 1), date(2025, 11, 27), date(2025, 12, 25),
]
HOLIDAYS_2026 = [
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
    date(2026, 6, 19), date(2026, 7, 3),  # July 4 is a Saturday: observed Friday
    date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
]


def trading_days(year: int) -> list[date]:
    day, end, days = date(year, 1, 1), date(year + 1, 1, 1), []
    while day < end:
        if market.is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return days


@xfail
@pytest.mark.parametrize("year, holidays, count", [(2025, HOLIDAYS_2025, 250), (2026, HOLIDAYS_2026, 251)])
def test_full_year_matches_the_published_nyse_calendar(year, holidays, count):
    days = trading_days(year)
    assert len(days) == count
    weekdays = [date(year, 1, 1) + timedelta(n) for n in range(366) if (date(year, 1, 1) + timedelta(n)).year == year]
    assert sorted(d for d in weekdays if d.weekday() < 5 and d not in days) == holidays


@xfail
@pytest.mark.parametrize(
    "closed, open_",
    [
        pytest.param(date(2027, 6, 18), date(2027, 6, 21), id="juneteenth-saturday-observed-friday"),
        pytest.param(date(2027, 7, 5), date(2027, 7, 2), id="july4-sunday-observed-monday"),
        pytest.param(date(2027, 12, 24), date(2027, 12, 23), id="christmas-saturday-observed-friday"),
        pytest.param(date(2022, 6, 20), date(2022, 6, 17), id="juneteenth-sunday-observed-monday"),
        pytest.param(date(2026, 4, 3), date(2026, 4, 2), id="good-friday-2026"),
    ],
)
def test_weekend_holidays_are_observed_on_the_nearest_weekday(closed, open_):
    assert not market.is_trading_day(closed) and market.is_trading_day(open_)


@xfail
def test_new_year_on_a_saturday_is_not_observed_on_the_previous_friday():
    assert market.is_trading_day(date(2021, 12, 31))  # NYSE rule: no observance in the old year
    assert market.is_trading_day(date(2027, 12, 31))


@xfail
def test_juneteenth_is_a_holiday_only_from_2022():
    assert market.is_trading_day(date(2021, 6, 18))


@xfail
@pytest.mark.parametrize(
    "day, close",
    [
        (date(2025, 7, 3), time(13, 0)),
        (date(2025, 11, 28), time(13, 0)),
        (date(2025, 12, 24), time(13, 0)),
        (date(2026, 11, 27), time(13, 0)),
        (date(2026, 12, 24), time(13, 0)),
        (date(2026, 7, 2), time(16, 0)),  # July 3 is the observed holiday: no early close
        (date(2026, 1, 5), time(16, 0)),
    ],
)
def test_early_closes(day, close):
    assert market.session_close(day) == close


@xfail
def test_business_days_back_skips_holidays():
    # Tue 2026-01-20, the day after MLK: 4 business days back skips Mon 01-19.
    assert market.business_days_back(date(2026, 1, 20), 4) == date(2026, 1, 13)
