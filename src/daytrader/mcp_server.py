"""MCP server: check on and steer a running paper session from an AI assistant.

``status`` and ``pnl`` read the journal read-only. ``pause``, ``resume`` and
``flatten_all`` queue a command in the session's inbox (see control.py) and wait a few
seconds for the session to apply it. No tool here can open a position, change a risk
limit or reach a real broker: the worst it can do is stop trading and exit.

Prices are the journal's saved marks, checkpointed about once a minute by a live session.
Each position carries its own ``mark_at``: a symbol with no recent bar keeps an old mark,
so ``as_of`` (the last minute the session closed) says nothing about price freshness.
Every journal value in one reply comes from a single committed state; ``session_running``
and ``queued_commands`` are observed separately (lock file, inbox).
"""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from daytrader.control import COMMANDS, Inbox
from daytrader.journal import Journal, in_use
from daytrader.market import ET, trading_day
from daytrader.models import Position

WAIT_SECONDS = 3.0
_CONTROL_DOCS = {  # one tool per inbox command; a new command without a doc fails at startup
    "pause": "Stop opening new positions. Open ones keep their stop, target and end-of-day exit.",
    "resume": "Allow new positions again after pause or flatten_all.",
    "flatten_all": "Pause, cancel pending entries and exit every position at market on its next bar.",
}


def read_status(journal_path: str | Path) -> dict:
    running = in_use(journal_path)
    with _reading(journal_path) as journal:
        positions = journal.open_positions()
        session = journal.last_session()
        resume_point = journal.resume_point()
        return {
            "session_running": running,
            "paused": journal.paused(),
            "halted": bool(session and session[2]),
            "as_of": _et(resume_point),
            "equity": _money(_equity(journal, positions)),
            "positions": [_position(p) for p in positions],
            "queued_commands": len(_pending(journal_path)),
        }


def read_pnl(journal_path: str | Path) -> dict:
    """P&L of the latest session day the journal has (``day``; not necessarily today) and since the start."""
    with _reading(journal_path) as journal:
        positions = journal.open_positions()
        session = journal.last_session()
        equity = _equity(journal, positions)
        day = session[0] if session else None
        today = [t for t in journal.trades() if day and trading_day(datetime.fromisoformat(t["closed_at"])) == day]
        return {
            "day": day.isoformat() if day else None,
            "day_pnl": _money(equity - session[1]) if session else 0.0,
            "realized_today": _money(sum(t["pnl"] for t in today)),
            "unrealized": _money(sum(p.unrealized for p in positions)),
            "total_pnl": _money(equity - (journal.starting_cash() or 0.0)),
            "trades_today": [
                {"symbol": t["symbol"], "side": t["side"], "qty": t["qty"], "pnl": _money(t["pnl"]),
                 "r": round(t["r_multiple"], 2), "exit": t["exit_reason"]}
                for t in reversed(today)  # oldest first
            ],
        }


def send_command(
    journal_path: str | Path,
    command: str,
    *,
    wait: float = WAIT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    if not Path(journal_path).is_file():
        raise FileNotFoundError(f"no journal at {journal_path}; start `daytrader paper` first")
    running = in_use(journal_path)
    with Inbox(journal_path) as inbox:
        command_id = inbox.send(command)
        deadline = time.monotonic() + wait
        while running and time.monotonic() < deadline:
            sleep(0.2)
            if (result := inbox.result(command_id)) is not None:
                return {"applied": True, "result": result}
    note = (
        "the session has not picked it up yet; check status shortly"
        if running
        else "no paper session is running; it applies when `daytrader paper` next starts"
    )
    return {"applied": False, "queued": True, "note": note}


def build_server(journal_path: str | Path):
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.types import ToolAnnotations
    except ImportError:
        raise RuntimeError("the MCP server needs the optional mcp package (v2): uv sync --extra mcp") from None
    server = MCPServer("daytrader")
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @server.tool(annotations=read_only)
    def status() -> dict:
        """Paper session: running?, paused/halted, equity, open positions with marks (each with its own mark_at)."""
        return read_status(journal_path)

    @server.tool(annotations=read_only)
    def pnl() -> dict:
        """P&L of the latest session day (the `day` field; may not be today), total P&L, and that day's closed trades."""
        return read_pnl(journal_path)

    for command in COMMANDS:
        annotations = ToolAnnotations(
            read_only_hint=False, destructive_hint=command == "flatten_all", idempotent_hint=True, open_world_hint=False
        )
        server.tool(name=command, description=_CONTROL_DOCS[command], annotations=annotations)(_sender(journal_path, command))
    return server


def _sender(journal_path: str | Path, command: str) -> Callable[[], dict]:
    def send() -> dict:
        return send_command(journal_path, command)

    return send


def serve(journal_path: str | Path) -> None:
    build_server(journal_path).run()  # stdio


@contextmanager
def _reading(journal_path: str | Path) -> Iterator[Journal]:
    """The journal, read-only, inside one read transaction."""
    with Journal.read_only(journal_path) as journal:
        try:
            with journal.snapshot():
                yield journal
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_READONLY_ROLLBACK:
                raise RuntimeError(
                    f"{journal_path} has an unfinished write from a session that stopped mid-commit; a "
                    "read-only reader can't roll it back. Start `daytrader paper` once (it recovers the "
                    "journal on open), then ask again."
                ) from exc
            raise


def _equity(journal: Journal, positions: list[Position]) -> float:
    return journal.cash(journal.starting_cash() or 0.0) + sum(p.unrealized for p in positions)


def _pending(journal_path: str | Path) -> list:
    if not Path(f"{journal_path}.control.db").is_file():
        return []
    with Inbox(journal_path) as inbox:
        return inbox.pending()


def _position(p: Position) -> dict:
    return {
        "symbol": p.symbol, "side": p.side.name, "qty": p.qty,
        "entry": _price(p.entry_price), "stop": _price(p.stop), "mark": _price(p.mark),
        "target": _price(p.target) if math.isfinite(p.target) else None,  # None: no take-profit
        "exit_at": _et(p.exit_at),
        "mark_at": _et(p.marked_at),
        "unrealized": _money(p.unrealized), "exit_requested": p.exit_requested,
    }


def _et(moment: datetime | None) -> str | None:
    return moment.astimezone(ET).strftime("%Y-%m-%d %H:%M ET") if moment else None


def _money(value: float) -> float:
    return round(value, 2)


def _price(value: float) -> float:
    return round(value, 4)  # slippage makes long float tails; they cost tokens and mean nothing
