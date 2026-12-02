"""Hand-off of proposals to the Recovery Engine.

Every proposal is written to the outbox as a JSON file. Proposals with
decision PROPOSE_RECOVERY are also POSTed to RECOVERY_ENGINE_URL when it is
configured. NO_ACTION / ESCALATE_TO_HUMAN results are never sent to the
Recovery Engine (it has nothing to execute); they go to outbox/escalations.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import Settings
from .schemas import Decision, RecoveryProposal


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


def write_outbox(p: RecoveryProposal, settings: Settings) -> Path:
    sub = "proposals" if p.decision == Decision.PROPOSE_RECOVERY else "escalations"
    folder = settings.outbox_dir / sub
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_safe(p.incident_id)}_attempt{p.proposal_attempt}.json"
    path.write_text(p.model_dump_json(indent=2), encoding="utf-8")
    return path


def dispatch(p: RecoveryProposal, settings: Settings) -> dict[str, Any]:
    result: dict[str, Any] = {"outbox_file": str(write_outbox(p, settings)), "sent": False}
    if p.decision != Decision.PROPOSE_RECOVERY:
        result["note"] = f"{p.decision.value}: not sent to the Recovery Engine."
        return result
    if not settings.recovery_engine_url:
        result["note"] = "RECOVERY_ENGINE_URL not set; proposal saved to outbox only."
        return result
    import requests

    try:
        r = requests.post(
            settings.recovery_engine_url,
            data=p.model_dump_json(),
            headers={"Content-Type": "application/json"},
            timeout=15,
        )
        result["status_code"] = r.status_code
        try:
            result["response"] = r.json()
        except ValueError:
            result["response"] = r.text[:500]
        result["sent"] = r.ok
    except requests.RequestException as e:
        result["error"] = f"Could not reach Recovery Engine: {e}"
    return result


def load_proposal(path: Path) -> RecoveryProposal:
    return RecoveryProposal.model_validate(json.loads(path.read_text(encoding="utf-8")))
