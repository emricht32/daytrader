"""Historical bars from CSV: timestamp,symbol,open,high,low,close[,volume].

Timestamps are ISO 8601 bar *start* times. Naive timestamps are treated as US/Eastern.
"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from daytrader.market import ET
from daytrader.models import Bar

REQUIRED_COLUMNS = ("timestamp", "symbol", "open", "high", "low", "close")


def load_csv(path: Path) -> list[Bar]:
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        missing = set(REQUIRED_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        bars = [_parse(row) for row in reader]
    bars.sort(key=lambda bar: (bar.ts, bar.symbol))
    return bars


def _parse(row: dict[str, str]) -> Bar:
    ts = datetime.fromisoformat(row["timestamp"])
    ts = ts.replace(tzinfo=ET) if ts.tzinfo is None else ts.astimezone(ET)
    return Bar(
        symbol=row["symbol"].strip().upper(),
        ts=ts,
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row.get("volume") or 0),
    )
