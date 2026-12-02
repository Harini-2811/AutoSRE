"""Central configuration. Every value can be overridden with an environment
variable (or a .env file in the ai_engine folder)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parent.parent

try:  # python-dotenv is optional
    from dotenv import load_dotenv

    load_dotenv(ENGINE_ROOT / ".env")
except ImportError:  # pragma: no cover
    pass


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    application_name: str = field(default_factory=lambda: _env("APPLICATION_NAME", "Campus PMS"))
    app_service: str = field(default_factory=lambda: _env("APP_SERVICE", "app"))
    db_service: str = field(default_factory=lambda: _env("DB_SERVICE", "db"))

    # High-CPU rule. cpu_percent is "% of the CPU available to the container" (0-100).
    cpu_threshold: float = field(default_factory=lambda: _env_float("CPU_THRESHOLD", 90.0))
    cpu_duration_seconds: float = field(default_factory=lambda: _env_float("CPU_DURATION_SECONDS", 120.0))

    # Analysis backend: "qwen" (fine-tuned model) or "rules" (deterministic baseline).
    backend: str = field(default_factory=lambda: _env("AI_BACKEND", "rules"))
    base_model: str = field(default_factory=lambda: _env("BASE_MODEL", "Qwen/Qwen2.5-Coder-1.5B-Instruct"))
    adapter_path: str = field(default_factory=lambda: _env("ADAPTER_PATH", str(ENGINE_ROOT / "models" / "autosre-qwen-lora")))
    max_new_tokens: int = field(default_factory=lambda: int(_env("MAX_NEW_TOKENS", "512")))
    # If the model output is unusable, fall back to the rule baseline (recorded in the proposal).
    fallback_to_rules: bool = field(default_factory=lambda: _env_bool("FALLBACK_TO_RULES", True))

    # Hand-off to the Recovery Engine.
    recovery_engine_url: str = field(default_factory=lambda: _env("RECOVERY_ENGINE_URL", ""))
    outbox_dir: Path = field(default_factory=lambda: Path(_env("OUTBOX_DIR", str(ENGINE_ROOT / "outbox"))))
    state_db_path: Path = field(default_factory=lambda: Path(_env("STATE_DB_PATH", str(ENGINE_ROOT / "data" / "runtime" / "ai_engine.db"))))
    max_proposals_per_incident: int = field(default_factory=lambda: int(_env("MAX_PROPOSALS_PER_INCIDENT", "3")))


def get_settings() -> Settings:
    return Settings()
