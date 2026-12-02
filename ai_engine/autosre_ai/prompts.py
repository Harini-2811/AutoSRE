"""Prompt format shared by training and inference.

Training and runtime MUST build prompts with these functions, otherwise the
fine-tuned model sees a different input format than it was trained on.
"""

from __future__ import annotations

import json

from .catalog import CATALOG
from .evidence import Facts, render_facts

_TYPE_LINES = "\n".join(
    f"- {t.name}: {t.title} -> "
    + (f"{t.action.value} ({t.target_role}" + (f", patch_id={t.patch_id}" if t.patch_id else "") + ")"
       if t.action else t.decision.value)
    for t in CATALOG.values()
)

SYSTEM_PROMPT = f"""You are the AutoSRE investigation engine for the Campus Placement Management System (Spring Boot + MySQL in Docker).
You receive facts extracted from one incident and a log excerpt. Decide which known incident type it is and recommend the registered recovery for that type.

Rules:
- Use only the evidence given. Do not invent log lines, numbers or files.
- Choose exactly one incident type from the list. If nothing matches exactly, use UNKNOWN_ERROR.
- A code patch matches only if the exception, the failing file:line and the null value all match.
- Restart the database only if the db container is not running or is unhealthy. Connection errors with a healthy database are DB_NETWORK_ISSUE; access denied is DB_AUTH_FAILURE.
- High CPU needs a restart only if it is sustained (longest_run_above_threshold_s >= required_s). Otherwise it is HIGH_CPU_TRANSIENT.
- You never execute anything. A human approves every action.

Incident types and their only allowed recovery:
{_TYPE_LINES}

Reply with one JSON object with keys: incident_type, decision, action, target_role, patch_id, severity, probable_cause, evidence, confidence, alternative_causes, missing_information, risks, explanation."""


def user_message(facts: Facts) -> str:
    excerpt = "\n".join(facts.log_excerpt) if facts.log_excerpt else "(no log lines)"
    return f"INCIDENT FACTS\n{render_facts(facts)}\n\nLOG EXCERPT\n{excerpt}"


def build_messages(facts: Facts) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message(facts)},
    ]


ASSESSMENT_KEYS = ["incident_type", "decision", "action", "target_role", "patch_id", "severity",
                   "probable_cause", "evidence", "confidence", "alternative_causes",
                   "missing_information", "risks", "explanation"]


def serialize_assessment(assessment: dict) -> str:
    """Canonical JSON text for a training target (stable key order)."""
    return json.dumps({k: assessment.get(k) for k in ASSESSMENT_KEYS}, ensure_ascii=False)
