"""A broad, point-in-time stock universe for the daily strategies.

The first momentum run used 100 names picked in 2026 for being big, which favours momentum
by construction (HANDOFF_STRATEGIES.md 2.5). This builds the alternative:

1. ``stock_assets``: every US common stock Alpaca lists, active and delisted. ETFs, ETNs,
   funds, warrants, units, rights, preferreds and notes are dropped by exchange (NYSE Arca
   and Cboe list ETFs) and by name (a heuristic: the decisions are saved for review). OTC
   is kept on purpose: a company that fell from Nasdaq to OTC is exactly the loser a
   today's-winners list leaves out, and its listed years still count.
2. ``build_universe``: daily bars for all of them, in resumable batches. A stock is kept
   only if its 63-session median dollar volume ever reached ``min_dollar_volume``. That
   uses the whole period, but it only removes stocks that were never liquid enough to be
   chosen on any date, so it can't leak the future, provided the threshold is below the
   universe's cut-off on every month end. ``daytrader daily`` checks that.
3. The batches merge into one day-ordered CSV, streamed, plus a ``.json`` with how it
   was built.

Momentum's ``universe_size`` then picks the N most-traded stocks at each month end from
data up to that day.
"""

from __future__ import annotations

import heapq
import json
import re
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from daytrader.feeds import iter_csv, save_csv
from daytrader.models import Bar

ETF_EXCHANGES = frozenset({"ARCA", "NYSEARCA", "BATS", "CRYPTO"})
SYMBOL = re.compile(r"^[A-Z]{1,5}(\.[AB])?$")  # BRK.B yes; ABC.WS, ABC.U, ABC/PR no
NOT_A_STOCK = re.compile(
    r"\b(ETFs?|ETNs?|Funds?|Notes?|Warrants?|Units?|Rights?|Preferred|Debentures?|Acquisition Corp)\b"
    r"|ProShares|iShares|SPDR|Direxion|VanEck|Vanguard|WisdomTree|Global X|First Trust|GraniteShares"
    r"|MicroSectors|iPath|VelocityShares|Grayscale|Invesco QQQ|Invesco DB|Select Sector|\b[1-9]x\b",
    re.IGNORECASE,
)
WINDOW = 63  # sessions, as momentum's liquidity measure
ALWAYS = ("SPY",)  # the trend strategy's symbol, kept whatever the filters say
MAX_OPEN = 200  # files merged at once (macOS allows 256 open files by default)


@dataclass(frozen=True, slots=True)
class Decision:
    symbol: str
    name: str
    exchange: str
    status: str
    reason: str  # "" when kept
    listings: int = 1  # Alpaca assets under this ticker: > 1 means a reused ticker

    @property
    def kept(self) -> bool:
        return not self.reason


def stock_assets(assets: Iterable[Mapping], always: Sequence[str] = ALWAYS) -> list[Decision]:
    """One decision per symbol, sorted by symbol. A reused ticker is kept if ANY of its
    listings is a stock: a delisted common stock must not vanish because an ETF took its
    ticker later (the audit's case). Bars are fetched by ticker, so such a symbol's history
    can join two issuers; ``listings`` > 1 marks it for review (unresolved: Alpaca gives no
    dates per listing)."""
    by_symbol: dict[str, list[Decision]] = {}
    for asset in assets:
        symbol, name = str(asset.get("symbol", "")), str(asset.get("name") or "")
        exchange, status = str(asset.get("exchange", "")), str(asset.get("status", ""))
        reason = ""
        if symbol in always:
            reason = ""
        elif not SYMBOL.match(symbol):
            reason = "symbol"
        elif exchange in ETF_EXCHANGES:
            reason = f"exchange {exchange}"
        elif match := NOT_A_STOCK.search(name):
            reason = f"name: {match.group(0)}"
        if symbol:
            by_symbol.setdefault(symbol, []).append(Decision(symbol, name, exchange, status, reason))
    decisions = []
    for symbol in sorted(by_symbol):
        listings = by_symbol[symbol]
        kept = [d for d in listings if d.kept]
        best = (kept or listings)
        best = sorted(best, key=lambda d: d.status != "active")[0]  # an active one first, then the first seen
        decisions.append(Decision(best.symbol, best.name, best.exchange, best.status, best.reason, len(listings)))
    return decisions


def ever_liquid(bars: Sequence[Bar], threshold: float, window: int = WINDOW) -> bool:
    """Did the median close x volume of any ``window`` consecutive bars reach ``threshold``?"""
    dollars = [b.close * b.volume for b in bars]
    if sum(d >= threshold for d in dollars) < window // 2 + 1:  # a median needs half the window above
        return False
    return any(statistics.median(dollars[i - window : i]) >= threshold for i in range(window, len(dollars) + 1))


Fetch = Callable[[list[str], Callable[[str, ValueError], None]], list[Bar]]  # (symbols, on_bad_bar)
PLAN_FORMAT = 2  # 2: bars carry raw_close (as-traded) next to the adjusted prices


def build_universe(
    fetch: Fetch,
    symbols: Sequence[str],
    out: Path,
    *,
    min_dollar_volume: float,
    meta: Mapping[str, object],
    fetch_raw: Fetch | None = None,
    batch_size: int = 100,
    always: Sequence[str] = ALWAYS,
    progress: Callable[[str], None] = print,
) -> dict[str, object]:
    """Fetch ``symbols`` in batches into ``<out stem>.parts/`` (rerun to resume: finished
    batches are skipped), keep the ever-liquid ones, merge into ``out`` in day order and
    write ``out`` with a ``.json`` suffix. Returns that summary.

    ``fetch_raw`` (unadjusted bars) is called for the kept symbols only; each bar's
    ``raw_close`` becomes the as-traded close for price floors. ``out`` is written to a
    temporary file and renamed, and the ``.json`` (with the file's size) last: a file
    without its manifest, or of another size, is incomplete."""
    if batch_size < 1 or min_dollar_volume <= 0:
        raise ValueError("batch_size must be >= 1 and min_dollar_volume > 0")
    batches = [list(symbols[i : i + batch_size]) for i in range(0, len(symbols), batch_size)]
    parts = out.with_name(out.stem + ".parts")
    parts.mkdir(parents=True, exist_ok=True)
    plan = {**meta, "min_dollar_volume": min_dollar_volume, "batch_size": batch_size, "symbols": list(symbols),
            "format": PLAN_FORMAT, "raw_close": fetch_raw is not None}
    _same_plan(parts / "plan.json", plan)
    for n, batch in enumerate(batches):
        done = parts / f"batch_{n:04d}.json"
        if done.exists():
            continue
        bad: list[str] = []
        bars = fetch(batch, lambda symbol, exc: bad.append(f"{symbol}: {exc}"))
        by_symbol: dict[str, list[Bar]] = {}
        for bar in bars:
            by_symbol.setdefault(bar.symbol, []).append(bar)
        kept = sorted(s for s, b in by_symbol.items() if s in always or ever_liquid(b, min_dollar_volume))
        kept_set = set(kept)
        raw = {}
        if fetch_raw is not None and kept:
            raw = {(b.symbol, b.ts): b.close for b in fetch_raw(kept, lambda symbol, exc: bad.append(f"{symbol} raw: {exc}"))}
        out_bars = (replace(b, raw_close=raw.get((b.symbol, b.ts))) if raw else b for b in bars if b.symbol in kept_set)
        rows = save_csv(out_bars, parts / f".batch_{n:04d}.tmp")
        (parts / f".batch_{n:04d}.tmp").replace(parts / f"batch_{n:04d}.csv")
        done.write_text(json.dumps({"symbols": batch, "with_bars": len(by_symbol), "kept": kept, "bars": rows, "bad_bars": bad}))
        progress(f"batch {n + 1}/{len(batches)}: {len(by_symbol)} of {len(batch)} with bars, kept {len(kept)} ({rows} bars)")
    summaries = [json.loads((parts / f"batch_{n:04d}.json").read_text()) for n in range(len(batches))]
    out.with_suffix(".json").unlink(missing_ok=True)  # no manifest while the file is being replaced
    staging = out.with_name(f".{out.name}.tmp")
    rows = _merge([parts / f"batch_{n:04d}.csv" for n in range(len(batches))], staging)
    staging.replace(out)
    summary = {
        **meta,
        "min_dollar_volume": min_dollar_volume,
        "symbols_requested": len(symbols),
        "symbols_with_bars": sum(s["with_bars"] for s in summaries),
        "symbols_kept": sum(len(s["kept"]) for s in summaries),
        "bars": rows,
        "bad_bars": [b for s in summaries for b in s["bad_bars"]],
        "raw_close": fetch_raw is not None,
        "bytes": out.stat().st_size,
    }
    out.with_suffix(".json").write_text(json.dumps(summary, indent=2, default=str))
    return summary


def load_meta(data: Path) -> dict | None:
    """The ``.json`` written next to a universe CSV, or None for a plain fetch. Raises if
    the CSV isn't the file the manifest describes (an interrupted or edited build)."""
    path = data.with_suffix(".json")
    if not path.is_file():
        return None
    meta = json.loads(path.read_text())
    if "bytes" in meta and meta["bytes"] != data.stat().st_size:
        raise ValueError(f"{data} is {data.stat().st_size} bytes, its manifest says {meta['bytes']}: rebuild it")
    return meta


def _merge(files: list[Path], out: Path) -> int:
    """Merge day-ordered CSVs into ``out``, never opening more than MAX_OPEN at once."""
    if len(files) > MAX_OPEN:
        groups = [files[i : i + MAX_OPEN] for i in range(0, len(files), MAX_OPEN)]
        files = [out.with_name(f".{out.stem}.merge{n}.csv") for n in range(len(groups))]
        for group, merged in zip(groups, files, strict=True):
            _merge(group, merged)
    rows = save_csv(heapq.merge(*(iter_csv(f) for f in files), key=lambda b: (b.ts, b.symbol)), out)
    for f in files:
        if f.name.startswith(f".{out.stem}.merge"):
            f.unlink()
    return rows


def _same_plan(path: Path, plan: Mapping[str, object]) -> None:
    text = json.dumps(plan, sort_keys=True, default=str)
    if path.exists() and path.read_text() != text:
        raise ValueError(f"{path.parent} holds batches from different settings or symbols; delete it or use another --out")
    path.write_text(text)
