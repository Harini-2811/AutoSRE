"""Stand-in for Yogeshwaran's Recovery Engine, for demos and integration tests.

It only RECEIVES proposals and checks them against a copy of the capability
registry rules from the Recovery Engine spec. It executes nothing.

Run:   uvicorn mock_recovery_engine:app --port 8200
Then:  set RECOVERY_ENGINE_URL=http://localhost:8200/recovery/proposals for the AI engine.

Extra demo endpoint:
  POST /recovery/mock/reject/{incident_id}?reason=...   simulates a human rejecting
  the latest proposal and sends that feedback to the AI engine (/ai/feedback).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException

AI_ENGINE_URL = os.environ.get("AI_ENGINE_URL", "http://localhost:8100")
RECEIVED = Path(__file__).resolve().parent / "outbox" / "mock_recovery_received"

REGISTRY = {
    "apply_known_code_patch": {"targets": {"app"}, "required": {"patch_id"}},
    "restart_app": {"targets": {"app"}, "required": set()},
    "restart_database": {"targets": {"db"}, "required": set()},
}
KNOWN_PATCHES = {
    "StudentJobController.java:100:NullPointerException:packageLpa",
    "OfficerDashboardController.java:119:NullPointerException:packageLpa",
    "StudentJobController.java:87:NullPointerException:getLocation",
    "EligibilityService.java:141:NullPointerException:getMinCgpa",
    "FileStorageService.java:43:IllegalArgumentException:originalFilename",
}

app = FastAPI(title="Mock Recovery Engine (receives AI proposals only)")
latest: dict[str, dict] = {}


@app.get("/health")
def health():
    return {"status": "ok", "mock": True}


@app.post("/recovery/proposals")
def receive(proposal: dict):
    for k in ("incident_id", "incident_type", "proposed_action", "reason", "evidence"):
        if k not in proposal:
            raise HTTPException(422, f"missing field {k}")
    pa = proposal.get("proposed_action") or {}
    action, target, params = pa.get("action"), pa.get("target"), pa.get("parameters") or {}
    problems = []
    cap = REGISTRY.get(action)
    if cap is None:
        problems.append(f"action {action!r} is not in the capability registry")
    else:
        if target not in cap["targets"]:
            problems.append(f"target {target!r} not allowed for {action}")
        missing = cap["required"] - set(params)
        if missing:
            problems.append(f"missing parameters {sorted(missing)}")
        if action == "apply_known_code_patch" and params.get("patch_id") not in KNOWN_PATCHES:
            problems.append(f"unknown patch_id {params.get('patch_id')!r}")

    RECEIVED.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    (RECEIVED / f"{proposal['incident_id']}_{stamp}.json").write_text(json.dumps(proposal, indent=2), encoding="utf-8")
    latest[proposal["incident_id"]] = proposal

    ok = not problems
    print(f"[mock-recovery] {proposal['incident_id']} {action} -> {'ACCEPTED' if ok else 'REJECTED'} {problems}")
    return {
        "incident_id": proposal["incident_id"],
        "recovery_status": "AWAITING_FIRST_APPROVAL" if ok else "REJECTED_BY_REGISTRY",
        "proposed_action": pa,
        "sandbox_status": "NOT_STARTED",
        "approval_required": ok,
        "message": "Proposal validated against the capability registry; waiting for human approval."
                   if ok else "; ".join(problems),
    }


@app.post("/recovery/mock/reject/{incident_id}")
def simulate_rejection(incident_id: str, reason: str = "Engineer rejected the proposal", stage: str = "first_approval",
                       close: bool = False):
    p = latest.get(incident_id)
    if p is None:
        raise HTTPException(404, "no proposal received for this incident")
    fb = {"incident_id": incident_id, "proposal_attempt": p.get("proposal_attempt", 1), "stage": stage,
          "outcome": "rejected", "reason": reason, "close_automatic_recovery": close}
    r = requests.post(f"{AI_ENGINE_URL}/ai/feedback", json=fb, timeout=600)
    return {"sent_feedback": fb, "ai_engine_status": r.status_code, "ai_engine_response": r.json()}
