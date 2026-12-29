"""Built-in paper broker. Powers both backtests and paper trading."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from daytrader.models import AccountSnapshot, Bar, BracketOrder, Position, Side, Trade, check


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
    - Entries fill at the NEXT bar's open (you can't trade the close you just saw).
    - Flatten requests are market exits that fill at that symbol's NEXT bar's open, never
      at a remembered (possibly stale) price. No next bar = still open (unresolved).
    - Market fills (entry, stop, flatten) pay slippage. Take-profit limits don't.
    - If one bar touches both stop and target, the stop wins.
    - Gaps through a level fill at the open, not at the level.
    Known optimism: a target fills on a touch (see HANDOFF_RESPONSE.md, R2).
    """

    def __init__(self, config: PaperConfig = PaperConfig()) -> None:
        self._config = config
        self._realized = config.starting_cash
        self._positions: dict[str, Position] = {}
        self._pending: dict[str, BracketOrder] = {}
        self._exits: dict[str, str] = {}  # symbol -> reason, market exit awaiting the next bar
        self._last_bar: dict[str, Bar] = {}
        self._closed: list[Trade] = []
        self._order_seq = 0

    # -- Broker protocol ---------------------------------------------------

    def account(self) -> AccountSnapshot:
        unrealized = sum(
            (self._last_bar[p.symbol].close - p.entry_price) * p.qty * p.side.sign
            for p in self._positions.values()
        )
        return AccountSnapshot(
            equity=self._realized + unrealized,
            open_symbols=frozenset(self._positions) | frozenset(self._pending),
        )

    def submit_bracket(self, order: BracketOrder) -> str:
        if order.qty < 1:
            raise ValueError(f"qty must be >= 1, got {order.qty}")
        if order.symbol in self._positions or order.symbol in self._pending:
            raise ValueError(f"{order.symbol} already has an open position or pending entry")
        self._pending[order.symbol] = order
        self._order_seq += 1
        return f"paper-{self._order_seq}"

    def flatten_all(self, reason: str) -> int:
        canceled = len(self._pending)
        self._pending.clear()
        requested = [symbol for symbol in self._positions if symbol not in self._exits]
        for symbol in requested:
            self._exits[symbol] = reason
        return canceled + len(requested)

    def drain_closed_trades(self) -> list[Trade]:
        closed, self._closed = self._closed, []
        return closed

    # -- BarDriven ---------------------------------------------------------

    def process_bar(self, bar: Bar) -> None:
        order = self._pending.pop(bar.symbol, None)
        if order is not None:
            self._open(order, bar)
        position = self._positions.get(bar.symbol)
        if position is not None:
            exit_reason = self._exits.pop(bar.symbol, None)
            hit = (bar.open, exit_reason, True) if exit_reason else _exit_hit(position, bar)
            if hit is not None:
                price, reason, market = hit
                self._close(position, price, bar.ts, reason, market=market)
        self._last_bar[bar.symbol] = bar

    # -- internals ---------------------------------------------------------

    def _open(self, order: BracketOrder, bar: Bar) -> None:
        price = self._slip(bar.open, buying=order.side is Side.LONG)
        commission = order.qty * self._config.commission_per_share
        self._realized -= commission
        self._positions[order.symbol] = Position(
            symbol=order.symbol,
            side=order.side,
            qty=order.qty,
            entry_price=price,
            stop=order.stop,
            target=order.target,
            opened_at=bar.ts,
            entry_commission=commission,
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


def _exit_hit(position: Position, bar: Bar) -> tuple[float, str, bool] | None:
    """(price, reason, is_market_fill) if this bar triggers the stop or target."""
    sign = position.side.sign
    adverse = bar.low if sign > 0 else bar.high
    favorable = bar.high if sign > 0 else bar.low
    if (bar.open - position.stop) * sign <= 0:
        return bar.open, "stop_gap", True
    if (bar.open - position.target) * sign >= 0:
        return bar.open, "target_gap", False
    if (adverse - position.stop) * sign <= 0:
        return position.stop, "stop", True
    if (favorable - position.target) * sign >= 0:
        return position.target, "target", False
    return None
