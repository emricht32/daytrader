"""Alpaca adapters against fake servers. No network, no keys."""

import asyncio
import json
from collections import deque
from datetime import date, datetime, time
from urllib.parse import parse_qs, urlparse

import pytest
from websockets.exceptions import ConnectionClosedError

from daytrader.feeds.alpaca import (
    AlpacaError, BarStream, Credentials, fetch_assets, fetch_bars, parse_bar, parse_stream_message,
)
from daytrader.market import ET

CREDS = Credentials("key-id", "secret")
CONNECTED = '[{"T":"success","msg":"connected"}]'
AUTHENTICATED = '[{"T":"success","msg":"authenticated"}]'
SUBSCRIBED = '[{"T":"subscription","trades":[],"quotes":[],"bars":["AAPL"]}]'


def raw_bar(t: str, close: float = 100.5, symbol: str | None = None) -> dict:
    bar = {"t": t, "o": 100, "h": 101, "l": 99, "c": close, "v": 1234}
    return {"T": "b", "S": symbol, **bar} if symbol else bar


# -- credentials ----------------------------------------------------------


def test_credentials_from_env_and_never_printed():
    creds = Credentials.from_env({"APCA_API_KEY_ID": "abc", "APCA_API_SECRET_KEY": "shh"})
    assert creds.headers == {"APCA-API-KEY-ID": "abc", "APCA-API-SECRET-KEY": "shh"}
    assert "shh" not in repr(creds) and "abc" not in repr(creds)


def test_missing_credentials_is_a_clear_error():
    with pytest.raises(AlpacaError, match="APCA_API_KEY_ID"):
        Credentials.from_env({})


# -- REST history ---------------------------------------------------------


def test_fetch_pages_filters_to_regular_session_and_sorts():
    pages = deque([
        {"bars": {"MSFT": [raw_bar("2026-01-05T14:31:00Z")], "AAPL": [raw_bar("2026-01-05T14:30:00Z")]}, "next_page_token": "p2"},
        {"bars": {"AAPL": [raw_bar("2026-01-05T13:00:00Z"), raw_bar("2026-01-05T21:00:00Z"), raw_bar("2026-01-05T14:31:00Z")]}, "next_page_token": None},
    ])
    calls = []

    def fake_get(url, headers):
        calls.append((parse_qs(urlparse(url).query), headers))
        return pages.popleft()

    start, end = datetime.combine(date(2026, 1, 5), time(0), ET), datetime.combine(date(2026, 1, 6), time(0), ET)
    bars = fetch_bars(CREDS, ["AAPL", "MSFT"], start, end, http_get=fake_get)

    assert [(b.symbol, b.ts.strftime("%H:%M")) for b in bars] == [("AAPL", "09:30"), ("AAPL", "09:31"), ("MSFT", "09:31")]
    first_query, headers = calls[0]
    assert first_query["symbols"] == ["AAPL,MSFT"] and first_query["timeframe"] == ["1Min"]
    assert first_query["start"] == ["2026-01-05T05:00:00Z"] and first_query["feed"] == ["sip"]
    assert headers["APCA-API-KEY-ID"] == "key-id"
    assert calls[1][0]["page_token"] == ["p2"]


def test_daily_bars_are_requested_as_1day_and_kept_at_midnight_et():
    calls = []

    def fake_get(url, headers):
        calls.append(parse_qs(urlparse(url).query))
        days = ("2026-01-05", "2026-01-06", "2026-01-07")  # Alpaca's end is inclusive: the 7th comes back
        return {"bars": {"SPY": [raw_bar(f"{day}T05:00:00Z") for day in days]}}

    start, end = datetime.combine(date(2026, 1, 5), time(0), ET), datetime.combine(date(2026, 1, 7), time(0), ET)
    bars = fetch_bars(CREDS, ["SPY"], start, end, timeframe="1Day", http_get=fake_get)
    assert calls[0]["timeframe"] == ["1Day"]
    assert [b.ts.date() for b in bars] == [date(2026, 1, 5), date(2026, 1, 6)]  # not pre-market; end excluded
    with pytest.raises(ValueError, match="timeframe"):
        fetch_bars(CREDS, ["SPY"], start, end, timeframe="1Hour", http_get=fake_get)


def test_trade_count_and_vwap_are_kept_when_alpaca_sends_them():
    bar = parse_bar("AAPL", raw_bar("2026-01-05T14:30:00Z") | {"n": 57, "vw": 100.42})
    assert (bar.trades, bar.vwap) == (57, 100.42)
    bare = parse_bar("AAPL", raw_bar("2026-01-05T14:30:00Z"))
    assert (bare.trades, bare.vwap) == (None, None)  # absent: unknown, never a made-up 0


def test_a_zero_vwap_is_unknown_not_a_bad_bar():
    """SMCI's 2018-08-23 daily bar came with vw 0 and stopped the whole daily fetch."""
    bar = parse_bar("SMCI", raw_bar("2018-08-23T04:00:00Z") | {"n": 12, "vw": 0})
    assert (bar.close, bar.trades, bar.vwap) == (100.5, 12, None)


@pytest.mark.parametrize("bad", [{"n": 1.5}, {"n": "57"}, {"n": -1}, {"vw": -1}, {"vw": "x"}])
def test_a_malformed_trade_count_or_vwap_rejects_the_bar(bad):
    with pytest.raises(ValueError):
        parse_bar("AAPL", raw_bar("2026-01-05T14:30:00Z") | bad)


def test_a_bad_bar_can_be_reported_and_skipped_instead_of_stopping_the_fetch():
    page = {"bars": {"AAA": [raw_bar("2026-01-05T05:00:00Z"), raw_bar("2026-01-06T05:00:00Z") | {"vw": -1}],
                     "BBB": [raw_bar("2026-01-05T05:00:00Z")]}}
    start, end = datetime.combine(date(2026, 1, 5), time(0), ET), datetime.combine(date(2026, 1, 7), time(0), ET)
    bad = []
    bars = fetch_bars(CREDS, ["AAA", "BBB"], start, end, timeframe="1Day", http_get=lambda url, headers: page,
                      on_bad_bar=lambda symbol, exc: bad.append(symbol))
    assert [(b.symbol, b.ts.date()) for b in bars] == [("AAA", date(2026, 1, 5)), ("BBB", date(2026, 1, 5))]
    assert bad == ["AAA"]
    with pytest.raises(ValueError, match="vwap"):
        fetch_bars(CREDS, ["AAA"], start, end, timeframe="1Day", http_get=lambda url, headers: page)


def test_the_asset_list_includes_delisted_stocks():
    queries = []

    def fake_get(url, headers):
        query = parse_qs(urlparse(url).query)
        queries.append(query)
        return [{"symbol": "AAPL" if query["status"] == ["active"] else "BBBY"}]

    assert [a["symbol"] for a in fetch_assets(CREDS, http_get=fake_get)] == ["AAPL", "BBBY"]
    assert [q["status"] for q in queries] == [["active"], ["inactive"]] and queries[0]["asset_class"] == ["us_equity"]
    with pytest.raises(AlpacaError, match="not a list"):
        fetch_assets(CREDS, http_get=lambda url, headers: {"message": "forbidden"})


# -- WebSocket stream -----------------------------------------------------


class FakeSocket:
    def __init__(self, replies, messages=(), error: Exception | None = None):
        self.replies, self.messages, self.error, self.sent = deque(replies), list(messages), error, []

    async def recv(self):
        return self.replies.popleft()

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def __aiter__(self):
        for message in self.messages:
            yield message
        if self.error:
            raise self.error


def fake_connect(*sockets_or_errors):
    queue = deque(sockets_or_errors)

    def connect(url):
        item = queue.popleft()
        if isinstance(item, Exception):
            raise item
        return item

    return connect


async def take(stream: BarStream, count: int):
    bars = []
    async for bar in stream.bars():
        bars.append(bar)
        if len(bars) == count:
            return bars


def test_parse_stream_message_keeps_only_bars():
    message = json.dumps([raw_bar("2026-01-05T15:00:00Z", symbol="AAPL"), {"T": "t", "S": "AAPL", "p": 1}])
    (bar,) = parse_stream_message(message)
    assert (bar.symbol, bar.ts.strftime("%H:%M"), bar.close) == ("AAPL", "10:00", 100.5)


def test_stream_handshake_and_bars():
    socket = FakeSocket([CONNECTED, AUTHENTICATED, SUBSCRIBED], [json.dumps([raw_bar("2026-01-05T15:00:00Z", symbol="AAPL")])])
    stream = BarStream(CREDS, ["AAPL"], connect=fake_connect(socket))
    (bar,) = asyncio.run(take(stream, 1))
    assert bar.symbol == "AAPL"
    assert socket.sent == [
        {"action": "auth", "key": "key-id", "secret": "secret"},
        {"action": "subscribe", "bars": ["AAPL"]},
    ]


def test_auth_failure_is_fatal():
    socket = FakeSocket([CONNECTED, '[{"T":"error","code":402,"msg":"auth failed"}]'])
    stream = BarStream(CREDS, ["AAPL"], connect=fake_connect(socket))
    with pytest.raises(AlpacaError, match="402"):
        asyncio.run(take(stream, 1))


def test_reconnects_after_network_errors():
    bar_message = json.dumps([raw_bar("2026-01-05T15:00:00Z", symbol="AAPL")])
    dropped = FakeSocket([CONNECTED, AUTHENTICATED, SUBSCRIBED], [bar_message], error=ConnectionClosedError(None, None))
    healthy = FakeSocket([CONNECTED, AUTHENTICATED, SUBSCRIBED], [bar_message])
    connect = fake_connect(OSError("network down"), dropped, healthy)
    stream = BarStream(CREDS, ["AAPL"], connect=connect, initial_backoff=0)
    assert len(asyncio.run(take(stream, 2))) == 2


def test_unknown_feed_rejected():
    with pytest.raises(ValueError):
        BarStream(CREDS, ["AAPL"], feed="nasdaq")


def test_check_surfaces_a_plan_error_and_disconnects():
    refused = FakeSocket([CONNECTED, '[{"T":"error","code":409,"msg":"insufficient subscription"}]'])
    stream = BarStream(CREDS, ["AAPL"], feed="sip", connect=fake_connect(refused))
    with pytest.raises(AlpacaError, match="409: insufficient subscription"):
        asyncio.run(stream.check())
    ok = FakeSocket([CONNECTED, AUTHENTICATED, '[{"T":"subscription","bars":["AAPL"]}]'])
    asyncio.run(BarStream(CREDS, ["AAPL"], feed="sip", connect=fake_connect(ok)).check())
    assert [m["action"] for m in ok.sent] == ["auth", "subscribe"]
