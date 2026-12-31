"""Point-in-time universe: which assets count as stocks, the ever-liquid pre-filter, the
resumable batched build, momentum's month-end top N, and the daily CLI's checks."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

import pytest

from daytrader.cli import main
from daytrader.daily import History, Momentum, MomentumConfig, month_end, simulate
from daytrader.daily import universe as universe_module
from daytrader.daily.universe import build_universe, ever_liquid, stock_assets
from daytrader.feeds import alpaca, iter_csv, load_csv, save_csv

from test_daily import Fixed, bar, sessions

DAYS = sessions(date(2025, 1, 2), 300)


# -- which assets are stocks ---------------------------------------------------------------


def asset(symbol, name, exchange="NASDAQ", status="active"):
    return {"symbol": symbol, "name": name, "exchange": exchange, "status": status}


def test_funds_and_odd_securities_are_out_and_fallen_stocks_stay_in():
    decisions = {d.symbol: d for d in stock_assets([
        asset("AAPL", "Apple Inc."),
        asset("BRK.B", "Berkshire Hathaway Inc. Class B", "NYSE"),
        asset("NTRS", "Northern Trust Corporation"),  # "Trust" alone is not a fund
        asset("IVZ", "Invesco Ltd.", "NYSE"),  # the manager, not its QQQ
        asset("BBBY", "Bed Bath & Beyond Inc.", "OTC", "inactive"),  # fell to OTC, then delisted: the point
        asset("QQQ", "Invesco QQQ Trust, Series 1"),
        asset("IWM", "iShares Russell 2000 ETF", "ARCA"),
        asset("SOXL", "Direxion Daily Semiconductor Bull 3X Shares", "ARCA"),
        asset("NVDL", "GraniteShares 2x Long NVDA Daily ETF"),
        asset("VXX", "iPath Series B S&P 500 VIX Short-Term Futures ETN", "BATS"),
        asset("USO", "United States Oil Fund", "NYSE"),
        asset("ABCDW", "ABC Acquisition Corp Warrants"),
        asset("ABC.U", "ABC Acquisition Corp Units", "NYSE"),
        asset("SPY", "SPDR S&P 500 ETF Trust", "ARCA"),  # kept anyway: the trend strategy's symbol
    ])}
    kept = {s for s, d in decisions.items() if d.kept}
    assert kept == {"AAPL", "BRK.B", "NTRS", "IVZ", "BBBY", "SPY"}
    assert decisions["IWM"].reason == "exchange ARCA" and decisions["ABC.U"].reason == "symbol"
    assert decisions["USO"].reason == "name: Fund"


def test_a_reused_ticker_is_decided_by_its_active_listing():
    (d,) = stock_assets([asset("META", "Meta Platforms, Inc."), asset("META", "Metabolix ETF", status="inactive")])
    assert d.kept and d.status == "active" and d.listings == 2


def test_a_delisted_stock_is_kept_when_an_etf_reuses_its_ticker():
    """Audit: the active ETF won the dedup and the old common stock's history vanished."""
    (d,) = stock_assets([asset("ABCD", "ABCD Leveraged ETF", status="active"), asset("ABCD", "ABCD Corp", status="inactive")])
    assert d.kept and (d.name, d.listings) == ("ABCD Corp", 2)


# -- the ever-liquid pre-filter --------------------------------------------------------------


def dollar_bars(symbol, dollars):
    """One bar a day at $10 with ``dollars`` of volume each day."""
    return [bar(symbol, day, 10.0, volume=d / 10) for day, d in zip(DAYS, dollars, strict=False)]


def test_ever_liquid_needs_a_63_session_median_at_the_threshold():
    assert ever_liquid(dollar_bars("A", [1e6] * 100 + [60e6] * 32 + [1e6] * 100), 50e6)  # 32 of 63: the median
    assert not ever_liquid(dollar_bars("A", [1e6] * 100 + [60e6] * 31 + [1e6] * 100), 50e6)
    assert not ever_liquid(dollar_bars("A", [1e6] * 200 + [1e12]), 50e6)  # one huge day is not liquidity
    assert not ever_liquid(dollar_bars("A", [60e6, 1e6, 1e6] * 100), 50e6)  # 100 big days, never 32 in 63
    assert not ever_liquid(dollar_bars("A", [60e6] * 62), 50e6)  # never a full window


# -- the batched, resumable build -------------------------------------------------------------


class FakeBars:
    """Daily bars per symbol; a symbol in ``bad`` sends one bad bar (reported, skipped)."""

    def __init__(self, data, *, bad=(), fail_on=None):
        self.data, self.bad, self.fail_on, self.calls = data, set(bad), fail_on, []

    def __call__(self, batch, on_bad_bar):
        self.calls.append(list(batch))
        if self.fail_on and self.fail_on in batch:
            raise alpaca.AlpacaError("Alpaca data API returned 500: boom")
        for symbol in self.bad & set(batch):
            on_bad_bar(symbol, ValueError("bad bar: vwap -1"))
        return sorted((b for s in batch for b in self.data.get(s, [])), key=lambda b: (b.ts, b.symbol))


def universe_data():
    return {
        "AAA": dollar_bars("AAA", [80e6] * 300),
        "BBB": dollar_bars("BBB", [1e6] * 200 + [90e6] * 100),  # liquid only late: kept
        "CCC": dollar_bars("CCC", [1e6] * 300),  # never: dropped
        "DDD": dollar_bars("DDD", [70e6] * 150),  # delisted half way: kept
        "SPY": dollar_bars("SPY", [1e6] * 300),  # always kept
    }


META = {"start": "2025-01-02", "end": "2026-03-02", "feed": "sip", "adjustment": "all"}


def test_the_build_keeps_ever_liquid_stocks_merged_in_day_order_and_resumes(tmp_path):
    out, data = tmp_path / "universe.csv", universe_data()
    symbols = ["AAA", "BBB", "CCC", "DDD", "SPY", "ZZZ"]
    with pytest.raises(alpaca.AlpacaError):
        build_universe(FakeBars(data, fail_on="DDD"), symbols, out, min_dollar_volume=50e6, meta=META, batch_size=2)
    resumed = FakeBars(data, bad={"AAA"})
    summary = build_universe(resumed, symbols, out, min_dollar_volume=50e6, meta=META, batch_size=2, progress=lambda _: None)
    assert resumed.calls == [["CCC", "DDD"], ["SPY", "ZZZ"]]  # the first batch was already done
    kept = [b for s in ("AAA", "BBB", "DDD", "SPY") for b in data[s]]
    assert list(iter_csv(out)) == sorted(kept, key=lambda b: (b.ts, b.symbol))
    assert (summary["symbols_requested"], summary["symbols_with_bars"], summary["symbols_kept"]) == (6, 5, 4)
    assert json.loads(out.with_suffix(".json").read_text())["min_dollar_volume"] == 50e6
    with pytest.raises(ValueError, match="different settings"):
        build_universe(FakeBars(data), symbols, out, min_dollar_volume=20e6, meta=META, batch_size=2)


def test_many_batch_files_merge_in_rounds(tmp_path, monkeypatch):
    monkeypatch.setattr(universe_module, "MAX_OPEN", 2)
    out, data = tmp_path / "universe.csv", universe_data()
    build_universe(FakeBars(data), list(data), out, min_dollar_volume=50e6, meta=META, batch_size=1, progress=lambda _: None)
    assert load_csv(out) == list(iter_csv(out))  # already in day order
    assert {b.symbol for b in iter_csv(out)} == {"AAA", "BBB", "DDD", "SPY"}
    assert not [p for p in tmp_path.glob(".*") if p.is_file()]  # staging and merge intermediates cleaned up


def doubled(b):
    return replace(b, open=b.open * 2, high=b.high * 2, low=b.low * 2, close=b.close * 2, vwap=b.vwap and b.vwap * 2)


def test_raw_closes_come_from_the_raw_fetch_and_the_manifest_checks_the_file(tmp_path):
    out, data = tmp_path / "universe.csv", universe_data()
    split = {s: [doubled(b) for b in bars] for s, bars in data.items()}  # as traded: a 2:1 split came later
    summary = build_universe(FakeBars(data), list(data), out, min_dollar_volume=50e6, meta=META,
                             fetch_raw=FakeBars(split), batch_size=2, progress=lambda _: None)
    assert summary["raw_close"] and {b.raw_close for b in iter_csv(out)} == {20.0}
    assert universe_module.load_meta(out)["bytes"] == out.stat().st_size
    with out.open("a") as f:
        f.write("AAA,truncated")  # an interrupted copy or a different file under the same name
    with pytest.raises(ValueError, match="manifest says"):
        universe_module.load_meta(out)


# -- momentum's point-in-time top N -----------------------------------------------------------


def test_a_stock_that_becomes_big_later_is_not_in_the_earlier_universe():
    data = universe_data()
    h, by_day = History(), {}
    for b in (b for bars in data.values() for b in bars):
        by_day.setdefault(b.ts.date(), {})[b.symbol] = b
    strategy = Momentum(MomentumConfig(universe_size=1, min_dollar_volume=0))
    seen = {}
    for day in DAYS:
        h.add(day, by_day[day])
        if month_end(day):
            seen[day] = strategy.universe(day, h)
    early = [u for d, u in seen.items() if d < DAYS[200]]
    late = [u for d, u in seen.items() if d > DAYS[200 + 63]]
    assert early[:3] == [[], [], []] and all(u == ["AAA"] for u in early[3:])  # no 63-day window until April
    assert late and all(u == ["BBB"] for u in late)  # BBB's later volume outranks AAA, never before
    assert min(c for _, c in strategy.cutoffs) == pytest.approx(80e6)


# -- simulate --start/--end ---------------------------------------------------------------------


def test_days_before_start_only_warm_the_strategy():
    days = DAYS[:5]
    bars = [bar("AAA", d, 100 + i, open_=100 + i) for i, d in enumerate(days)]
    result = simulate(Fixed({days[0]: {"AAA": 1.0}}), bars, starting_cash=10_000, slippage_bps=0, start=days[2], end=days[3])
    assert result.days == (days[2], days[3])
    # the account opens on days[2] holding the last target, bought at that day's open (102)
    assert result.turnover[0] == pytest.approx(1.0) and result.final_equity == pytest.approx(10_000 * 103 / 102)
    with pytest.raises(ValueError, match="before start"):
        simulate(Fixed({}), bars, start=days[3], end=days[2])


# -- the CLI ---------------------------------------------------------------------------------


def write_universe(tmp_path, *, floor=None):
    csv = tmp_path / "u.csv"
    data = universe_data()
    save_csv(sorted((b for bars in data.values() for b in bars), key=lambda b: (b.ts, b.symbol)), csv)
    if floor is not None:
        csv.with_suffix(".json").write_text(json.dumps({"min_dollar_volume": floor, "raw_close": True}))
    return csv


@pytest.mark.parametrize(
    ("floor", "expected"),
    [
        (50e6, "above the file's $50.0M pre-filter"),
        (85e6, "WARNING: below the file's $85.0M pre-filter"),
        (None, "WARNING: not a `daytrader universe` file"),
    ],
)
def test_cli_daily_checks_the_universe_against_the_files_pre_filter(tmp_path, capsys, floor, expected):
    csv = write_universe(tmp_path, floor=floor)
    main(["daily", str(csv), "--strategy", "momentum", "--param", "universe_size=1", "--param", "min_dollar_volume=0"])
    out = capsys.readouterr().out
    assert "Universe        top 1 by 63-day median dollar volume" in out and expected in out


def test_an_underfilled_month_and_adjusted_only_prices_are_flagged(tmp_path, capsys):
    """Audit: underfilled months contribute no cut-off, so a later full month certified them."""
    csv = write_universe(tmp_path)
    csv.with_suffix(".json").write_text(json.dumps({"min_dollar_volume": 50e6}))  # no raw_close
    main(["daily", str(csv), "--strategy", "momentum", "--param", "universe_size=4", "--param", "min_dollar_volume=0"])  # DDD delists: 3 left
    out = capsys.readouterr().out
    assert "investable month end(s) had fewer than 4 eligible stocks" in out
    assert "no as-traded closes in the file" in out


def test_cli_daily_reports_how_much_vol_managed_momentum_held(tmp_path, capsys):
    csv = write_universe(tmp_path)
    main(["daily", str(csv), "--strategy", "momentum", "--param", "vol_managed=true", "--param", "min_dollar_volume=0"])
    out = capsys.readouterr().out
    assert "Vol managed     picks held at 100% of equity on average" in out  # flat prices: nothing to scale


def test_cli_daily_start_and_end_limit_the_measured_days(tmp_path, capsys):
    csv = write_universe(tmp_path)
    main(["daily", str(csv), "--strategy", "trend", "--start", "2025-11-03", "--end", "2025-12-31"])
    assert "trend 2025-11-03 .. 2025-12-31, 41 days" in capsys.readouterr().out


def test_cli_universe_builds_the_file_and_saves_every_filter_decision(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APCA_API_KEY_ID", "key-id")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "secret")
    data = universe_data()
    assets = [asset(s, f"{s} Inc.") for s in data] + [asset("QQQ", "Invesco QQQ Trust, Series 1")]
    monkeypatch.setattr(alpaca, "fetch_assets", lambda credentials, **_: assets)

    def fake_fetch(credentials, symbols, *, start, end, feed, adjustment, timeframe, on_bad_bar):
        assert timeframe == "1Day" and adjustment in ("all", "raw")
        return sorted((doubled(b) if adjustment == "raw" else b for s in symbols for b in data.get(s, [])), key=lambda b: (b.ts, b.symbol))

    monkeypatch.setattr(alpaca, "fetch_bars", fake_fetch)
    out = tmp_path / "data" / "u.csv"
    main(["universe", "--start", "2025-01-02", "--end", "2026-03-02", "--out", str(out)])
    printed = capsys.readouterr().out
    assert "6 assets, 5 look like stocks" in printed and "4 of 5 stocks with bars kept" in printed
    assert "QQQ,Invesco QQQ Trust,\"Series 1\"" not in out.with_suffix(".assets.csv").read_text()
    assert "name: Invesco QQQ" in out.with_suffix(".assets.csv").read_text()
    assert {b.symbol for b in iter_csv(out)} == {"AAA", "BBB", "DDD", "SPY"}
    assert {b.raw_close for b in iter_csv(out)} == {20.0}  # the price floor's as-traded close
    assert out.with_suffix(".assets.csv").read_text().splitlines()[0].endswith(",listings")

