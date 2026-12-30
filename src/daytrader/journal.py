"""SQLite journal: every decision, trade, kill-switch event and the state a restart needs
(open positions, each day's baseline and halt), committed immediately.

Trades and the open-position snapshot are written in ONE transaction, so a crash can't
leave a position both closed (in trades) and open (in positions), or neither. A file
journal has ONE writer: a second process (or engine) opening it is refused, so two
sessions can't both act on the same snapshot. Readers (the MCP server) open it read-only
and take no lock. POSIX only (flock).
"""

from __future__ import annotations

import fcntl
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import IO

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
    exit_requested TEXT, exit_requested_at TEXT, marked_at TEXT, exit_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    day TEXT PRIMARY KEY, start_equity REAL NOT NULL, halted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_POSITION_COLUMNS = (
    "symbol", "side", "qty", "entry_price", "stop", "target",
    "opened_at", "mark", "entry_commission", "exit_requested", "exit_requested_at", "marked_at",
    "exit_at",
)
_ADDED_COLUMNS = {"positions": {"exit_requested_at": "TEXT", "marked_at": "TEXT", "exit_at": "TEXT"}}  # newer than the first schema


class Journal:
    """``mode`` (e.g. "paper", "backtest") is stamped on first use; opening the same file
    for a different mode is an error, so a backtest can't pollute the paper account. A
    journal with history but no stamp (older version) must be claimed explicitly."""

    def __init__(self, path: str | Path = MEMORY, *, mode: str | None = None) -> None:
        self._path = path
        self._lock: IO[str] | None = None
        if str(path) != MEMORY:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._lock = _lock_exclusively(Path(f"{path}.lock"), path)
        self._db = sqlite3.connect(str(path))
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        self._add_missing_columns()
        if mode is not None:
            self._claim(mode)

    @classmethod
    def read_only(cls, path: str | Path) -> Journal:
        """Open an existing journal for reading while a session may be writing it: no lock,
        and SQLite refuses any write."""
        if not Path(path).is_file():
            raise FileNotFoundError(f"no journal at {path}; start `daytrader paper` first")
        journal = cls.__new__(cls)
        journal._path, journal._lock = path, None
        journal._db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        journal._db.row_factory = sqlite3.Row
        return journal

    def _add_missing_columns(self) -> None:
        """Upgrade a journal written by an older version in place (additive only)."""
        for table, columns in _ADDED_COLUMNS.items():
            existing = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in existing:
                    self._write(f"ALTER TABLE {table} ADD COLUMN {name} {kind}", ())

    def _claim(self, mode: str) -> None:
        stored = self._meta("mode")
        if stored is None and self._has_history():
            self.close()
            raise ValueError(
                f"{self._path} has history but no mode stamp (written by an older version). Claim it "
                f"explicitly if it really is a {mode} journal: sqlite3 {self._path} "
                f"\"INSERT INTO meta VALUES ('mode', '{mode}')\""
            )
        if stored is None:
            self._write("INSERT INTO meta (key, value) VALUES ('mode', ?)", (mode,))
        elif stored != mode:
            self.close()
            raise ValueError(f"{self._path} is a {stored} journal; refusing to use it for {mode} (pass another --journal)")

    def claim_starting_cash(self, amount: float) -> None:
        """Stamp the account's starting cash on first use; a different value later is an
        error (editing the config must not deposit or withdraw money)."""
        stored = self.starting_cash()
        if stored is None:
            self._write("INSERT INTO meta (key, value) VALUES ('starting_cash', ?)", (repr(amount),))
        elif stored != amount:
            raise ValueError(
                f"{self._path} was started with starting_cash {stored:,.2f}; the config says "
                f"{amount:,.2f}. Restore the original value or use a new --journal."
            )

    def _meta(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def starting_cash(self) -> float | None:
        stored = self._meta("starting_cash")
        return float(stored) if stored is not None else None

    def save_paused(self, paused: bool, at: datetime | None = None) -> None:
        """A resume also saves its time: after a restart, a backlog of older bars still
        can't buy (see RiskManager.set_paused)."""
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('paused', ?)", (str(int(paused)),))
            if not paused and at is not None:
                self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('resumed_at', ?)", (at.isoformat(),))

    def paused(self) -> bool:
        return self._meta("paused") == "1"

    def resumed_at(self) -> datetime | None:
        return _parse_time(self._meta("resumed_at"))

    def _has_history(self) -> bool:
        tables = ("decisions", "trades", "events", "positions", "sessions")
        return any(self._db.execute(f"SELECT EXISTS (SELECT 1 FROM {table})").fetchone()[0] for table in tables)

    def __enter__(self) -> Journal:
        return self

    @contextmanager
    def snapshot(self) -> Iterator[Journal]:
        """Every read inside sees ONE committed state, even while the session commits
        between them. Keep it short: in the default rollback-journal mode it holds a shared
        lock, which makes the session's next commit wait (up to its busy timeout)."""
        self._db.execute("BEGIN")
        try:
            yield self
        finally:
            self._db.rollback()

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()
        if self._lock is not None:
            self._lock.close()  # releases the flock
            self._lock = None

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
                        _iso(p.exit_requested_at), _iso(p.marked_at), _iso(p.exit_at),
                    )
                    for p in positions
                ],
            )
            if closed_through is not None:
                self._db.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('closed_through', ?)", (closed_through.isoformat(),)
                )

    def resume_point(self) -> datetime | None:
        return _parse_time(self._meta("closed_through"))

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

    def cash(self, starting_cash: float) -> float:
        """Cash now: starting cash + closed P&L - entry fees already paid on open positions.
        Equity is this plus the open positions' unrealized P&L."""
        paid_entry_fees = self._db.execute("SELECT COALESCE(SUM(entry_commission), 0) FROM positions").fetchone()[0]
        return starting_cash + self.realized_pnl() - paid_entry_fees

    def open_positions(self) -> list[Position]:
        rows = self._db.execute("SELECT * FROM positions ORDER BY symbol")  # *: a read-only reader can't migrate
        return [
            Position(
                symbol=row["symbol"], side=Side[row["side"]], qty=row["qty"],
                entry_price=row["entry_price"], stop=row["stop"], target=row["target"],
                opened_at=datetime.fromisoformat(row["opened_at"]), mark=row["mark"],
                entry_commission=row["entry_commission"], exit_requested=row["exit_requested"],
                exit_requested_at=_parse_time(_optional(row, "exit_requested_at")),
                marked_at=_parse_time(_optional(row, "marked_at")),
                exit_at=_parse_time(_optional(row, "exit_at")),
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


def _optional(row: sqlite3.Row, column: str) -> object:
    """A column an older, not yet upgraded journal may lack."""
    return row[column] if column in row.keys() else None  # noqa: SIM118 - `in row` searches values, not names


def _parse_time(value: object) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def in_use(journal_path: str | Path) -> bool:
    """True while a session holds the journal's lock (i.e. `daytrader paper` is running)."""
    lock_path = Path(f"{journal_path}.lock")
    if not lock_path.exists():
        return False
    with lock_path.open("a") as handle:  # "a": never truncate a lock file someone holds
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False


def _lock_exclusively(lock_path: Path, journal_path: str | Path) -> IO[str]:
    """Hold an exclusive flock for the journal's lifetime. The OS releases it when the
    process dies, so a crash never leaves a stale lock behind."""
    handle = lock_path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise RuntimeError(f"{journal_path} is in use by another daytrader session; stop it first") from None
    return handle
