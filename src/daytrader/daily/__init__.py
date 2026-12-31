"""Daily (multi-day holding) research: a portfolio simulator and its strategies."""

from daytrader.daily.portfolio import DailyResult, History, compare_daily, format_stats, simulate, stats
from daytrader.daily.strategies import DAILY_STRATEGIES, Momentum, MomentumConfig, Trend, TrendConfig, build, month_end
from daytrader.daily.universe import load_meta

__all__ = [
    "DAILY_STRATEGIES", "DailyResult", "History", "Momentum", "MomentumConfig", "Trend", "TrendConfig",
    "build", "compare_daily", "format_stats", "load_meta", "month_end", "simulate", "stats",
]
