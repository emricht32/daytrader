"""Alpaca PAPER trading: real orders on Alpaca's paper account, filled by Alpaca.

Paper only: the trading URL is fixed to paper-api.alpaca.markets and nothing here can
reach a live account.

How an engine order maps to Alpaca orders:

- **Entry:** a day limit order (market if the order has no limit), client order id
  ``dt-SYMBOL-YYYYmmddHHMM-e``. Next bar or nothing: the engine's ``cancel_expired``
  cancels it once ``expires_at`` passes; a partial fill keeps the filled shares.
- **Protection:** once the entry is final (filled, or canceled after a partial fill), an
  OCO exit for the filled shares: a take-profit limit and a stop (market when triggered),
  ``-oco``. Its target uses the actual fill when the order has ``target_r``. Until it is
  placed (the next sync, seconds later) the shares are unprotected. If Alpaca refuses it
  (price already through the stop), a market exit goes instead, reason "stop".
- **Exits** (time exit, EOD, halt, operator flatten): cancel the OCO, then a market
  order, ``-x``. If the OCO filled first, its fill is the exit.

Alpaca's fills are the truth: entry and exit prices and times come from its orders.
Sizing stays on this broker's own budget (``starting_cash`` plus closed P&L), not on the
Alpaca account's equity, so a $100k paper account trades the same sizes as the $25k
backtests. ``sync`` polls Alpaca (orders and positions, two requests) at most every
``min_interval`` seconds; the engine calls it before each minute's decisions.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from daytrader.feeds.alpaca import AlpacaError, Credentials
from daytrader.market import ET
from daytrader.models import AccountSnapshot, BracketOrder, Position, Side, Trade

log = logging.getLogger(__name__)

PAPER_URL = "https://paper-api.alpaca.markets"
PREFIX = "dt-"
FINAL = {"filled", "canceled", "expired", "rejected", "done_for_day", "replaced"}

Request = Callable[[str, str, Mapping[str, str], "dict | None"], object]  # (method, url, headers, body) -> JSON


class AlpacaOrderError(AlpacaError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"Alpaca trading API returned {code}: {message}")
        self.code = code


def _http_request(method: str, url: str, headers: Mapping[str, str], body: dict | None = None) -> object:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raise AlpacaOrderError(exc.code, exc.read().decode(errors="replace")[:300]) from None


class AlpacaTrading:
    """The few trading endpoints used, on the paper account only."""

    def __init__(self, credentials: Credentials, *, request: Request | None = None, base_url: str = PAPER_URL) -> None:
        if base_url != PAPER_URL:
            raise ValueError(f"paper trading only: {base_url} is not {PAPER_URL}")
        self._credentials, self._request, self._base = credentials, request or _http_request, base_url

    def _call(self, method: str, path: str, body: dict | None = None, **query: object) -> object:
        url = f"{self._base}/v2/{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return self._request(method, url, self._credentials.headers, body)

    def account(self) -> dict:
        return self._call("GET", "account")  # type: ignore[return-value]

    def positions(self) -> list[dict]:
        return self._call("GET", "positions")  # type: ignore[return-value]

    def orders(self, *, after: datetime, status: str = "all") -> list[dict]:
        return self._call("GET", "orders", status=status, after=after.isoformat(), nested="true", limit=500,  # type: ignore[return-value]
                          direction="asc")

    def submit(self, body: dict) -> dict:
        return self._call("POST", "orders", body)  # type: ignore[return-value]

    def cancel(self, order_id: str) -> None:
        try:
            self._call("DELETE", f"orders/{order_id}")
        except AlpacaOrderError as exc:
            if exc.code not in (404, 422):  # already filled or gone: the next sync sees which
                raise


@dataclass(slots=True)
class _Entry:
    order: BracketOrder
    order_id: str
    canceled: str | None = None  # why we canceled it (expired, paused, ...)


@dataclass(slots=True)
class _Held:
    position: Position
    oco_id: str | None = None
    exit_id: str | None = None
    exit_reason: str | None = None


def _price(value: float) -> float:
    return round(value + 0.0, 2)  # Alpaca refuses sub-penny prices above $1


def _when(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(ET) if raw else None


def _ids(orders: Iterable[dict]) -> dict[str, dict]:
    """Every order and every leg, by id."""
    out: dict[str, dict] = {}
    for o in orders:
        out[o["id"]] = o
        for leg in o.get("legs") or ():
            out[leg["id"]] = leg
    return out


class AlpacaBroker:
    """The ``Broker`` protocol on Alpaca's paper account (see the module docstring)."""

    def __init__(
        self,
        api: AlpacaTrading,
        *,
        starting_cash: float,
        positions: Iterable[Position] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(ET),
        min_interval: float = 5.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """``positions``: open positions restored from the journal; matched to their Alpaca
        orders (or their exits while the bot was down) on the first sync."""
        self._api, self._clock, self._min_interval, self._monotonic = api, clock, min_interval, monotonic
        self._cash = starting_cash
        self._entries: dict[str, _Entry] = {}
        self._held: dict[str, _Held] = {p.symbol: _Held(p) for p in positions}
        self._closed: list[Trade] = []
        self._canceled: list[tuple[BracketOrder, str]] = []
        self._last_sync: float | None = None
        self._since = min((h.position.opened_at for h in self._held.values()), default=clock()) - timedelta(days=1)
        if self._held:
            self._adopt(self._held)

    # -- Broker protocol ---------------------------------------------------

    def account(self) -> AccountSnapshot:
        held = self._held.values()
        return AccountSnapshot(
            equity=self._cash + sum(h.position.unrealized for h in held),
            open_symbols=frozenset(self._held) | frozenset(self._entries),
        )

    def positions(self) -> list[Position]:
        return [h.position for h in self._held.values()]

    def submit_bracket(self, order: BracketOrder) -> str:
        if order.qty < 1:
            raise ValueError(f"qty must be >= 1, got {order.qty}")
        if order.symbol in self._held or order.symbol in self._entries:
            raise ValueError(f"{order.symbol} already has an open position or pending entry")
        placed = order.placed_at or self._clock()
        body = {
            "symbol": order.symbol, "qty": str(order.qty), "side": "buy" if order.side is Side.LONG else "sell",
            "time_in_force": "day", "client_order_id": f"{PREFIX}{order.symbol}-{placed:%Y%m%d%H%M}-e",
        }
        body |= {"type": "market"} if order.limit is None else {"type": "limit", "limit_price": str(_price(order.limit))}
        try:
            submitted = self._api.submit(body)
        except (AlpacaOrderError, OSError) as exc:  # an order lost in a network error is canceled at the next start
            log.warning("Alpaca refused the %s entry: %s", order.symbol, exc)
            self._canceled.append((order, f"rejected by Alpaca ({getattr(exc, 'code', 'network')})"))
            return ""
        self._entries[order.symbol] = _Entry(order, submitted["id"])
        log.info("ALPACA entry %s %s x%d %s", order.symbol, body["side"], order.qty, body.get("limit_price", "market"))
        return submitted["id"]

    def cancel_entries(self, reason: str) -> int:
        for entry in self._entries.values():
            self._cancel_entry(entry, reason)
        count = len(self._entries)
        self.sync(force=True)
        return count

    def cancel_expired(self, now: datetime) -> None:
        self.sync()
        expired = [e for e in self._entries.values() if e.order.expires_at is not None and e.order.expires_at <= now]
        for entry in expired:
            self._cancel_entry(entry, "expired")
        if expired:
            self.sync(force=True)

    def flatten_all(self, reason: str, at: datetime) -> int:
        canceled = self.cancel_entries(reason)
        return canceled + sum(self.request_exit(symbol, reason, at) for symbol in list(self._held))

    def request_exit(self, symbol: str, reason: str, at: datetime) -> bool:
        held = self._held.get(symbol)
        if held is None or held.position.exit_requested is not None:
            return False
        held.position = replace(held.position, exit_requested=reason, exit_requested_at=at)
        held.exit_reason = reason
        if held.oco_id is not None:
            self._api.cancel(held.oco_id)
        orders = _ids(self._api.orders(after=self._since))
        if self._oco_fill(held, orders) is not None:  # the stop or target got there first
            self._resolve_held(orders)
            return True
        self._send_exit(held)
        return True

    def drain_closed_trades(self) -> list[Trade]:
        closed, self._closed = self._closed, []
        return closed

    def drain_canceled_entries(self) -> list[tuple[BracketOrder, str]]:
        canceled, self._canceled = self._canceled, []
        return canceled

    # -- polling -----------------------------------------------------------

    def sync(self, *, force: bool = False) -> None:
        """Bring entries, positions and marks up to date with Alpaca."""
        now = self._monotonic()
        if not force and self._last_sync is not None and now - self._last_sync < self._min_interval:
            return
        self._last_sync = now
        if not self._entries and not self._held:
            return
        try:
            orders = _ids(self._api.orders(after=self._since))
            self._resolve_entries(orders)
            self._resolve_held(orders)
            marks = {p["symbol"]: float(p["current_price"]) for p in self._api.positions()} if self._held else {}
        except (OSError, AlpacaOrderError) as exc:  # a network blip or a 5xx: Alpaca keeps the orders, try again
            if isinstance(exc, AlpacaOrderError) and exc.code < 500 and exc.code != 429:
                raise
            log.warning("Alpaca poll failed (%s); retrying on the next sync", exc)
            return
        if self._held:
            at = self._clock()
            for symbol, held in self._held.items():
                if symbol in marks:
                    held.position = replace(held.position, mark=marks[symbol], marked_at=at)

    def _resolve_entries(self, orders: Mapping[str, dict]) -> None:
        for symbol, entry in list(self._entries.items()):
            o = orders.get(entry.order_id)
            if o is None or o["status"] not in FINAL:
                continue  # new, accepted, partially filled: wait (expiry cancels it)
            del self._entries[symbol]
            filled = int(float(o.get("filled_qty") or 0))
            if filled == 0:
                self._canceled.append((entry.order, entry.canceled or o["status"]))
                continue
            price, at = float(o["filled_avg_price"]), _when(o["filled_at"]) or self._clock()
            order = entry.order
            target = order.target if order.target_r is None else price + order.target_r * (price - order.stop)
            position = Position(symbol, order.side, filled, price, order.stop, target, at, price,
                                marked_at=at, exit_at=order.exit_at)
            held = self._held[symbol] = _Held(position)
            log.info("ALPACA filled %s x%d @ %.2f (%s)", symbol, filled, price, o["status"])
            self._protect(held)

    def _resolve_held(self, orders: Mapping[str, dict]) -> None:
        for symbol, held in list(self._held.items()):
            exit_fill = self._oco_fill(held, orders)
            if exit_fill is None and held.exit_id is not None:
                o = orders.get(held.exit_id)
                if o is not None and o["status"] == "filled":
                    exit_fill = (o, held.exit_reason or "exit")
            if exit_fill is None:
                if held.exit_reason is not None and held.exit_id is None:
                    self._send_exit(held)  # refused last time (the OCO was still canceling): try again
                continue
            o, reason = exit_fill
            p = held.position
            trade = Trade(symbol, p.side, p.qty, p.entry_price, float(o["filled_avg_price"]), p.stop,
                          p.opened_at, _when(o["filled_at"]) or self._clock(), reason)
            self._cash += trade.pnl
            self._closed.append(trade)
            del self._held[symbol]

    @staticmethod
    def _oco_fill(held: _Held, orders: Mapping[str, dict]) -> tuple[dict, str] | None:
        parent = orders.get(held.oco_id) if held.oco_id else None
        if parent is None:
            return None
        if parent["status"] == "filled":
            return parent, "target"
        for leg in parent.get("legs") or ():
            if orders.get(leg["id"], leg)["status"] == "filled":
                return orders.get(leg["id"], leg), "stop"
        return None

    def _protect(self, held: _Held) -> None:
        p = held.position
        exit_side = "sell" if p.side is Side.LONG else "buy"
        body = {
            "symbol": p.symbol, "qty": str(p.qty), "side": exit_side, "type": "limit", "time_in_force": "day",
            "order_class": "oco", "client_order_id": f"{PREFIX}{p.symbol}-{p.opened_at:%Y%m%d%H%M}-oco",
            "take_profit": {"limit_price": str(_price(p.target))}, "stop_loss": {"stop_price": str(_price(p.stop))},
        }
        try:
            held.oco_id = self._api.submit(body)["id"]
        except AlpacaOrderError as exc:  # typically: price already through the stop
            log.warning("Alpaca refused the %s stop/target (%s): exiting at market", p.symbol, exc)
            held.position = replace(p, exit_requested="stop", exit_requested_at=self._clock())
            held.exit_reason = "stop"
            self._send_exit(held)

    def _send_exit(self, held: _Held) -> None:
        p = held.position
        body = {
            "symbol": p.symbol, "qty": str(p.qty), "side": "sell" if p.side is Side.LONG else "buy", "type": "market",
            "time_in_force": "day", "client_order_id": f"{PREFIX}{p.symbol}-{p.opened_at:%Y%m%d%H%M}-x",
        }
        try:
            held.exit_id = self._api.submit(body)["id"]
        except AlpacaOrderError as exc:  # e.g. shares still held by an OCO that is canceling
            log.warning("Alpaca refused the %s exit (%s); retrying on the next sync", p.symbol, exc)
            return
        log.info("ALPACA exit %s x%d at market (%s)", p.symbol, p.qty, held.exit_reason)

    def _cancel_entry(self, entry: _Entry, reason: str) -> None:
        if entry.canceled is None:
            entry.canceled = reason
            self._api.cancel(entry.order_id)

    # -- restart -----------------------------------------------------------

    def _adopt(self, held: Mapping[str, _Held]) -> None:
        """Match journal positions to their open Alpaca orders. A position whose exit
        filled while the bot was down closes on the first sync; one with no order at all
        but still held at Alpaca gets a fresh stop/target."""
        orders = self._api.orders(after=self._since)
        at_alpaca = {p["symbol"] for p in self._api.positions()}
        for symbol, h in held.items():
            opened = h.position.opened_at - timedelta(minutes=2)
            ours = [o for o in orders if o["symbol"] == symbol and str(o.get("client_order_id", "")).startswith(PREFIX)
                    and (_when(o.get("submitted_at") or o.get("created_at")) or opened) >= opened]
            if oco := [o for o in ours if o["client_order_id"].endswith("-oco")]:
                h.oco_id = oco[-1]["id"]
            if exits := [o for o in ours if o["client_order_id"].endswith("-x")]:
                h.exit_id, h.exit_reason = exits[-1]["id"], h.position.exit_requested or "exit"
            if h.oco_id is None and h.exit_id is None:
                if symbol not in at_alpaca:
                    raise AlpacaError(f"journal holds {symbol} but Alpaca has no position or order for it: check the paper account")
                self._protect(h)


def check_account(api: AlpacaTrading, symbols: Sequence[str], journal_positions: Iterable[Position]) -> list[str]:
    """Problems that must stop a session (raised) and warnings (returned) before trading."""
    account = api.account()
    if account.get("status") != "ACTIVE" or account.get("trading_blocked") or account.get("account_blocked"):
        raise AlpacaError(f"the Alpaca paper account can't trade: status {account.get('status')}, "
                          f"trading_blocked {account.get('trading_blocked')}")
    ours = {p.symbol for p in journal_positions}
    foreign = sorted(p["symbol"] for p in api.positions() if p["symbol"] in set(symbols) and p["symbol"] not in ours)
    if foreign:
        raise AlpacaError(f"the paper account already holds {', '.join(foreign)}, which this session trades: "
                          "close them in Alpaca first, so the two can't mix")
    warnings = []
    if float(account.get("equity", 0)) < 25_000:
        warnings.append(f"paper account equity ${float(account['equity']):,.0f} < $25,000: Alpaca applies the "
                        "pattern day trader rule (3 day trades per 5 days). Reset it to $100k in the dashboard")
    stale = [o for o in api.orders(after=datetime.now(ET) - timedelta(days=5), status="open")
             if str(o.get("client_order_id", "")).endswith("-e")]
    for o in stale:  # an entry left by a crash: next bar or nothing means it is already too old
        api.cancel(o["id"])
        warnings.append(f"canceled a leftover entry order for {o['symbol']}")
    return warnings
