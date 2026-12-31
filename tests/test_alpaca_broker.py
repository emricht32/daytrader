"""Alpaca paper broker: real orders on the paper account, Alpaca's fills, against an
in-memory stand-in for Alpaca's trading API."""

from __future__ import annotations

import copy
import itertools
from datetime import datetime, time
from urllib.parse import parse_qs, urlparse

import pytest

from daytrader.brokers.alpaca import PAPER_URL, AlpacaBroker, AlpacaOrderError, AlpacaTrading, check_account
from daytrader.feeds.alpaca import AlpacaError, Credentials
from daytrader.market import ET
from daytrader.models import BracketOrder, Position, Side

DAY = datetime(2026, 12, 31).date()
CREDS = Credentials("key-id", "secret")


def at(hhmm: str, second: int = 0) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime.combine(DAY, time(hour, minute, second), ET)


def iso(moment: datetime) -> str:
    return moment.isoformat()


class FakeAlpaca:
    """Orders, OCO legs and positions as Alpaca's paper API reports them. Nothing fills
    unless a test says so (``fill``), or ``auto_fill`` fills limits at their limit and
    market orders at ``market``."""

    def __init__(self, *, equity: float = 100_000, auto_fill: bool = False) -> None:
        self.orders: dict[str, dict] = {}
        self.held: dict[str, dict] = {}
        self.account = {"status": "ACTIVE", "trading_blocked": False, "account_blocked": False, "equity": str(equity)}
        self.posted: list[dict] = []
        self.canceled: list[str] = []
        self.refuse: dict[str, int] = {}  # client_order_id suffix -> HTTP code
        self.auto_fill, self.market = auto_fill, {}
        self.now = at("10:00")  # submitted_at of the next order: the last fill time
        self._ids = itertools.count(1)

    # -- the HTTP surface --------------------------------------------------

    def __call__(self, method, url, headers, body=None):
        assert headers["APCA-API-KEY-ID"] == "key-id" and url.startswith(PAPER_URL)
        parsed = urlparse(url)
        path, query = parsed.path.removeprefix("/v2/"), {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if (method, path) == ("GET", "account"):
            return copy.deepcopy(self.account)
        if (method, path) == ("GET", "positions"):
            return copy.deepcopy(list(self.held.values()))
        if (method, path) == ("GET", "orders"):
            assert query["nested"] == "true"
            top = [o for o in self.orders.values() if not o.get("_leg")]
            if query.get("status") == "open":
                top = [o for o in top if o["status"] in ("new", "accepted", "partially_filled")]
            return copy.deepcopy([self._nested(o) for o in top])
        if (method, path) == ("POST", "orders"):
            return self._post(body)
        if method == "DELETE" and path.startswith("orders/"):
            return self._delete(path.removeprefix("orders/"))
        raise AssertionError(f"unexpected {method} {url}")

    def _nested(self, o: dict) -> dict:
        return {**o, "legs": [self.orders[i] for i in o.get("legs", [])]}

    def _new(self, **fields) -> dict:
        order = {"id": f"o{next(self._ids)}", "status": "new", "filled_qty": "0", "filled_avg_price": None,
                 "filled_at": None, "submitted_at": iso(self.now), **fields}
        self.orders[order["id"]] = order
        return order

    def _post(self, body: dict) -> dict:
        self.posted.append(body)
        for suffix, code in self.refuse.items():
            if body["client_order_id"].endswith(suffix):
                raise AlpacaOrderError(code, "refused")
        common = {"symbol": body["symbol"], "qty": body["qty"], "side": body["side"], "client_order_id": body["client_order_id"]}
        if body.get("order_class") == "oco":
            stop = self._new(**common, type="stop", stop_price=body["stop_loss"]["stop_price"], _leg=True)
            parent = self._new(**common, type="limit", limit_price=body["take_profit"]["limit_price"], legs=[stop["id"]])
            return copy.deepcopy(self._nested(parent))
        order = self._new(**common, type=body["type"], limit_price=body.get("limit_price"))
        if self.auto_fill:
            self.fill(order["id"], float(order["limit_price"] or self.market[body["symbol"]]), at("10:01"))
        return copy.deepcopy(order)

    def _delete(self, order_id: str) -> None:
        order = self.orders[order_id]
        if order["status"] == "filled":
            raise AlpacaOrderError(422, "order is already filled")
        self.canceled.append(order_id)
        order["status"] = "canceled"
        for leg in order.get("legs", []):
            if self.orders[leg]["status"] != "filled":
                self.orders[leg]["status"] = "canceled"

    # -- what the market does ----------------------------------------------

    def fill(self, order_id: str, price: float, when: datetime, qty: int | None = None, *, final: bool = True) -> None:
        order, self.now = self.orders[order_id], when
        qty = int(order["qty"]) if qty is None else qty
        order.update(filled_qty=str(qty), filled_avg_price=str(price), filled_at=iso(when),
                     status="filled" if final else "partially_filled")
        symbol, sign = order["symbol"], 1 if order["side"] == "buy" else -1
        held = int(self.held.get(symbol, {}).get("qty", 0)) + sign * qty
        if held:
            self.held[symbol] = {"symbol": symbol, "qty": str(held), "current_price": str(price)}
        else:
            self.held.pop(symbol, None)

    def by_suffix(self, suffix: str) -> dict:
        return [o for o in self.orders.values() if o["client_order_id"].endswith(suffix) and not o.get("_leg")][-1]


def broker(fake: FakeAlpaca, positions=()) -> AlpacaBroker:
    return AlpacaBroker(AlpacaTrading(CREDS, request=fake), starting_cash=25_000, positions=positions,
                        clock=lambda: at("10:30"), min_interval=0)


def nke(qty: int = 77, **kwargs) -> BracketOrder:
    """The owner's first live S2 signal: NKE @ 32.40, stop 32.17, 2R target from the fill."""
    return BracketOrder("NKE", Side.LONG, qty, 32.17, 32.85, placed_at=at("10:08"), expires_at=at("10:09"),
                        limit=32.42, target_r=2.0, **kwargs)


# -- entries and protection ---------------------------------------------------------------


def test_a_filled_entry_is_protected_by_a_stop_and_a_target_from_the_actual_fill():
    fake = FakeAlpaca()
    b = broker(fake)
    b.submit_bracket(nke())
    assert fake.posted[0] == {"symbol": "NKE", "qty": "77", "side": "buy", "type": "limit", "limit_price": "32.42",
                              "time_in_force": "day", "client_order_id": "dt-NKE-202612311008-e"}
    fake.fill(fake.by_suffix("-e")["id"], 32.39, at("10:09", 3))
    b.sync()
    (p,) = b.positions()
    assert (p.qty, p.entry_price, p.target, p.opened_at) == (77, 32.39, pytest.approx(32.83), at("10:09", 3))
    oco = fake.posted[1]
    assert (oco["order_class"], oco["side"], oco["qty"]) == ("oco", "sell", "77")
    assert (oco["take_profit"], oco["stop_loss"]) == ({"limit_price": "32.83"}, {"stop_price": "32.17"})
    assert b.account().open_symbols == {"NKE"} and b.account().equity == pytest.approx(25_000)  # marked at the fill


@pytest.mark.parametrize(("leg", "price", "reason"), [("stop", 32.16, "stop"), ("target", 32.83, "target")])
def test_the_stop_or_target_fill_at_alpaca_closes_the_trade(leg, price, reason):
    fake = FakeAlpaca()
    b = broker(fake)
    b.submit_bracket(nke())
    fake.fill(fake.by_suffix("-e")["id"], 32.39, at("10:09"))
    b.sync()
    oco = fake.by_suffix("-oco")
    fake.fill(oco["legs"][0] if leg == "stop" else oco["id"], price, at("10:53"))
    b.sync()
    (trade,) = b.drain_closed_trades()
    assert (trade.exit_price, trade.exit_reason, trade.closed_at) == (price, reason, at("10:53"))
    assert b.positions() == [] and b.account().equity == pytest.approx(25_000 + 77 * (price - 32.39))


def test_an_unfilled_entry_is_canceled_when_it_expires_next_bar_or_nothing():
    fake = FakeAlpaca()
    b = broker(fake)
    b.submit_bracket(nke())
    b.cancel_expired(at("10:08", 30))
    assert fake.canceled == [] and b.account().open_symbols == {"NKE"}  # not yet
    b.cancel_expired(at("10:09"))
    assert fake.canceled == [fake.by_suffix("-e")["id"]]
    ((order, reason),) = b.drain_canceled_entries()
    assert (order.symbol, reason) == ("NKE", "expired") and b.account().open_symbols == frozenset()


def test_a_partial_fill_keeps_and_protects_the_filled_shares():
    fake = FakeAlpaca()
    b = broker(fake)
    b.submit_bracket(nke())
    fake.fill(fake.by_suffix("-e")["id"], 32.40, at("10:09"), qty=30, final=False)
    b.sync()
    assert b.positions() == []  # still working: wait for the expiry
    b.cancel_expired(at("10:09"))
    (p,) = b.positions()
    assert p.qty == 30 and fake.posted[-1]["qty"] == "30" and b.drain_canceled_entries() == []


def test_an_entry_alpaca_refuses_is_a_canceled_entry():
    fake = FakeAlpaca()
    fake.refuse["-e"] = 403
    b = broker(fake)
    assert b.submit_bracket(nke()) == ""
    ((_, reason),) = b.drain_canceled_entries()
    assert reason == "rejected by Alpaca (403)" and b.account().open_symbols == frozenset()


def test_a_refused_stop_target_exits_at_market():
    fake = FakeAlpaca()
    fake.refuse["-oco"] = 422  # the price was already through the stop
    b = broker(fake)
    b.submit_bracket(nke())
    fake.fill(fake.by_suffix("-e")["id"], 32.39, at("10:09"))
    b.sync()
    assert fake.posted[-1]["type"] == "market" and b.positions()[0].exit_requested == "stop"
    fake.fill(fake.by_suffix("-x")["id"], 32.10, at("10:09", 5))
    b.sync()
    assert b.drain_closed_trades()[0].exit_reason == "stop"


def test_a_network_blip_while_polling_is_retried_not_fatal():
    fake = FakeAlpaca()
    b = broker(fake)
    b.submit_bracket(nke())

    def down(*args, **kwargs):
        raise OSError("connection reset")

    b._api._request = down
    b.sync()  # logged, not raised: Alpaca still holds the orders
    b._api._request = fake
    fake.fill(fake.by_suffix("-e")["id"], 32.39, at("10:09"))
    b.sync()
    assert b.positions()[0].entry_price == 32.39


# -- exits -----------------------------------------------------------------------------


def _held_nke(fake: FakeAlpaca) -> AlpacaBroker:
    b = broker(fake)
    b.submit_bracket(nke())
    fake.fill(fake.by_suffix("-e")["id"], 32.39, at("10:09"))
    b.sync()
    return b


def test_a_time_exit_cancels_the_stop_target_and_sells_at_market():
    fake = FakeAlpaca()
    b = _held_nke(fake)
    assert b.request_exit("NKE", "eod", at("15:55")) and not b.request_exit("NKE", "eod", at("15:55"))
    assert fake.by_suffix("-oco")["status"] == "canceled" and fake.posted[-1]["type"] == "market"
    fake.fill(fake.by_suffix("-x")["id"], 32.50, at("15:55", 2))
    b.sync()
    (trade,) = b.drain_closed_trades()
    assert (trade.exit_reason, trade.exit_price) == ("eod", 32.50)


def test_a_stop_that_filled_before_the_exit_request_is_the_exit():
    fake = FakeAlpaca()
    b = _held_nke(fake)
    fake.fill(fake.by_suffix("-oco")["legs"][0], 32.16, at("15:54", 59))
    b.request_exit("NKE", "eod", at("15:55"))
    assert [o["type"] for o in fake.posted] == ["limit", "limit"]  # entry and OCO: no market sell
    assert b.drain_closed_trades()[0].exit_reason == "stop"


# -- the account, restarts and the URL -------------------------------------------------------


def test_only_the_paper_url_is_accepted():
    with pytest.raises(ValueError, match="paper trading only"):
        AlpacaTrading(CREDS, base_url="https://api.alpaca.markets")


def test_the_account_check_refuses_foreign_positions_and_warns_about_pdt():
    fake = FakeAlpaca(equity=20_000)
    api = AlpacaTrading(CREDS, request=fake)
    assert "pattern day trader" in check_account(api, ["NKE"], [])[0]
    fake.held["NKE"] = {"symbol": "NKE", "qty": "5", "current_price": "32"}
    with pytest.raises(AlpacaError, match="already holds NKE"):
        check_account(api, ["NKE"], [])
    fake.account["trading_blocked"] = True
    with pytest.raises(AlpacaError, match="can't trade"):
        check_account(api, ["AAPL"], [])


def test_a_leftover_entry_from_a_crash_is_canceled_at_startup():
    fake = FakeAlpaca()
    fake._post({"symbol": "NKE", "qty": "77", "side": "buy", "type": "limit", "limit_price": "32.42",
                "client_order_id": "dt-NKE-202612311008-e"})
    warnings = check_account(AlpacaTrading(CREDS, request=fake), ["NKE"], [])
    assert warnings == ["canceled a leftover entry order for NKE"] and fake.by_suffix("-e")["status"] == "canceled"


def journal_nke() -> Position:
    return Position("NKE", Side.LONG, 77, 32.39, 32.17, 32.83, at("10:09"), 32.39)


def test_a_restart_finds_the_stop_target_and_closes_a_trade_that_filled_while_down():
    fake = FakeAlpaca()
    _held_nke(fake)  # the first session: entry and OCO at Alpaca, then the bot died
    fake.fill(fake.by_suffix("-oco")["legs"][0], 32.16, at("10:53"))
    b = broker(fake, positions=[journal_nke()])
    b.sync()
    (trade,) = b.drain_closed_trades()
    assert (trade.exit_reason, trade.closed_at) == ("stop", at("10:53"))


def test_a_restart_protects_a_held_position_with_no_orders_and_refuses_a_missing_one():
    fake = FakeAlpaca()
    fake.held["NKE"] = {"symbol": "NKE", "qty": "77", "current_price": "32.40"}
    broker(fake, positions=[journal_nke()])
    assert fake.posted[-1]["order_class"] == "oco"
    with pytest.raises(AlpacaError, match="no position or order"):
        broker(FakeAlpaca(), positions=[journal_nke()])


# -- through the CLI -----------------------------------------------------------------------


def test_paper_with_the_alpaca_broker_sends_s2s_order_to_the_paper_account(monkeypatch, tmp_path, capsys):
    """The owner's ask: the session's orders must reach the Alpaca paper account."""
    from test_paper_warmup import CONFIG, FakeHistory, FakeStream

    from daytrader import cli
    from daytrader.brokers import alpaca as alpaca_broker
    from daytrader.feeds import alpaca
    from test_rvol_orb import TODAY

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APCA_API_KEY_ID", "key-id")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "secret")
    monkeypatch.setattr(alpaca, "BarStream", FakeStream)
    monkeypatch.setattr(cli, "_today", lambda: TODAY)
    monkeypatch.setattr(alpaca, "fetch_bars", lambda c, s, start, end, *, feed, adjustment: FakeHistory()(s, start, end))
    fake = FakeAlpaca(auto_fill=True)
    fake.market["AAA"] = 100.9
    monkeypatch.setattr(alpaca_broker, "_http_request", fake)
    cli.main(["--config", str(CONFIG), "--journal", "alpaca.db", "paper", "--symbols", "AAA", "--feed", "sip",
              "--broker", "alpaca"])
    entry = fake.posted[0]
    assert (entry["symbol"], entry["side"], entry["type"]) == ("AAA", "buy", "limit")
    assert int(entry["qty"]) * float(entry["limit_price"]) <= 2_500  # 10% of the $25k budget, not of $100k
    assert any(o.get("order_class") == "oco" for o in fake.posted)
    with pytest.raises(SystemExit, match="alpaca-paper journal"):
        cli.main(["--config", str(CONFIG), "--journal", "alpaca.db", "paper", "--symbols", "AAA", "--feed", "sip"])
