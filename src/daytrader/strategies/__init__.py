"""Strategies turn bars into Signals. No I/O, no broker access, no LLM calls."""

from daytrader.strategies.base import Strategy
from daytrader.strategies.orb import OpeningRangeBreakout, OrbConfig

__all__ = ["OpeningRangeBreakout", "OrbConfig", "Strategy"]
