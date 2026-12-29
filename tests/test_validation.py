"""B5 (config types and ranges) and R3 (bad prices) from HANDOFF_RESPONSE.md."""

import json
import math
from datetime import datetime

import pytest

from daytrader.brokers import PaperConfig
from daytrader.config import load_settings
from daytrader.feeds import load_csv
from daytrader.feeds.alpaca import parse_stream_message
from daytrader.market import ET
from daytrader.models import AccountSnapshot, Bar, Side, Signal
from daytrader.risk import RiskConfig, RiskManager
from daytrader.strategies.orb import OrbConfig

from helpers import MONDAY, at


def settings_from(tmp_path, body):
    path = tmp_path / "c.toml"
    path.write_text(body)
    return load_settings(path)


# -- B5: wrong TOML types must never be accepted ----------------------------------------


@pytest.mark.parametrize(
    ("body", "key"),
    [
        ('[risk]\nallow_short = "false"\n', "allow_short"),  # truthy string: would ENABLE shorting
        ('[risk]\nexcluded_symbols = "AAPL"\n', "excluded_symbols"),  # would exclude A, P, L
        ('[risk]\nexcluded_symbols = ["AAPL", 1]\n', "excluded_symbols"),
        ('[risk]\nmax_open_positions = 2.5\n', "max_open_positions"),
        ('[risk]\nmax_open_positions = true\n', "max_open_positions"),
        ('[risk]\nrisk_per_trade_pct = "0.5"\n', "risk_per_trade_pct"),
        ('[risk]\nflatten_at = 1555\n', "flatten_at"),
        ('[paper]\nslippage_bps = false\n', "slippage_bps"),
    ],
)
def test_wrong_types_are_rejected_with_the_key(tmp_path, body, key):
    with pytest.raises(ValueError, match=key):
        settings_from(tmp_path, body)


def test_correct_types_still_load(tmp_path):
    risk = settings_from(tmp_path, '[risk]\nallow_short = false\nexcluded_symbols = ["aapl"]\nmax_daily_loss_pct = 3\n').risk
    assert risk.allow_short is False
    assert risk.excluded_symbols == {"AAPL"}
    assert risk.max_daily_loss_pct == 3.0 and isinstance(risk.max_daily_loss_pct, float)


# -- B5: out-of-range values must never be accepted ------------------------------------


@pytest.mark.parametrize(
    ("make", "key"),
    [
        (lambda: RiskConfig(risk_per_trade_pct=0), "risk_per_trade_pct"),
        (lambda: RiskConfig(risk_per_trade_pct=101), "risk_per_trade_pct"),
        (lambda: RiskConfig(max_position_pct=-5), "max_position_pct"),
        (lambda: RiskConfig(max_daily_loss_pct=0), "max_daily_loss_pct"),
        (lambda: RiskConfig(max_daily_loss_pct=100), "max_daily_loss_pct"),
        (lambda: RiskConfig(max_open_positions=0), "max_open_positions"),
        (lambda: RiskConfig(max_trades_per_day=0), "max_trades_per_day"),
        (lambda: RiskConfig(no_entry_first_minutes=-1), "no_entry_first_minutes"),
        (lambda: RiskConfig(pdt_max_day_trades=-1), "pdt_max_day_trades"),
        (lambda: RiskConfig(risk_per_trade_pct=math.nan), "risk_per_trade_pct"),
        (lambda: PaperConfig(starting_cash=0), "starting_cash"),
        (lambda: PaperConfig(slippage_bps=-1), "slippage_bps"),
        (lambda: PaperConfig(commission_per_share=-0.01), "commission_per_share"),
        (lambda: OrbConfig(range_minutes=0), "range_minutes"),
        (lambda: OrbConfig(reward_risk=0), "reward_risk"),
        (lambda: OrbConfig(min_range_pct=2, max_range_pct=1), "min_range_pct"),
    ],
)
def test_out_of_range_values_are_rejected(make, key):
    with pytest.raises(ValueError, match=key):
        make()


def test_range_errors_surface_through_toml(tmp_path):
    with pytest.raises(ValueError, match="max_daily_loss_pct"):
        settings_from(tmp_path, "[risk]\nmax_daily_loss_pct = -2\n")


# -- R3: nonfinite or inconsistent prices are rejected at ingestion --------------------

TS = datetime(2026, 1, 5, 10, 0, tzinfo=ET)


@pytest.mark.parametrize(
    "ohlc",
    [
        (100, 101, 99, math.nan),
        (100, math.inf, 99, 100),
        (100, 99.5, 99, 100),  # high below open
        (100, 101, 100.5, 100),  # low above close
        (0, 0, 0, 0),
        (-1, 1, -2, 0),
    ],
)
def test_bad_bars_are_rejected(ohlc):
    with pytest.raises(ValueError, match="TEST"):
        Bar("TEST", TS, *ohlc)


def test_negative_volume_rejected():
    with pytest.raises(ValueError, match="volume"):
        Bar("TEST", TS, 100, 101, 99, 100, -5)


def test_csv_error_names_the_line(tmp_path):
    path = tmp_path / "bars.csv"
    path.write_text(
        "timestamp,symbol,open,high,low,close\n"
        "2026-01-05T10:00:00,TEST,100,101,99,100\n"
        "2026-01-05T10:01:00,TEST,100,101,99,nan\n"
    )
    with pytest.raises(ValueError, match=r"bars\.csv:3"):
        load_csv(path)


def test_stream_skips_bad_bars_instead_of_crashing():
    good = {"T": "b", "S": "AAPL", "t": "2026-01-05T15:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}
    bad = {**good, "S": "MSFT", "h": 0.5}  # high below open
    assert [bar.symbol for bar in parse_stream_message(json.dumps([bad, good]))] == ["AAPL"]


def test_nonfinite_equity_halts_and_blocks_entries():
    risk = RiskManager(RiskConfig(enforce_pdt=False))
    risk.start_day(MONDAY, 25_000)
    assert risk.update_equity(math.nan) is True
    signal = Signal("TEST", Side.LONG, entry=100, stop=99, target=102)
    assert not risk.evaluate(signal, AccountSnapshot(math.nan, frozenset()), at("10:00")).approved
