"""Built-in paper broker. Powers both backtests and paper trading."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime

from daytrader.models import AccountSnapshot, Bar, BracketOrder, Position, Side, Trade, check

TICK = 0.01  # US stocks priced >= $1


@dataclass(frozen=True, slots=True)
class PaperConfig:
    starting_cash: float = 25_000.0
    slippage_bps: float = 2.0  # paid on every market fill, per side
    commission_per_share: float = 0.0

    def __post_init__(self) -> None:
        check("starting_cash", self.starting_cash, self.starting_cash > 0, "> 0")
        check("slippage_bps", self.slippage_bps, self.slippage_bps >= 0, ">= 0")
        check("commission_per_share", self.commission_per_share, self.commission_per_share >= 0, ">= 0")


class PaperBroker:
    """Simulates a broker that holds bracket orders on its side.

    The fill model aims to be pessimistic, because optimistic backtests lose real money:
    - Entries fill at the NEXT bar's open (you can't trade the close you just saw), and
      only on a bar starting before the order's ``expires_at``; otherwise it's canceled.
      A limit entry fills at the open (plus slippage) capped at the limit, or later in
      the bar at the limit if price trades through it; otherwise it keeps waiting.
    - Flatten requests are market exits that fill at that symbol's NEXT bar's open, never
      at a remembered (possibly stale) price. No next bar = still open (unresolved).
    - Market fills (entry, stop, flatten) pay slippage. Take-profit limits don't.
    - Resting limits (take-profit, an entry limit below the open) fill only when price
      trades THROUGH them by a tick: a print exactly at your price may not include you.
    - An entry filled INSIDE a bar (a resting limit, not at the open) can't use that bar's
      open or favorable extreme to exit: they may have printed before the fill. Only its
      stop can trigger there; the stop lies beyond the fill, so it was reached after it.
    - If one bar touches both stop and target, the stop wins.
    - Gaps through a level fill at the open, not at the level.

    ``positions`` restores open positions after a restart. Their entry commission must
    already be deducted from ``config.starting_cash`` (it was paid when they opened).
    """

    def __init__(self, config: PaperConfig = PaperConfig(), positions: Iterable[Position] = ()) -> None:
        self._config = config
        self._realized = config.starting_cash
        self._positions: dict[str, Position] = {p.symbol: p for p in positions}
        self._pending: dict[str, BracketOrder] = {}
        self._closed: list[Trade] = []
        self._canceled: list[tuple[BracketOrder, str]] = []
        self._order_seq = 0

    # -- Broker protocol ---------------------------------------------------

    def account(self) -> AccountSnapshot:
        return AccountSnapshot(
            equity=self._realized + sum(p.unrealized for p in self._positions.values()),
            open_symbols=frozenset(self._positions) | frozenset(self._pending),
            fee_per_share=self._config.commission_per_share,
        )

    def positions(self) -> list[Position]:
        return list(self._positions.values())

    def submit_bracket(self, order: BracketOrder) -> str:
        if order.qty < 1:
            raise ValueError(f"qty must be >= 1, got {order.qty}")
        if order.symbol in self._positions or order.symbol in self._pending:
            raise ValueError(f"{order.symbol} already has an open position or pending entry")
        self._pending[order.symbol] = order
        self._order_seq += 1
        return f"paper-{self._order_seq}"

    def cancel_entries(self, reason: str) -> int:
        canceled = list(self._pending.values())
        self._canceled += [(order, reason) for order in canceled]
        self._pending.clear()
        return len(canceled)

    def flatten_all(self, reason: str, at: datetime) -> int:
        canceled = self.cancel_entries(reason)
        return canceled + sum(self.request_exit(symbol, reason, at) for symbol in list(self._positions))

    def request_exit(self, symbol: str, reason: str, at: datetime) -> bool:
        position = self._positions.get(symbol)
        if position is None or position.exit_requested is not None:
            return False  # first reason wins: the audit trail keeps WHY it was asked
        self._positions[symbol] = replace(position, exit_requested=reason, exit_requested_at=at)
        return True

    def drain_closed_trades(self) -> list[Trade]:
        closed, self._closed = self._closed, []
        return closed

    def drain_canceled_entries(self) -> list[tuple[BracketOrder, str]]:
        canceled, self._canceled = self._canceled, []
        return canceled

    def cancel_expired(self, now: datetime) -> None:
        for symbol, order in list(self._pending.items()):
            if _expired(order, now):
                del self._pending[symbol]
                self._canceled.append((order, "expired"))

    # -- BarDriven ---------------------------------------------------------

    def process_bar(self, bar: Bar) -> None:
        opened_inside_bar = False
        order = self._pending.pop(bar.symbol, None)
        if order is not None:
            if _expired(order, bar.ts):
                self._canceled.append((order, "expired"))
            elif (fill := self._entry_fill(order, bar)) is not None:
                price, at_open = fill
                self._open(order, bar, price)
                opened_inside_bar = not at_open
            else:
                self._pending[bar.symbol] = order  # limit not reached: keep waiting
        position = self._positions.get(bar.symbol)
        if position is None:
            return
        if _exit_due(position, bar.ts):  # the resting stop fires first if the open gaps through it
            hit = _stop_gap(position, bar) or (bar.open, position.exit_requested, True)
        elif opened_inside_bar:  # the high/low may have come before the fill: only the close is known to be after
            hit = _stop_hit(position, bar) or _target_after_fill(position, bar)
        else:
            hit = _exit_hit(position, bar)
        if hit is None:
            self._positions[bar.symbol] = replace(position, mark=bar.close, marked_at=bar.end)
        else:
            price, reason, market = hit
            self._close(position, price, bar.ts, reason, market=market)

    # -- internals ---------------------------------------------------------

    def _entry_fill(self, order: BracketOrder, bar: Bar) -> tuple[float, bool] | None:
        """(price, filled_at_open), or None if the entry doesn't fill on this bar."""
        sign = order.side.sign
        market = self._slip(bar.open, buying=order.side is Side.LONG)
        if order.limit is None:
            return market, True
        if (order.limit - bar.open) * sign >= 0:  # marketable at the open
            return (market if (order.limit - market) * sign >= 0 else order.limit), True
        extreme = bar.low if sign > 0 else bar.high
        return (order.limit, False) if _through(extreme, order.limit, -sign) else None

    def _open(self, order: BracketOrder, bar: Bar, price: float) -> None:
        commission = order.qty * self._config.commission_per_share
        self._realized -= commission
        self._positions[order.symbol] = Position(
            symbol=order.symbol,
            side=order.side,
            qty=order.qty,
            entry_price=price,
            stop=order.stop,
            target=order.target if order.target_r is None else price + order.target_r * (price - order.stop),
            opened_at=bar.ts,
            mark=bar.close,
            entry_commission=commission,
            marked_at=bar.end,
            exit_at=order.exit_at,
        )

    def _close(self, position: Position, price: float, ts: datetime, reason: str, *, market: bool) -> None:
        if market:
            price = self._slip(price, buying=position.side is Side.SHORT)
        exit_commission = position.qty * self._config.commission_per_share
        trade = Trade(
            symbol=position.symbol,
            side=position.side,
            qty=position.qty,
            entry_price=position.entry_price,
            exit_price=price,
            stop=position.stop,
            opened_at=position.opened_at,
            closed_at=ts,
            exit_reason=reason,
            commission=position.entry_commission + exit_commission,
        )
        # Entry commission was already booked at open.
        self._realized += trade.pnl + position.entry_commission
        del self._positions[position.symbol]
        self._closed.append(trade)

    def _slip(self, price: float, *, buying: bool) -> float:
        factor = self._config.slippage_bps / 10_000
        return price * (1 + factor) if buying else price * (1 - factor)


def _expired(order: BracketOrder, moment: datetime) -> bool:
    """An entry may only fill on a bar starting before ``expires_at``."""
    return order.expires_at is not None and moment >= order.expires_at


def _exit_due(position: Position, bar_start: datetime) -> bool:
    """A requested exit can't fill on a bar that started before the request: its open
    printed before anyone asked. Until then the stop and target still protect it."""
    requested_at = position.exit_requested_at
    return position.exit_requested is not None and (requested_at is None or bar_start >= requested_at)


def _exit_hit(position: Position, bar: Bar) -> tuple[float, str, bool] | None:
    """(price, reason, is_market_fill) if this bar triggers the stop or target."""
    sign = position.side.sign
    favorable = bar.high if sign > 0 else bar.low
    if (hit := _stop_gap(position, bar)) is not None:
        return hit
    if _through(bar.open, position.target, sign):
        return bar.open, "target_gap", False
    if (hit := _stop_hit(position, bar)) is not None:
        return hit
    if _through(favorable, position.target, sign):
        return position.target, "target", False
    return None


def _target_after_fill(position: Position, bar: Bar) -> tuple[float, str, bool] | None:
    """The target, for a position opened inside this bar whose close is through it: the close
    is the bar's last trade, so price crossed the target after the fill (an untouched stop is
    checked first). A high or low through the target alone proves nothing: it may be earlier."""
    if _through(bar.close, position.target, position.side.sign):
        return position.target, "target", False
    return None


def _stop_gap(position: Position, bar: Bar) -> tuple[float, str, bool] | None:
    """The bar opened at or through the stop: it fills at the open, not the stop."""
    if (bar.open - position.stop) * position.side.sign <= 0:
        return bar.open, "stop_gap", True
    return None


def _stop_hit(position: Position, bar: Bar) -> tuple[float, str, bool] | None:
    """The stop, if this bar's adverse extreme reached it (no gap: fills at the stop)."""
    adverse = bar.low if position.side.sign > 0 else bar.high
    if (adverse - position.stop) * position.side.sign <= 0:
        return position.stop, "stop", True
    return None


def _through(price: float, level: float, sign: int) -> bool:
    """``price`` is at least one tick beyond ``level`` in direction ``sign``."""
    return (price - level) * sign >= TICK - 1e-9
