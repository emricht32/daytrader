"""The on-disk bar store: streamed reads, day ranges, resumable per-symbol fetch."""

import sqlite3
from dataclasses import replace
from datetime import date

import pytest

from daytrader.cli import main
from daytrader.config import Settings
from daytrader.feeds import BarStore, alpaca, load_csv, save_csv, synthetic_bars
from daytrader.journal import Journal
from daytrader.market import ET, trading_day
from daytrader.strategies.orb import OrbConfig
from daytrader.walkforward import parse_grid, walk_forward

from helpers import make_bar

META = {"feed": "sip", "adjustment": "split", "start": date(2026, 1, 5), "end": date(2026, 1, 9)}


def by_symbol(bars):
    grouped: dict[str, list] = {}
    for bar in bars:
        grouped.setdefault(bar.symbol, []).append(bar)
    return grouped


def stored(path, bars, **meta):
    with BarStore.create(path, **(META | meta)) as store:
        for symbol, symbol_bars in by_symbol(bars).items():
            store.add(symbol, symbol_bars)
    return BarStore.open(path)


# -- reading ---------------------------------------------------------------------------


def test_bars_come_back_merged_in_time_then_symbol_order(tmp_path):
    bars = list(synthetic_bars(["CCC", "AAA", "BBB"], 3, seed=1))
    with stored(tmp_path / "bars.db", bars) as store:
        read = list(store.bars())
    assert read == sorted(bars, key=lambda b: (b.ts, b.symbol))
    assert read[0].ts.tzinfo is ET and read[0].ts.strftime("%H:%M") == "09:30"


def test_a_day_range_reads_only_those_trading_days(tmp_path):
    bars = list(synthetic_bars(["AAA", "BBB"], 5, seed=2))
    with stored(tmp_path / "bars.db", bars) as store:
        days = store.days()
        middle = list(store.bars(days[1], days[3]))
    assert days == sorted({trading_day(b.ts) for b in bars})
    assert {trading_day(b.ts) for b in middle} == set(days[1:4])
    assert middle == [b for b in sorted(bars, key=lambda b: (b.ts, b.symbol)) if days[1] <= trading_day(b.ts) <= days[3]]


def test_walk_forward_from_disk_matches_walk_forward_in_memory(tmp_path):
    bars = list(synthetic_bars(["AAA", "BBB"], 80, seed=3))
    grid = parse_grid(["reward_risk=1.5,3"], OrbConfig())
    kwargs = {"train_days": 40, "test_days": 20, "min_train_trades": 5}
    in_memory = walk_forward(Settings(), bars, grid, **kwargs)
    with stored(tmp_path / "bars.db", bars) as store:
        from_disk = walk_forward(Settings(), store, grid, **kwargs)
    assert from_disk == in_memory
    assert in_memory.report.trades > 0  # the comparison covered real trades, not two empty runs


def test_cli_backtest_on_a_store_prints_the_same_report_as_on_the_csv(tmp_path, capsys):
    bars = list(synthetic_bars(["AAA", "BBB"], 20, seed=4))
    save_csv(bars, tmp_path / "bars.csv")
    stored(tmp_path / "bars.db", bars).close()
    main(["backtest", str(tmp_path / "bars.csv")])
    from_csv = capsys.readouterr().out
    main(["backtest", str(tmp_path / "bars.db")])
    assert capsys.readouterr().out == from_csv
    assert "Trades" in from_csv


# -- writing ---------------------------------------------------------------------------


def test_a_symbol_is_stored_whole_or_not_at_all(tmp_path):
    def broken():
        yield make_bar("09:30", 100, 101, 99, 100, symbol="AAA")
        raise ConnectionError("network dropped mid-symbol")

    path = tmp_path / "bars.db"
    with BarStore.create(path, **META) as store:
        with pytest.raises(ConnectionError):
            store.add("AAA", broken())
        twice = [make_bar("09:30", 100, 101, 99, 100, symbol="BBB")] * 2
        with pytest.raises(ValueError, match="same minute"):
            store.add("BBB", twice)
        assert store.symbols() == {}
        assert list(store.bars()) == [] and store.days() == []


def test_storing_bars_under_the_wrong_symbol_or_twice_is_an_error(tmp_path):
    with BarStore.create(tmp_path / "bars.db", **META) as store:
        with pytest.raises(ValueError, match="bar for BBB"):
            store.add("AAA", [make_bar("09:30", 100, 101, 99, 100, symbol="BBB")])
        store.add("AAA", [make_bar("09:30", 100, 101, 99, 100, symbol="AAA")])
        with pytest.raises(ValueError, match="already in"):
            store.add("AAA", [])


def test_a_store_refuses_bars_fetched_with_other_settings(tmp_path):
    path = tmp_path / "bars.db"
    BarStore.create(path, **META).close()
    with pytest.raises(ValueError, match="adjustment split \\(asked all\\)"):
        BarStore.create(path, **(META | {"adjustment": "all"}))
    with pytest.raises(ValueError, match="end 2026-01-09 \\(asked 2026-02-27\\)"):
        BarStore.create(path, **(META | {"end": date(2026, 2, 27)}))


def test_missing_and_foreign_files_are_errors_not_empty_stores(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        BarStore.open(missing)
    assert not missing.exists()

    journal = tmp_path / "paper.db"
    Journal(journal, mode="paper").close()
    with pytest.raises(ValueError, match="not a bar store"):
        BarStore.open(journal)
    with pytest.raises(ValueError, match="not a bar store"):
        BarStore.create(journal, **META)


def test_trade_count_and_vwap_survive_the_store_and_the_csv(tmp_path):
    bars = [
        make_bar("09:30", 100, 101, 99, 100, symbol="AAA"),  # no trades / vwap: stays None
        replace(make_bar("09:31", 100, 101, 99, 100, symbol="AAA"), trades=42, vwap=100.25),
    ]
    with stored(tmp_path / "bars.db", bars) as store:
        assert list(store.bars()) == bars
    save_csv(bars, tmp_path / "bars.csv")
    assert load_csv(tmp_path / "bars.csv") == bars


def test_a_csv_without_the_new_columns_still_loads(tmp_path):
    path = tmp_path / "old.csv"
    path.write_text("timestamp,symbol,open,high,low,close,volume\n2026-01-05T09:30:00,AAA,100,101,99,100,500\n")
    (bar,) = load_csv(path)
    assert (bar.volume, bar.trades, bar.vwap) == (500, None, None)


def format_1_store(path):
    """The store as a6c1937 wrote it: no trades or vwap columns."""
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "CREATE TABLE bars (symbol TEXT NOT NULL, ts INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL,"
        " low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL, PRIMARY KEY (symbol, ts)) WITHOUT ROWID;"
        "CREATE TABLE symbols (symbol TEXT PRIMARY KEY, bars INTEGER NOT NULL);"
        "CREATE TABLE days (day TEXT PRIMARY KEY) WITHOUT ROWID;"
    )
    bar = make_bar("09:30", 100, 101, 99, 100.5, symbol="AAA")
    meta = {"format": "1", "feed": "sip", "adjustment": "split", "start": "2026-01-05", "end": "2026-01-09"}
    with db:
        db.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
        db.execute("INSERT INTO bars VALUES ('AAA', ?, 100, 101, 99, 100.5, 1000)", (int(bar.ts.timestamp()),))
        db.execute("INSERT INTO symbols VALUES ('AAA', 1)")
        db.execute("INSERT INTO days VALUES ('2026-01-05')")
    db.close()
    return bar


def test_a_format_1_store_still_reads_but_cant_be_added_to(tmp_path):
    path = tmp_path / "old.db"
    expected = format_1_store(path)
    with BarStore.open(path) as store:
        (bar,) = store.bars()
    assert bar == expected and (bar.trades, bar.vwap) == (None, None)
    with pytest.raises(ValueError, match="format 1 \\(asked 2\\)"):
        BarStore.create(path, **META)


@pytest.mark.parametrize("bad", [{"trades": -1}, {"trades": True}, {"trades": 1.0}, {"vwap": 0.0}, {"vwap": float("nan")}])
def test_bars_reject_a_bad_trade_count_or_vwap(bad):
    with pytest.raises(ValueError, match="trades|vwap"):
        replace(make_bar("09:30", 100, 101, 99, 100), **bad)


# -- fetch -----------------------------------------------------------------------------


class FakeAlpaca:
    """Serves synthetic bars per symbol; fails once for the symbols in ``fail_once``."""

    def __init__(self, fail_once=()):
        self.bars = by_symbol(synthetic_bars(["AAA", "BBB", "CCC"], 5, seed=6))
        self.fail_once = set(fail_once)
        self.requests: list[list[str]] = []

    def __call__(self, credentials, symbols, *, start, end, feed, adjustment, timeframe="1Min"):
        self.requests.append(list(symbols))
        self.timeframe = timeframe
        if failing := self.fail_once & set(symbols):
            self.fail_once -= failing
            raise alpaca.AlpacaError("Alpaca data API returned 429: rate limited")
        return [bar for symbol in symbols for bar in self.bars.get(symbol, [])]


FETCH = ["fetch", "--symbols", "AAA,BBB,CCC,ZZZ", "--start", "2026-01-05", "--end", "2026-01-09"]


@pytest.fixture
def fake_alpaca(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no stray .env
    monkeypatch.setenv("APCA_API_KEY_ID", "key-id")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "secret")

    def install(fake):
        monkeypatch.setattr(alpaca, "fetch_bars", fake)
        return fake

    return install


def test_an_interrupted_fetch_resumes_with_only_the_missing_symbols(fake_alpaca, tmp_path, capsys):
    path = tmp_path / "bars.db"
    first = fake_alpaca(FakeAlpaca(fail_once={"BBB"}))
    with pytest.raises(SystemExit, match="429"):
        main([*FETCH, "--out", str(path)])
    assert first.requests == [["AAA"], ["BBB"]]
    with BarStore.open(path) as store:
        assert set(store.symbols()) == {"AAA"}

    second = fake_alpaca(FakeAlpaca())
    main([*FETCH, "--out", str(path)])
    assert second.requests == [["BBB"], ["CCC"], ["ZZZ"]]
    out = capsys.readouterr().out
    assert "AAA: already stored" in out and "ZZZ: 0 bars  WARNING: no data in range" in out
    with BarStore.open(path) as store:
        assert store.symbols() == {symbol: len(bars) for symbol, bars in second.bars.items()} | {"ZZZ": 0}
        assert list(store.bars()) == sorted((b for bars in second.bars.values() for b in bars), key=lambda b: (b.ts, b.symbol))


def test_fetch_to_csv_still_writes_one_file(fake_alpaca, tmp_path, capsys):
    fake = fake_alpaca(FakeAlpaca())
    main([*FETCH, "--out", str(tmp_path / "bars.csv")])
    assert fake.requests == [["AAA", "BBB", "CCC", "ZZZ"]]
    assert f"saved {sum(map(len, fake.bars.values()))} bars" in capsys.readouterr().out
