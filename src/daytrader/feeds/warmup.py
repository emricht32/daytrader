"""History for a live session: the sessions before today, fetched once and cached, so a
strategy's lookbacks (rvol_orb's 20-session opening volume, its prior close) are full on
the first live minute instead of after 20 days of paper trading.

Bars come from the same feed as the live stream: an RVOL or dollar-volume threshold must
compare like with like (IEX volume is a few percent of the consolidated SIP tape). They
are stored in a ``BarStore`` under ``directory`` (one symbol at a time, streamed back in
time order), so a restart the same day reuses them, and stores from earlier days are
deleted. The cache can hold symbols an earlier run asked for: ``replay`` gives back only
the current list's, so a cross-sectional strategy never ranks a symbol it won't trade.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, time
from pathlib import Path

from daytrader.feeds.store import BarStore
from daytrader.market import ET, business_days_back
from daytrader.models import Bar

Fetch = Callable[[list[str], datetime, datetime], Iterable[Bar]]  # (symbols, start, end exclusive)


def warmup_store(
    fetch: Fetch,
    symbols: Sequence[str],
    *,
    today: date,
    sessions: int,
    feed: str,
    adjustment: str,
    directory: Path,
    progress: Callable[[str], None] = print,
) -> BarStore:
    """The ``sessions`` trading days before ``today`` for ``symbols``, in a store under
    ``directory``. Symbols already fetched today are not fetched again."""
    if sessions < 1:
        raise ValueError("sessions must be >= 1")
    first, last = business_days_back(today, sessions), business_days_back(today, 1)
    path = directory / f"warmup_{feed}_{adjustment}_{first}_{last}.db"
    for stale in directory.glob("warmup_*.db"):
        if stale != path:
            stale.unlink()
    store = BarStore.create(path, feed=feed, adjustment=adjustment, start=first, end=last)
    try:
        stored = store.symbols()
        missing = [s for s in symbols if s not in stored]
        if missing:
            progress(f"warm-up: fetching {first}..{last} ({sessions} sessions, {feed}) for {len(missing)} symbol(s)")
        start, end = datetime.combine(first, time(0), ET), datetime.combine(today, time(0), ET)
        for n, symbol in enumerate(missing, start=1):
            count = store.add(symbol, fetch([symbol], start, end))
            if n % 10 == 0 or n == len(missing):
                progress(f"warm-up: {n}/{len(missing)} symbols ({symbol}: {count} bars)")
    except BaseException:
        store.close()
        raise
    return store



def replay(store: BarStore, symbols: Iterable[str]) -> Iterable[Bar]:
    """The store's bars for ``symbols`` only, in (time, symbol) order."""
    wanted = frozenset(symbols)
    return (b for b in store.bars() if b.symbol in wanted)
