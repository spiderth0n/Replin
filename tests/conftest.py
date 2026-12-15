import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "voice-coach-mcp"


@pytest.fixture
def sample_path() -> Path:
    return EXAMPLE / "sample-manifest.json"


@pytest.fixture
def example_server() -> list[str]:
    return [sys.executable, str(EXAMPLE / "server.py")]
