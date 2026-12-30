"""Strategies turn bars into Signals. No I/O, no broker access, no LLM calls.

``STRATEGIES`` names every strategy the bot can run: ``[strategy] name = "<key>"`` in the
TOML picks one, and ``[strategy.<key>]`` holds its settings (a ``Settings`` field of the
same name). ``build(config, excluded)`` makes a fresh instance; ``excluded`` is the risk
layer's never-trade list, so ranking strategies don't waste a slot on a name risk rejects.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from daytrader.strategies.base import PerSymbol, Strategy
from daytrader.strategies.orb import OpeningRangeBreakout, OrbConfig
from daytrader.strategies.participation_momentum import ParticipationMomentum, ParticipationMomentumConfig
from daytrader.strategies.rvol_orb import RvolOrb, RvolOrbConfig
from daytrader.strategies.slot_momentum import SlotMomentum, SlotMomentumConfig
from daytrader.strategies.spy_momentum import SpyLastHalfHour, SpyMomentumConfig


@dataclass(frozen=True, slots=True)
class StrategySpec:
    config: type
    build: Callable[[Any, frozenset[str]], Strategy]


STRATEGIES: dict[str, StrategySpec] = {
    "orb": StrategySpec(OrbConfig, lambda config, excluded: OpeningRangeBreakout(config)),
    "spy_momentum": StrategySpec(SpyMomentumConfig, lambda config, excluded: SpyLastHalfHour(config)),
    "rvol_orb": StrategySpec(RvolOrbConfig, RvolOrb),
    "slot_momentum": StrategySpec(SlotMomentumConfig, SlotMomentum),
    "participation_momentum": StrategySpec(ParticipationMomentumConfig, ParticipationMomentum),
}

__all__ = [
    "STRATEGIES", "OpeningRangeBreakout", "OrbConfig", "ParticipationMomentum", "ParticipationMomentumConfig",
    "PerSymbol", "RvolOrb", "RvolOrbConfig", "SlotMomentum", "SlotMomentumConfig", "SpyLastHalfHour",
    "SpyMomentumConfig", "Strategy", "StrategySpec",
]
