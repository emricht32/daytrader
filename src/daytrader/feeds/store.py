"""Bars read by trading day, from memory or from disk.

``MemoryBars`` holds a list (a CSV, synthetic bars, tests). ``BarStore`` is a SQLite file
that is never loaded whole: each read streams one cursor per symbol, ordered by time, and
merges them with ``heapq.merge`` into one (time, symbol) ordered stream. Memory is one row
per symbol, not one ``Bar`` per row of history, so hundreds of symbols over years fit.

A store is written one symbol at a time, each in its own transaction, so an interrupted
``fetch`` keeps every symbol it finished and a rerun skips them. A store records the feed,
adjustment and date range it was fetched with; adding to it with different ones is an
error, because one file mixing price adjustments compares prices that don't compare.

Format 2 adds each bar's trade count and VWAP (NULL when the source had none). A format 1
store (before those columns) still reads, with both None, but can't be added to: refetch
into a new file to get them.
"""

from __future__ import annotations

import heapq
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Protocol, runtime_checkable

from daytrader.market import ET, et, trading_day
from daytrader.models import Bar

STORE_SUFFIXES = (".db", ".sqlite", ".sqlite3")
FORMAT_VERSION = 2
READABLE_FORMATS = {"1": "NULL, NULL", "2": "trades, vwap"}  # format -> its trades and vwap columns

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bars (
    symbol TEXT NOT NULL, ts INTEGER NOT NULL,  -- bar start, Unix seconds
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL,
    trades INTEGER, vwap REAL,  -- NULL: not provided by the source
    PRIMARY KEY (symbol, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS symbols (symbol TEXT PRIMARY KEY, bars INTEGER NOT NULL);  -- complete symbols only
CREATE TABLE IF NOT EXISTS days (day TEXT PRIMARY KEY) WITHOUT ROWID;  -- trading days with any bar
"""


@runtime_checkable
class BarSource(Protocol):
    def days(self) -> list[date]:
        """Every trading day with at least one bar, ascending."""
        ...

    def bars(self, first: date | None = None, last: date | None = None) -> Iterable[Bar]:
        """Bars of trading days ``first``..``last`` (inclusive, None: unbounded), in
        (time, symbol) order."""
        ...


def is_store(path: Path) -> bool:
    return path.suffix.lower() in STORE_SUFFIXES


class MemoryBars:
    """Bars already in memory, grouped by trading day. Keeps each day's input order."""

    def __init__(self, bars: Iterable[Bar]) -> None:
        self._by_day: dict[date, list[Bar]] = defaultdict(list)
        for bar in bars:
            self._by_day[trading_day(bar.ts)].append(bar)
        self._days = sorted(self._by_day)

    def days(self) -> list[date]:
        return list(self._days)

    def bars(self, first: date | None = None, last: date | None = None) -> list[Bar]:
        return [bar for day in self._days if _within(day, first, last) for bar in self._by_day[day]]


class BarStore:
    """One SQLite file of 1-minute bars. Open with ``create`` (fetch) or ``open`` (read)."""

    def __init__(self, path: Path, db: sqlite3.Connection, format_version: str = str(FORMAT_VERSION)) -> None:
        self.path = path
        self.format = format_version
        self._db = db

    @classmethod
    def create(cls, path: Path, *, feed: str, adjustment: str, start: date, end: date) -> BarStore:
        """Open ``path`` for adding symbols, creating it if missing. ``start``..``end``
        (inclusive) is the requested range; it, ``feed`` and ``adjustment`` must match what
        the store was first created with."""
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(path))
        try:
            existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if existing and "bars" not in existing:
                raise ValueError(f"{path} is a SQLite file but not a bar store (a journal?)")
            db.executescript(_SCHEMA)
            store = cls(path, db)
            store._claim({
                "format": str(FORMAT_VERSION), "feed": feed, "adjustment": adjustment,
                "start": start.isoformat(), "end": end.isoformat(),
            })
        except BaseException:
            db.close()
            raise
        return store

    @classmethod
    def open(cls, path: Path) -> BarStore:
        """Read-only. A missing file is an error, never an empty store. Formats 1 and 2 read;
        a format 1 store's bars have ``trades`` and ``vwap`` None."""
        if not path.is_file():
            raise FileNotFoundError(f"no bar store at {path}")
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            version = db.execute("SELECT value FROM meta WHERE key = 'format'").fetchone()
        except sqlite3.DatabaseError:
            version = None
        if version is None or version[0] not in READABLE_FORMATS:
            db.close()
            raise ValueError(f"{path} is not a bar store (formats {', '.join(READABLE_FORMATS)})")
        return cls(path, db, version[0])

    def __enter__(self) -> BarStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    @property
    def meta(self) -> dict[str, str]:
        return dict(self._db.execute("SELECT key, value FROM meta"))

    def symbols(self) -> dict[str, int]:
        """Completely stored symbols and their bar counts."""
        return dict(self._db.execute("SELECT symbol, bars FROM symbols ORDER BY symbol"))

    def add(self, symbol: str, bars: Iterable[Bar]) -> int:
        """Store every bar of ``symbol`` in one transaction; the symbol counts as stored only
        once it commits. Zero bars is allowed (no data in range), so a rerun skips it too."""
        if symbol in self.symbols():
            raise ValueError(f"{symbol} is already in {self.path}")
        rows, days = [], set()
        for bar in bars:
            if bar.symbol != symbol:
                raise ValueError(f"bar for {bar.symbol} passed while storing {symbol}")
            rows.append((
                symbol, int(bar.ts.timestamp()), bar.open, bar.high, bar.low, bar.close, bar.volume, bar.trades, bar.vwap,
            ))
            days.add(trading_day(bar.ts).isoformat())
        with self._db:  # one transaction: all of the symbol, or none of it
            try:
                self._db.executemany("INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            except sqlite3.IntegrityError:
                raise ValueError(f"{symbol}: two bars for the same minute") from None
            self._db.executemany("INSERT OR IGNORE INTO days VALUES (?)", ((day,) for day in days))
            self._db.execute("INSERT INTO symbols VALUES (?, ?)", (symbol, len(rows)))
        return len(rows)

    def days(self) -> list[date]:
        return [date.fromisoformat(day) for (day,) in self._db.execute("SELECT day FROM days ORDER BY day")]

    def bars(self, first: date | None = None, last: date | None = None) -> Iterator[Bar]:
        lo = int(et(first, time(0)).timestamp()) if first else -(2**62)
        hi = int(et(last + timedelta(days=1), time(0)).timestamp()) if last else 2**62
        query = (
            f"SELECT ts, symbol, open, high, low, close, volume, {READABLE_FORMATS[self.format]} FROM bars"
            " WHERE symbol = ? AND ts >= ? AND ts < ? ORDER BY ts"
        )
        cursors = [self._db.execute(query, (symbol, lo, hi)) for symbol in self.symbols()]
        # (ts, symbol) is unique, so the merge never compares prices
        for ts, symbol, *values in heapq.merge(*cursors):
            yield Bar(symbol, datetime.fromtimestamp(ts, ET), *values)

    def _claim(self, expected: dict[str, str]) -> None:
        stored = self.meta
        if not stored:
            with self._db:
                self._db.executemany("INSERT INTO meta VALUES (?, ?)", expected.items())
            return
        differ = {key: (stored.get(key), value) for key, value in expected.items() if stored.get(key) != value}
        if differ:
            detail = ", ".join(f"{key} {old} (asked {new})" for key, (old, new) in differ.items())
            raise ValueError(f"{self.path} was fetched with {detail}; use a new store file")


def _within(day: date, first: date | None, last: date | None) -> bool:
    return (first is None or day >= first) and (last is None or day <= last)
