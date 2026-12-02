import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

CONFIG_DIR = ROOT / "infrastructure" / "zulip"


@pytest.fixture
def desired():
    from forge_zulip import config

    return config.load(CONFIG_DIR)


@pytest.fixture
def fake():
    from fake_zulip import FakeZulip

    return FakeZulip()
