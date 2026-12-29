from datetime import time
from pathlib import Path

import pytest

from daytrader.config import Settings, load_settings

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"


def test_repo_config_matches_defaults():
    assert load_settings(REPO_CONFIG) == Settings()


def test_overrides_and_coercion(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[risk]\nflatten_at = "15:50"\nexcluded_symbols = ["wmt", "tsla"]\n')
    risk = load_settings(path).risk
    assert risk.flatten_at == time(15, 50)
    assert risk.excluded_symbols == {"WMT", "TSLA"}


@pytest.mark.parametrize("body", ["[risk]\nmax_daly_loss_pct = 5\n", "[riks]\n", "[strategy.vwap]\n"])
def test_typos_are_errors(tmp_path, body):
    path = tmp_path / "c.toml"
    path.write_text(body)
    with pytest.raises(ValueError, match="unknown keys"):
        load_settings(path)
