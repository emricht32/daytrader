"""Historical bars from CSV: timestamp,symbol,open,high,low,close[,volume,trades,vwap,raw_close].

Timestamps are ISO 8601 bar *start* times. Naive timestamps are treated as US/Eastern.
``trades``, ``vwap`` and ``raw_close`` are optional: a missing column or an empty cell means
unknown.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from daytrader.market import ET
from daytrader.models import Bar

REQUIRED_COLUMNS = ("timestamp", "symbol", "open", "high", "low", "close")
COLUMNS = (*REQUIRED_COLUMNS, "volume", "trades", "vwap", "raw_close")


def load_csv(path: Path) -> list[Bar]:
    bars = list(iter_csv(path))
    bars.sort(key=lambda bar: (bar.ts, bar.symbol))
    return bars


def iter_csv(path: Path) -> Iterator[Bar]:
    """The file's bars one at a time, in file order (``load_csv`` sorts; this doesn't).
    For files too big to hold in memory that are already in time order."""
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        missing = set(REQUIRED_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        for line, row in enumerate(reader, start=2):  # line 1 is the header
            try:
                bar = _parse(row)
            except ValueError as exc:
                raise ValueError(f"{path}:{line}: {exc}") from None
            yield bar


def save_csv(bars: Iterable[Bar], path: Path) -> int:
    """Write bars in the format ``load_csv`` reads. Returns the row count."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for bar in bars:
            writer.writerow((
                bar.ts.isoformat(), bar.symbol, bar.open, bar.high, bar.low, bar.close, bar.volume,
                "" if bar.trades is None else bar.trades, "" if bar.vwap is None else bar.vwap,
                "" if bar.raw_close is None else bar.raw_close,
            ))
            count += 1
    return count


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
        trades=int(trades) if (trades := (row.get("trades") or "").strip()) else None,
        vwap=float(vwap) if (vwap := (row.get("vwap") or "").strip()) else None,
        raw_close=float(raw) if (raw := (row.get("raw_close") or "").strip()) else None,
    )
