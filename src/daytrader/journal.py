"""SQLite journal: every decision, trade and kill-switch event, committed immediately."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

from daytrader.market import trading_day
from daytrader.models import Signal, Trade
from daytrader.risk import Decision

MEMORY = ":memory:"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL, side TEXT NOT NULL, qty INTEGER NOT NULL,
    entry_price REAL NOT NULL, exit_price REAL NOT NULL, stop REAL NOT NULL,
    opened_at TEXT NOT NULL, closed_at TEXT NOT NULL, exit_reason TEXT NOT NULL,
    commission REAL NOT NULL, pnl REAL NOT NULL, r_multiple REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
    entry REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL,
    approved INTEGER NOT NULL, qty INTEGER NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL
);
"""


class Journal:
    def __init__(self, path: str | Path = MEMORY) -> None:
        if str(path) != MEMORY:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)

    def __enter__(self) -> Journal:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def record_trade(self, trade: Trade) -> None:
        self._write(
            "INSERT INTO trades (symbol, side, qty, entry_price, exit_price, stop, opened_at,"
            " closed_at, exit_reason, commission, pnl, r_multiple)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                trade.symbol, trade.side.name, trade.qty, trade.entry_price, trade.exit_price,
                trade.stop, trade.opened_at.isoformat(), trade.closed_at.isoformat(),
                trade.exit_reason, trade.commission, trade.pnl, trade.r_multiple,
            ),
        )

    def record_decision(self, ts: datetime, signal: Signal, decision: Decision) -> None:
        self._write(
            "INSERT INTO decisions (ts, symbol, side, entry, stop, target, approved, qty, reason)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts.isoformat(), signal.symbol, signal.side.name, signal.entry, signal.stop,
                signal.target, int(decision.approved), decision.qty, decision.reason,
            ),
        )

    def record_event(self, ts: datetime, kind: str, detail: str) -> None:
        self._write("INSERT INTO events (ts, kind, detail) VALUES (?, ?, ?)", (ts.isoformat(), kind, detail))

    def trades(self, limit: int = 100) -> list[dict]:
        rows = self._db.execute("SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(row) for row in rows]

    def events(self) -> list[tuple[str, str, str]]:
        """(ts, kind, detail), oldest first."""
        return [tuple(row) for row in self._db.execute("SELECT ts, kind, detail FROM events ORDER BY id")]

    def realized_pnl(self) -> float:
        return self._db.execute("SELECT COALESCE(SUM(pnl), 0) FROM trades").fetchone()[0]

    def entry_days(self) -> list[date]:
        """Trading day of every approved entry, oldest first."""
        rows = self._db.execute("SELECT ts FROM decisions WHERE approved = 1 ORDER BY id")
        return [trading_day(datetime.fromisoformat(ts)) for (ts,) in rows]

    def _write(self, sql: str, params: tuple) -> None:
        with self._db:  # commit per write so a crash never loses the record
            self._db.execute(sql, params)
