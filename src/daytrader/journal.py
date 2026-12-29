"""SQLite journal: every decision, trade, kill-switch event and the state a restart needs
(open positions, each day's baseline and halt), committed immediately.

Trades and the open-position snapshot are written in ONE transaction, so a crash can't
leave a position both closed (in trades) and open (in positions), or neither.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from daytrader.market import trading_day
from daytrader.models import Position, Side, Signal, Trade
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
CREATE TABLE IF NOT EXISTS positions (
    symbol TEXT PRIMARY KEY, side TEXT NOT NULL, qty INTEGER NOT NULL,
    entry_price REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL,
    opened_at TEXT NOT NULL, mark REAL NOT NULL, entry_commission REAL NOT NULL,
    exit_requested TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    day TEXT PRIMARY KEY, start_equity REAL NOT NULL, halted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_POSITION_COLUMNS = (
    "symbol", "side", "qty", "entry_price", "stop", "target",
    "opened_at", "mark", "entry_commission", "exit_requested",
)


class Journal:
    """``mode`` (e.g. "paper", "backtest") is stamped on first use; opening the same file
    for a different mode is an error, so a backtest can't pollute the paper account."""

    def __init__(self, path: str | Path = MEMORY, *, mode: str | None = None) -> None:
        if str(path) != MEMORY:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        if mode is not None:
            self._claim(path, mode)

    def _claim(self, path: str | Path, mode: str) -> None:
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('mode', ?)", (mode,))
        stored = self._db.execute("SELECT value FROM meta WHERE key = 'mode'").fetchone()[0]
        if stored != mode:
            self.close()
            raise ValueError(f"{path} is a {stored} journal; refusing to use it for {mode} (pass another --journal)")

    def __enter__(self) -> Journal:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def checkpoint(self, trades: Iterable[Trade], positions: Iterable[Position], closed_through: datetime | None) -> None:
        """Record newly closed trades, replace the open-position snapshot and the resume
        point (last closed minute the state reflects), atomically."""
        with self._db:
            self._db.executemany(
                "INSERT INTO trades (symbol, side, qty, entry_price, exit_price, stop, opened_at,"
                " closed_at, exit_reason, commission, pnl, r_multiple)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        t.symbol, t.side.name, t.qty, t.entry_price, t.exit_price,
                        t.stop, t.opened_at.isoformat(), t.closed_at.isoformat(),
                        t.exit_reason, t.commission, t.pnl, t.r_multiple,
                    )
                    for t in trades
                ],
            )
            self._db.execute("DELETE FROM positions")
            self._db.executemany(
                f"INSERT INTO positions ({', '.join(_POSITION_COLUMNS)}) VALUES ({', '.join('?' * len(_POSITION_COLUMNS))})",
                [
                    (
                        p.symbol, p.side.name, p.qty, p.entry_price, p.stop, p.target,
                        p.opened_at.isoformat(), p.mark, p.entry_commission, p.exit_requested,
                    )
                    for p in positions
                ],
            )
            if closed_through is not None:
                self._db.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('closed_through', ?)", (closed_through.isoformat(),)
                )

    def resume_point(self) -> datetime | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = 'closed_through'").fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def save_session(self, day: date, start_equity: float, halted: bool) -> None:
        self._write(
            "INSERT OR REPLACE INTO sessions (day, start_equity, halted) VALUES (?, ?, ?)",
            (day.isoformat(), start_equity, int(halted)),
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
        """Net P&L of closed trades (both commissions included)."""
        return self._db.execute("SELECT COALESCE(SUM(pnl), 0) FROM trades").fetchone()[0]

    def open_positions(self) -> list[Position]:
        rows = self._db.execute(f"SELECT {', '.join(_POSITION_COLUMNS)} FROM positions ORDER BY symbol")
        return [
            Position(
                symbol=row["symbol"], side=Side[row["side"]], qty=row["qty"],
                entry_price=row["entry_price"], stop=row["stop"], target=row["target"],
                opened_at=datetime.fromisoformat(row["opened_at"]), mark=row["mark"],
                entry_commission=row["entry_commission"], exit_requested=row["exit_requested"],
            )
            for row in rows
        ]

    def last_session(self) -> tuple[date, float, bool] | None:
        """(day, start_equity, halted) of the most recent trading day, if any."""
        row = self._db.execute("SELECT day, start_equity, halted FROM sessions ORDER BY day DESC LIMIT 1").fetchone()
        return (date.fromisoformat(row[0]), row[1], bool(row[2])) if row else None

    def entry_days(self) -> list[date]:
        """Trading day of every EXECUTED entry (closed trades and open positions), oldest
        first. Approvals that never filled don't count."""
        rows = self._db.execute("SELECT opened_at FROM trades UNION ALL SELECT opened_at FROM positions ORDER BY 1")
        return [trading_day(datetime.fromisoformat(ts)) for (ts,) in rows]

    def _write(self, sql: str, params: tuple) -> None:
        with self._db:  # commit per write so a crash never loses the record
            self._db.execute(sql, params)
