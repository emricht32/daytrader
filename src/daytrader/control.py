"""Operator commands from another process (the MCP server) to a running paper session.

Commands go into their own small SQLite inbox next to the journal
(``<journal>.control.db``), so the journal keeps exactly one writer: the session. The
session drains the inbox once a tick, applies each command through the Engine, and writes
the result back. Commands sent while no session runs wait for the next one.

The inbox is a side channel: if it's busy or broken, the session logs it and keeps
trading (stops, targets and the EOD exit never wait on it). A command is applied once and
its acknowledgement retried until it sticks.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from daytrader.engine import Engine

log = logging.getLogger(__name__)
COMMANDS = ("pause", "resume", "flatten_all")
SESSION_BUSY_TIMEOUT = 0.25  # seconds: a tick never waits long on the side channel

_SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
    id INTEGER PRIMARY KEY,
    command TEXT NOT NULL, sent_at TEXT NOT NULL,
    done_at TEXT, result TEXT
);
"""


@dataclass(frozen=True, slots=True)
class Command:
    id: int
    command: str
    sent_at: datetime


class Inbox:
    def __init__(self, journal_path: str | Path, *, busy_timeout: float = 5.0) -> None:
        path = Path(f"{journal_path}.control.db")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), timeout=busy_timeout)
        self._db.executescript(_SCHEMA)

    def __enter__(self) -> Inbox:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def send(self, command: str, now: datetime | None = None) -> int:
        if command not in COMMANDS:
            raise ValueError(f"unknown command {command!r}; expected one of {', '.join(COMMANDS)}")
        sent_at = (now or datetime.now(timezone.utc)).isoformat()
        with self._db:
            return self._db.execute("INSERT INTO commands (command, sent_at) VALUES (?, ?)", (command, sent_at)).lastrowid

    def pending(self) -> list[Command]:
        rows = self._db.execute("SELECT id, command, sent_at FROM commands WHERE done_at IS NULL ORDER BY id")
        return [Command(id_, command, datetime.fromisoformat(sent_at)) for id_, command, sent_at in rows]

    def complete(self, command_id: int, result: str, now: datetime) -> None:
        with self._db:
            self._db.execute("UPDATE commands SET done_at = ?, result = ? WHERE id = ?", (now.isoformat(), result, command_id))

    def result(self, command_id: int) -> str | None:
        row = self._db.execute("SELECT result FROM commands WHERE id = ?", (command_id,)).fetchone()
        return row[0] if row else None


def apply_command(engine: Engine, command: str, now: datetime) -> str:
    """Run one operator command as of ``now``; returns what happened, for the sender."""
    if command == "pause":
        canceled = engine.set_paused(True, now)
        return f"paused: no new entries, {canceled} pending entry(ies) canceled; open positions keep their stop, target and EOD exit"
    if command == "resume":
        engine.set_paused(False, now)
        return "resumed: new entries allowed again from now on"
    if command == "flatten_all":
        canceled = engine.set_paused(True, now)  # or the next breakout buys straight back in
        touched = canceled + engine.flatten_all("manual", now)
        return f"paused and flattening: {touched} exit(s)/cancel(s) requested; exits fill on each symbol's next bar"
    raise ValueError(f"unknown command {command!r}")


class SessionControl:
    """The running session's end of the inbox."""

    def __init__(self, inbox: Inbox, engine: Engine) -> None:
        self._inbox = inbox
        self._engine = engine
        self._unacknowledged: dict[int, str] = {}  # command id -> result, applied but not yet written back

    def drain(self, now: datetime) -> None:
        """Apply every pending command not applied yet, then acknowledge it. A busy or
        failing inbox is logged and retried next tick; it never stops the trading loop."""
        try:
            for item in self._inbox.pending():
                if item.id not in self._unacknowledged:
                    self._unacknowledged[item.id] = apply_command(self._engine, item.command, now)
                self._inbox.complete(item.id, self._unacknowledged[item.id], now)
                del self._unacknowledged[item.id]
        except sqlite3.OperationalError as exc:
            log.warning("operator inbox unavailable (%s): retrying next tick; trading continues", exc)
