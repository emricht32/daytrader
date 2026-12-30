"""Load settings from TOML. Unknown keys and wrongly typed values are errors: a typo
must never silently fall back to a default, or flip, a risk limit. Value ranges are
checked by each config dataclass itself."""

from __future__ import annotations

import os
import tomllib
import typing
from collections.abc import Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import time
from pathlib import Path

from daytrader.brokers.paper import PaperConfig
from daytrader.risk import RiskConfig
from daytrader.strategies import (
    STRATEGIES, BigPrintMomentumConfig, BurstScalpConfig, OrbConfig, ParticipationMomentumConfig, RvolOrbConfig, SlotMomentumConfig,
    SpyMomentumConfig,
)


@dataclass(frozen=True, slots=True)
class Settings:
    """One field per ``STRATEGIES`` key holds that strategy's settings; ``strategy`` names
    the one that runs."""

    paper: PaperConfig = field(default_factory=PaperConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    strategy: str = "orb"
    orb: OrbConfig = field(default_factory=OrbConfig)
    spy_momentum: SpyMomentumConfig = field(default_factory=SpyMomentumConfig)
    rvol_orb: RvolOrbConfig = field(default_factory=RvolOrbConfig)
    slot_momentum: SlotMomentumConfig = field(default_factory=SlotMomentumConfig)
    participation_momentum: ParticipationMomentumConfig = field(default_factory=ParticipationMomentumConfig)
    big_print_momentum: BigPrintMomentumConfig = field(default_factory=BigPrintMomentumConfig)
    burst_scalp: BurstScalpConfig = field(default_factory=BurstScalpConfig)

    def __post_init__(self) -> None:
        if self.strategy not in STRATEGIES:
            raise ValueError(f"strategy: expected one of {sorted(STRATEGIES)}, got {self.strategy!r}")

    @property
    def active_config(self) -> object:
        return getattr(self, self.strategy)

    def with_active_config(self, config: object) -> Settings:
        return replace(self, **{self.strategy: config})


def load_settings(path: Path | None) -> Settings:
    if path is None:
        return Settings()
    with path.open("rb") as handle:
        raw = tomllib.load(handle)
    _reject_unknown(raw, {"paper", "risk", "strategy"}, str(path))
    strategy = raw.get("strategy", {})
    _reject_unknown(strategy, {"name", *STRATEGIES}, "[strategy]")
    return Settings(
        paper=_build(PaperConfig, raw.get("paper", {})),
        risk=_build(RiskConfig, raw.get("risk", {})),
        strategy=_coerce("[strategy].name", str, strategy.get("name", "orb")),
        **{name: _build(spec.config, strategy.get(name, {})) for name, spec in STRATEGIES.items()},
    )


def apply_overrides(settings: Settings, specs: Sequence[str]) -> Settings:
    """``--set`` values on top of ``settings``, e.g. ``risk.flatten_at=15:59`` or
    ``strategy.spy_momentum.require_positive_morning=false``. Each value is read as a TOML
    value, else as a bare string, then checked exactly like the TOML file (so ``5x`` for
    an integer is still an error, not a string)."""
    for spec in specs:
        path, sep, text = spec.partition("=")
        *section, key = path.strip().split(".")
        try:
            value = toml_value(text)
        except ValueError:
            value = text.strip()
        section = ".".join(section)
        name = section.removeprefix("strategy.") if section.startswith("strategy.") else section
        if sep and section in {"paper", "risk"} | {f"strategy.{s}" for s in STRATEGIES}:
            settings = replace(settings, **{name: override(getattr(settings, name), {key: value})})
        elif sep and section == "strategy" and key == "name":
            settings = replace(settings, strategy=_coerce("strategy.name", str, value))
        else:
            raise ValueError(f"--set {spec!r}: expected paper.KEY=V, risk.KEY=V, strategy.name=V or strategy.NAME.KEY=V")
    return settings


def toml_value(text: str) -> object:
    """One TOML value (``3``, ``1.5``, ``true``, ``"SPY"``); ValueError if it isn't one."""
    try:
        return tomllib.loads(f"v = {text.strip()}")["v"]
    except tomllib.TOMLDecodeError:
        raise ValueError(f"{text.strip()!r} is not a TOML value") from None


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


def override[T](config: T, table: dict) -> T:
    """``config`` with ``table``'s values, under the same checks as the TOML file: unknown
    keys, wrong types and out-of-range values are errors."""
    cls = type(config)
    _reject_unknown(table, {f.name for f in fields(cls)}, cls.__name__)
    hints = typing.get_type_hints(cls)
    return replace(config, **{key: _coerce(f"{cls.__name__}.{key}", hints[key], value) for key, value in table.items()})


def _build[T](cls: type[T], table: dict) -> T:
    return override(cls(), table)


def _coerce(key: str, hint: object, value: object) -> object:
    """Strict TOML -> Python. No truthiness, no str->number, no bool-as-int."""
    if hint is time:
        parsed = value if isinstance(value, time) else time.fromisoformat(value) if isinstance(value, str) else None
        if parsed is None or parsed.tzinfo is not None:
            raise ValueError(f"{key}: expected a plain ET wall time like \"15:55\", got {value!r}")
        return parsed
    if typing.get_origin(hint) is frozenset:
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return frozenset(v.upper() for v in value)
        raise ValueError(f"{key}: expected an array of strings like [\"AAPL\"], got {value!r}")
    if hint is bool:
        ok = isinstance(value, bool)
    elif hint is str:
        ok = isinstance(value, str)
    elif hint is int:
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif hint is float:
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        value = float(value) if ok else value
    else:
        raise TypeError(f"{key}: no TOML coercion for {hint!r}")  # new field type: add a rule
    if not ok:
        raise ValueError(f"{key}: expected {hint.__name__}, got {type(value).__name__} {value!r}")
    return value


def _reject_unknown(table: dict, allowed: set[str], where: str) -> None:
    unknown = set(table) - allowed
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
