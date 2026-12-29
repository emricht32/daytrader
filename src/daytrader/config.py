"""Load settings from TOML. Unknown keys are errors: a typo must never silently
fall back to a default risk limit."""

from __future__ import annotations

import os
import tomllib
import typing
from dataclasses import dataclass, field, fields
from datetime import time
from pathlib import Path

from daytrader.brokers.paper import PaperConfig
from daytrader.risk import RiskConfig
from daytrader.strategies.orb import OrbConfig


@dataclass(frozen=True, slots=True)
class Settings:
    paper: PaperConfig = field(default_factory=PaperConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    orb: OrbConfig = field(default_factory=OrbConfig)


def load_settings(path: Path | None) -> Settings:
    if path is None:
        return Settings()
    with path.open("rb") as handle:
        raw = tomllib.load(handle)
    _reject_unknown(raw, {"paper", "risk", "strategy"}, str(path))
    strategy = raw.get("strategy", {})
    _reject_unknown(strategy, {"orb"}, "[strategy]")
    return Settings(
        paper=_build(PaperConfig, raw.get("paper", {})),
        risk=_build(RiskConfig, raw.get("risk", {})),
        orb=_build(OrbConfig, strategy.get("orb", {})),
    )


def load_dotenv(path: Path) -> None:
    """Minimal KEY=VALUE loader for secrets. Variables already in the environment win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _build[T](cls: type[T], table: dict) -> T:
    names = {f.name for f in fields(cls)}
    _reject_unknown(table, names, cls.__name__)
    hints = typing.get_type_hints(cls)
    return cls(**{key: _coerce(hints[key], value) for key, value in table.items()})


def _coerce(hint: object, value: object) -> object:
    if hint is time:
        return time.fromisoformat(str(value))
    if typing.get_origin(hint) is frozenset:
        return frozenset(str(v).upper() for v in value)
    return value


def _reject_unknown(table: dict, allowed: set[str], where: str) -> None:
    unknown = set(table) - allowed
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
