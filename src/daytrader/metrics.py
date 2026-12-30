"""Performance stats plus a blunt go/no-go verdict."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from daytrader.models import Trade

MIN_TRADES = 100
MIN_PROFIT_FACTOR = 1.3


@dataclass(frozen=True, slots=True)
class Report:
    """Stats over CLOSED trades, plus what the stats can't see. Any unresolved position or
    late held-symbol bar makes the run INCOMPLETE: its true P&L is unknown."""

    trades: int
    win_rate: float
    net_pnl: float  # closed trades only
    return_pct: float
    profit_factor: float
    avg_r: float
    expectancy: float  # average $ per trade
    closed_drawdown: float  # peak-to-trough of CLOSED-trade equity; open losses that recover are invisible
    closed_drawdown_pct: float
    unresolved: int = 0  # positions still open at the end: exposure the P&L excludes
    late_held_bars: int = 0  # ignored bars that could have changed a held position's outcome


def summarize(trades: Sequence[Trade], starting_equity: float, *, unresolved: int = 0, late_held_bars: int = 0) -> Report:
    pnls = [t.pnl for t in sorted(trades, key=lambda t: t.closed_at)]
    count = len(pnls)
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = -sum(p for p in pnls if p < 0)
    drawdown, drawdown_pct = _closed_drawdown(pnls, starting_equity)
    return Report(
        trades=count,
        win_rate=sum(p > 0 for p in pnls) / count if count else 0.0,
        net_pnl=sum(pnls),
        return_pct=sum(pnls) / starting_equity * 100,
        profit_factor=gross_profit / gross_loss if gross_loss else (math.inf if gross_profit else 0.0),
        avg_r=sum(t.r_multiple for t in trades) / count if count else 0.0,
        expectancy=sum(pnls) / count if count else 0.0,
        closed_drawdown=drawdown,
        closed_drawdown_pct=drawdown_pct,
        unresolved=unresolved,
        late_held_bars=late_held_bars,
    )


def verdict(report: Report) -> str:
    if report.unresolved or report.late_held_bars:
        return (
            f"INCOMPLETE: {report.unresolved} unresolved position(s), {report.late_held_bars} late "
            "held-symbol bar(s). True P&L unknown; fix the data before judging."
        )
    if report.trades < MIN_TRADES:
        return f"NOT ENOUGH DATA: {report.trades} trades, need {MIN_TRADES}+ before trusting anything."
    if report.expectancy <= 0 or report.profit_factor < MIN_PROFIT_FACTOR:
        return f"NO-GO: needs positive expectancy and profit factor >= {MIN_PROFIT_FACTOR}."
    return (
        "GO (absolute) for paper trading. Not live trading: paper results have to confirm this first. "
        "Absolute only: it says nothing about beating a benchmark (run --paired)."
    )


def format_report(report: Report, rejections: Counter[str] | None = None) -> str:
    lines = [
        f"Trades          {report.trades}",
        f"Win rate        {report.win_rate:.1%}",
        f"Closed P&L      ${report.net_pnl:,.2f} ({report.return_pct:+.2f}%)",
        f"Profit factor   {report.profit_factor:.2f}",
        f"Avg R           {report.avg_r:+.2f}",
        f"Expectancy      ${report.expectancy:,.2f} / trade",
        f"Closed-trade DD ${report.closed_drawdown:,.2f} ({report.closed_drawdown_pct:.2f}%)",
    ]
    if rejections:
        lines.append("Risk rejections " + ", ".join(f"{reason}: {n}" for reason, n in rejections.most_common()))
    lines.append(f"Verdict         {verdict(report)}")
    return "\n".join(lines)


def _closed_drawdown(pnls: Sequence[float], starting_equity: float) -> tuple[float, float]:
    equity = peak = starting_equity
    worst = worst_pct = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        worst = max(worst, peak - equity)
        worst_pct = max(worst_pct, (peak - equity) / peak * 100)
    return worst, worst_pct
