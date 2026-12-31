"""Shared test isolation."""

import logging

import pytest


@pytest.fixture(autouse=True)
def _restore_logging():
    """``cli.main`` reconfigures the root logger onto the sys.stderr of the moment, which
    is a capture stream pytest closes after the test. A later test that logs then prints
    "--- Logging error ---" with the message into its own stderr (seen when
    test_daily_universe's CLI tests ran before test_engine's HALT check)."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    app_level = logging.getLogger("daytrader").level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    logging.getLogger("daytrader").setLevel(app_level)
