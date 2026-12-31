"""Alpaca market data: historical 1-minute bars (REST) and live minute bars (WebSocket).

Alpaca is only a DATA source here. Fills are simulated by the built-in PaperBroker.
Keys come from APCA_API_KEY_ID / APCA_API_SECRET_KEY, Alpaca's own variable names.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone

from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import WebSocketException

from daytrader.market import ET, minutes_since_open, minutes_until_close
from daytrader.models import Bar

log = logging.getLogger(__name__)

BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
# the asset list lives on the trading API; paper keys use paper-api, live keys api.alpaca.markets
ASSETS_URL = "https://paper-api.alpaca.markets/v2/assets"
STREAM_URLS = {
    "iex": "wss://stream.data.alpaca.markets/v2/iex",  # free plan
    "sip": "wss://stream.data.alpaca.markets/v2/sip",  # paid plan
    "test": "wss://stream.data.alpaca.markets/v2/test",  # symbol FAKEPACA, 24/7 connectivity check
}
PAGE_LIMIT = 10_000

HttpGet = Callable[[str, Mapping[str, str]], dict | list]


ADJUSTMENTS = ("raw", "split", "dividend", "all")
TIMEFRAMES = ("1Min", "1Day")


class AlpacaError(RuntimeError):
    """Fatal problem talking to Alpaca: bad keys, plan limits, bad request."""


@dataclass(frozen=True, slots=True)
class Credentials:
    key_id: str = field(repr=False)
    secret_key: str = field(repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Credentials:
        key_id = env.get("APCA_API_KEY_ID", "")
        secret_key = env.get("APCA_API_SECRET_KEY", "")
        if not key_id or not secret_key:
            raise AlpacaError("APCA_API_KEY_ID and APCA_API_SECRET_KEY must be set (see .env.example)")
        return cls(key_id, secret_key)

    @property
    def headers(self) -> dict[str, str]:
        return {"APCA-API-KEY-ID": self.key_id, "APCA-API-SECRET-KEY": self.secret_key}


def parse_bar(symbol: object, raw: object) -> Bar:
    """Alpaca bar JSON (same shape for REST and stream). ``t`` is the bar start, with an
    explicit UTC offset. ``n`` (trade count) and ``vw`` (VWAP) are kept when present (None
    when absent). A ``vw`` of exactly 0 is Alpaca's "no VWAP" (seen on SMCI's 2018-08-23
    daily bar, its Nasdaq delisting day) and is read as unknown. Any malformed record (not an object, missing or null field, bad or
    overflowing number, offset-free time, bad bar) raises ValueError."""
    if not isinstance(symbol, str) or not symbol:
        raise ValueError(f"malformed bar: symbol {symbol!r}")
    if not isinstance(raw, Mapping):
        raise ValueError(f"malformed bar {symbol}: record is {type(raw).__name__}, not an object")
    try:
        ts = datetime.fromisoformat(raw["t"])
        prices = (float(raw["o"]), float(raw["h"]), float(raw["l"]), float(raw["c"]))
        volume = float(raw.get("v", 0))
        vwap = float(raw["vw"]) if raw.get("vw") is not None else None
        vwap = None if vwap == 0 else vwap  # 0: no VWAP, not a price; a negative one is still an error
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError(f"malformed bar {symbol}: missing, null or overflowing field {exc}") from None
    if ts.tzinfo is None:  # never guess with the host's timezone
        raise ValueError(f"malformed bar {symbol}: timestamp {raw['t']!r} has no UTC offset")
    trades = raw.get("n")
    if trades is not None and type(trades) is not int:  # a JSON integer; never truncate 1.5 or accept "3"
        raise ValueError(f"malformed bar {symbol}: trade count {trades!r} is not an integer")
    return Bar(symbol, ts.astimezone(ET), *prices, volume, trades, vwap)


def _raise_if_error(item: Mapping) -> None:
    if item.get("T") == "error":
        raise AlpacaError(f"Alpaca stream error {item.get('code')}: {item.get('msg')}")


# -- historical bars (REST) -----------------------------------------------


def _http_get(url: str, headers: Mapping[str, str]) -> dict | list:
    request = urllib.request.Request(url, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:300]
        raise AlpacaError(f"Alpaca data API returned {exc.code}: {body}") from None


def fetch_bars(
    credentials: Credentials,
    symbols: Sequence[str],
    start: datetime,
    end: datetime,
    *,
    feed: str = "sip",
    adjustment: str = "split",
    timeframe: str = "1Min",
    http_get: HttpGet = _http_get,
    on_bad_bar: Callable[[str, ValueError], None] | None = None,
) -> list[Bar]:
    """Regular-session 1-minute bars in [start, end), sorted by time; or with ``timeframe``
    "1Day", Alpaca's daily bars (stamped midnight ET, so ``trading_day`` is their date).
    ``adjustment``:
    "split" (default) or "all" (splits and dividends: a price compared across days, like
    a prior close, then has no artificial drop on an ex-dividend date); also "raw",
    "dividend". Every bar in one file must use one adjustment.

    The free plan serves historical SIP data except for the most recent 15 minutes.

    A malformed bar raises ValueError, unless ``on_bad_bar`` is given: then it gets the
    symbol and the error and the bar is skipped (a gap, as if it never traded). For broad
    universes, where one bad print in thousands of symbols must not stop the fetch.
    """
    if adjustment not in ADJUSTMENTS:
        raise ValueError(f"adjustment must be one of {ADJUSTMENTS}, got {adjustment!r}")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {TIMEFRAMES}, got {timeframe!r}")
    session = _regular_session if timeframe == "1Min" else (lambda bar: True)

    def keep(bar: Bar) -> bool:  # Alpaca's end is inclusive: a daily bar stamped exactly at end came back
        return bar.ts < end and session(bar)

    params: dict[str, str | int] = {
        "symbols": ",".join(symbols),
        "timeframe": timeframe,
        "start": _rfc3339(start),
        "end": _rfc3339(end),
        "limit": PAGE_LIMIT,
        "feed": feed,
        "adjustment": adjustment,
        "sort": "asc",
    }
    bars: list[Bar] = []
    while True:
        page = http_get(f"{BARS_URL}?{urllib.parse.urlencode(params)}", credentials.headers)
        for symbol, raw_bars in (page.get("bars") or {}).items():
            for raw in raw_bars:
                try:
                    bar = parse_bar(symbol, raw)
                except ValueError as exc:
                    if on_bad_bar is None:
                        raise
                    on_bad_bar(symbol, exc)
                    continue
                if keep(bar):
                    bars.append(bar)
        token = page.get("next_page_token")
        if not token:
            break
        params["page_token"] = token
        log.debug("fetched %d bars so far", len(bars))  # per page: -v only
    bars.sort(key=lambda bar: (bar.ts, bar.symbol))
    return bars


def fetch_assets(credentials: Credentials, *, url: str = ASSETS_URL, http_get: HttpGet = _http_get) -> list[dict]:
    """Every US equity Alpaca lists, active and inactive (delisted), as Alpaca's asset
    records (``symbol``, ``name``, ``exchange``, ``status``, ...)."""
    assets: list[dict] = []
    for status in ("active", "inactive"):
        page = http_get(f"{url}?{urllib.parse.urlencode({'status': status, 'asset_class': 'us_equity'})}", credentials.headers)
        if not isinstance(page, list):
            raise AlpacaError(f"Alpaca assets API returned {type(page).__name__}, not a list")
        assets.extend(page)
    return assets


def _regular_session(bar: Bar) -> bool:
    return minutes_since_open(bar.ts) >= 0 and minutes_until_close(bar.ts) > 0


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# -- live bars (WebSocket) ------------------------------------------------


def parse_stream_message(message: str | bytes) -> list[Bar]:
    """Bars from one stream message. An invalid bar is logged and skipped: one bad print
    must not kill the stream (and with it every open position's stop tracking)."""
    bars = []
    for item in json.loads(message):
        if not isinstance(item, Mapping):
            log.warning("skipping malformed stream record: %r", item)
            continue
        _raise_if_error(item)
        if item.get("T") != "b":
            continue
        try:
            bars.append(parse_bar(item.get("S"), item))
        except ValueError as exc:
            log.warning("skipping invalid bar: %s", exc)
    return bars


class BarStream:
    """Live minute bars. Network drops reconnect with backoff; auth and plan errors are fatal.

    Alpaca doesn't replay bars missed while disconnected, so a reconnect can leave gaps.
    """

    def __init__(
        self,
        credentials: Credentials,
        symbols: Sequence[str],
        *,
        feed: str = "iex",
        connect: Callable = websocket_connect,
        initial_backoff: float = 1.0,
        max_backoff: float = 60.0,
    ) -> None:
        if feed not in STREAM_URLS:
            raise ValueError(f"feed must be one of {sorted(STREAM_URLS)}, got {feed!r}")
        self._credentials = credentials
        self._symbols = list(symbols)
        self._url = STREAM_URLS[feed]
        self._connect = connect
        self._initial_backoff = initial_backoff
        self._max_backoff = max_backoff

    async def bars(self) -> AsyncIterator[Bar]:
        backoff = self._initial_backoff
        while True:
            try:
                async with self._connect(self._url) as socket:
                    await self._handshake(socket)
                    log.info("streaming %d symbols from %s", len(self._symbols), self._url)
                    backoff = self._initial_backoff
                    async for message in socket:
                        for bar in parse_stream_message(message):
                            yield bar
                reason = "server closed the connection"
            except (OSError, WebSocketException) as exc:
                reason = f"{type(exc).__name__}: {exc}"
            log.warning("stream disconnected (%s); reconnecting in %.0fs", reason, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self._max_backoff)

    async def check(self) -> None:
        """Connect, authenticate and subscribe once, then disconnect: an auth or plan error
        (409 insufficient subscription: live SIP needs Alpaca's paid plan) surfaces now,
        before minutes of warm-up, not after."""
        async with self._connect(self._url) as socket:
            await self._handshake(socket)

    async def _handshake(self, socket) -> None:
        await _expect(socket, "success", "connected")
        await socket.send(json.dumps({"action": "auth", "key": self._credentials.key_id, "secret": self._credentials.secret_key}))
        await _expect(socket, "success", "authenticated")
        await socket.send(json.dumps({"action": "subscribe", "bars": self._symbols}))
        await _expect(socket, "subscription")


async def _expect(socket, kind: str, msg: str | None = None) -> None:
    for item in json.loads(await socket.recv()):
        _raise_if_error(item)
        if item.get("T") == kind and msg in (None, item.get("msg")):
            return
    raise AlpacaError(f"unexpected handshake reply from Alpaca, wanted {kind} {msg or ''}".rstrip())
