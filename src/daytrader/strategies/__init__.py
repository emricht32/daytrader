"""Strategies turn bars into Signals. No I/O, no broker access, no LLM calls.

``STRATEGIES`` names every strategy the bot can run: ``[strategy] name = "<key>"`` in the
TOML picks one, and ``[strategy.<key>]`` holds its settings (a ``Settings`` field of the
same name). ``build(config, excluded)`` makes a fresh instance; ``excluded`` is the risk
layer's never-trade list, so ranking strategies don't waste a slot on a name risk rejects.
``benchmark`` is the (setting, value) that turns a research strategy into its control: the
same strategy minus the idea being tested. It is never a tuning knob (``parse_grid``
refuses it); ``--paired`` runs both arms on the same days and compares them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from daytrader.strategies.base import PerSymbol, Strategy
from daytrader.strategies.big_print_momentum import BigPrintMomentum, BigPrintMomentumConfig
from daytrader.strategies.burst_scalp import BurstScalp, BurstScalpConfig
from daytrader.strategies.orb import OpeningRangeBreakout, OrbConfig
from daytrader.strategies.participation_momentum import ParticipationMomentum, ParticipationMomentumConfig
from daytrader.strategies.rvol_orb import RvolOrb, RvolOrbConfig
from daytrader.strategies.slot_momentum import SlotMomentum, SlotMomentumConfig
from daytrader.strategies.spy_momentum import SpyLastHalfHour, SpyMomentumConfig


@dataclass(frozen=True, slots=True)
class StrategySpec:
    config: type
    build: Callable[[Any, frozenset[str]], Strategy]
    benchmark: tuple[str, object] | None = None


def benchmark_switch(config: object) -> tuple[str, object] | None:
    """The benchmark (setting, value) of ``config``'s strategy; None: it has no benchmark."""
    return next((spec.benchmark for spec in STRATEGIES.values() if isinstance(config, spec.config)), None)


STRATEGIES: dict[str, StrategySpec] = {
    "orb": StrategySpec(OrbConfig, lambda config, excluded: OpeningRangeBreakout(config)),
    "spy_momentum": StrategySpec(
        SpyMomentumConfig, lambda config, excluded: SpyLastHalfHour(config), ("require_positive_morning", False)
    ),
    "rvol_orb": StrategySpec(RvolOrbConfig, RvolOrb, ("volume_filter", False)),
    "slot_momentum": StrategySpec(SlotMomentumConfig, SlotMomentum, ("benchmark", True)),
    "participation_momentum": StrategySpec(
        ParticipationMomentumConfig, ParticipationMomentum, ("participation_filter", False)
    ),
    "big_print_momentum": StrategySpec(BigPrintMomentumConfig, BigPrintMomentum, ("size_filter", False)),
    "burst_scalp": StrategySpec(BurstScalpConfig, BurstScalp, ("burst_filter", False)),
}

__all__ = [
    "STRATEGIES", "BigPrintMomentum", "BigPrintMomentumConfig", "BurstScalp", "BurstScalpConfig", "OpeningRangeBreakout", "OrbConfig",
    "ParticipationMomentum", "ParticipationMomentumConfig",
    "PerSymbol", "RvolOrb", "RvolOrbConfig", "SlotMomentum", "SlotMomentumConfig", "SpyLastHalfHour",
    "SpyMomentumConfig", "Strategy", "StrategySpec", "benchmark_switch",
]
