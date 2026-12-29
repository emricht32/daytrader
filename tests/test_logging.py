"""B3: verbose logs must never contain Alpaca credentials. Real WebSocket, local server, fake keys."""

import asyncio
import io
import json
import logging
from contextlib import aclosing

import pytest
from websockets.asyncio.server import serve

from daytrader.cli import configure_logging
from daytrader.feeds import alpaca
from daytrader.feeds.alpaca import BarStream, Credentials

KEY_ID = "PKFAKE0123456789ABCD"  # real Alpaca lengths: 20-char key id, 40-char secret
SECRET = "fakeSecretFAKEsecret0123456789abcdefghij"


async def alpaca_like(socket):
    await socket.send('[{"T":"success","msg":"connected"}]')
    await socket.recv()  # auth frame: this is what must never reach a log
    await socket.send('[{"T":"success","msg":"authenticated"}]')
    await socket.recv()
    await socket.send('[{"T":"subscription","bars":["AAPL"]}]')
    bar = {"T": "b", "S": "AAPL", "t": "2026-01-05T15:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}
    await socket.send(json.dumps([bar]))
    await socket.wait_closed()


async def one_bar_over_a_real_socket(monkeypatch):
    async with serve(alpaca_like, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setitem(alpaca.STREAM_URLS, "test", f"ws://127.0.0.1:{port}")
        stream = BarStream(Credentials(KEY_ID, SECRET), ["AAPL"], feed="test")
        async with aclosing(stream.bars()) as bars:
            async for bar in bars:
                return bar


@pytest.fixture
def restore_logging():
    loggers = [logging.getLogger(name) for name in ("", "daytrader", "websockets")]
    saved = [(lg, lg.level, list(lg.handlers)) for lg in loggers]
    yield
    for lg, level, handlers in saved:
        lg.setLevel(level)
        lg.handlers[:] = handlers


@pytest.mark.parametrize("verbose", [True, False])
def test_logs_never_contain_credentials(monkeypatch, restore_logging, verbose):
    output = io.StringIO()
    configure_logging(verbose=verbose, command="paper", stream=output)

    bar = asyncio.run(one_bar_over_a_real_socket(monkeypatch))

    logged = output.getvalue()
    assert bar.symbol == "AAPL"
    assert "streaming 1 symbols" in logged  # application diagnostics still visible
    for credential in (KEY_ID, SECRET):
        # Every 8-char window, not just the prefix: the original leak exposed the secret's SUFFIX.
        fragments = {credential[i : i + 8] for i in range(len(credential) - 7)}
        leaked = sorted(fragment for fragment in fragments if fragment in logged)
        assert not leaked, f"credential fragments {leaked} in logs:\n{logged}"


def test_fragment_check_catches_a_suffix_leak():
    """Guard the guard: the assertion above must fire on the historical partial-secret leak."""
    logged = f"> TEXT '{{\"secret\": \"...{SECRET[-20:]}\"}}'"
    fragments = {SECRET[i : i + 8] for i in range(len(SECRET) - 7)}
    assert any(fragment in logged for fragment in fragments)
