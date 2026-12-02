import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "training"))

from autosre_ai.config import Settings  # noqa: E402

SAMPLES = ROOT / "samples" / "incidents"


@pytest.fixture
def settings(tmp_path) -> Settings:
    return replace(Settings(), backend="rules", recovery_engine_url="", outbox_dir=tmp_path / "outbox",
                   state_db_path=tmp_path / "state.db", cpu_threshold=90.0, cpu_duration_seconds=120.0)


def load_sample(prefix: str) -> dict:
    path = next(SAMPLES.glob(f"{prefix}_*.json"))
    return json.loads(path.read_text(encoding="utf-8"))
