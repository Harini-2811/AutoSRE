"""API contract tests (rule backend, temporary outbox/state)."""

import json
from dataclasses import replace

import pytest
from conftest import load_sample
from fastapi.testclient import TestClient

from autosre_ai.api import create_app
from autosre_ai.backends import RuleBackend


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings, RuleBackend()))


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_incident_produces_proposal_and_outbox_file(client, settings):
    r = client.post("/ai/incidents", json=load_sample("01"))
    assert r.status_code == 200
    body = r.json()
    p = body["proposal"]
    for k in ("incident_id", "incident_type", "severity", "application", "failure_details",
              "evidence", "proposed_action", "reason"):
        assert k in p
    assert p["proposed_action"]["action"] == "apply_known_code_patch"
    assert body["delivery"]["sent"] is False  # no RECOVERY_ENGINE_URL in tests
    files = list((settings.outbox_dir / "proposals").glob("*.json"))
    assert len(files) == 1 and json.loads(files[0].read_text())["incident_id"] == p["incident_id"]


def test_escalation_goes_to_escalations_folder(client, settings):
    client.post("/ai/incidents", json=load_sample("10"))
    assert list((settings.outbox_dir / "escalations").glob("*.json"))
    assert not (settings.outbox_dir / "proposals").exists()


def test_duplicate_incident_rejected(client):
    client.post("/ai/incidents", json=load_sample("01"))
    assert client.post("/ai/incidents", json=load_sample("01")).status_code == 409


def test_malformed_incident_rejected(client):
    bad = load_sample("06")
    bad["metrics"]["cpu_samples"] = [250.0]
    assert client.post("/ai/incidents", json=bad).status_code == 422
    assert client.post("/ai/incidents", json={"logs": "x"}).status_code == 422


def test_rejection_of_only_recovery_escalates(client):
    inc = load_sample("06")
    client.post("/ai/incidents", json=inc)
    r = client.post("/ai/feedback", json={"incident_id": inc["incident_id"], "proposal_attempt": 1,
                                          "stage": "final_approval", "outcome": "rejected",
                                          "reason": "Peak placement hour, do not restart"})
    assert r.status_code == 200
    assert r.json()["status"] == "ESCALATED"
    hist = client.get(f"/ai/incidents/{inc['incident_id']}").json()
    assert len(hist["proposals"]) == 2 and hist["status"] == "ESCALATED"


def test_rejection_with_new_evidence_produces_new_proposal(client):
    inc = load_sample("10")               # DB errors, DB healthy -> escalated
    client.post("/ai/incidents", json=inc)
    updated = dict(inc, db_container={"status": "exited", "health": "unknown", "exit_code": 137})
    r = client.post("/ai/feedback", json={"incident_id": inc["incident_id"], "proposal_attempt": 1,
                                          "stage": "first_approval", "outcome": "rejected",
                                          "reason": "DB container has now crashed", "updated_incident": updated})
    body = r.json()
    assert body["status"] == "NEW_PROPOSAL"
    assert body["proposal"]["proposed_action"]["action"] == "restart_database"
    assert body["proposal"]["proposal_attempt"] == 2


def test_close_automatic_recovery(client):
    inc = load_sample("01")
    client.post("/ai/incidents", json=inc)
    r = client.post("/ai/feedback", json={"incident_id": inc["incident_id"], "proposal_attempt": 1,
                                          "stage": "first_approval", "outcome": "rejected",
                                          "reason": "will fix manually", "close_automatic_recovery": True})
    assert r.json()["status"] == "CLOSED"


def test_attempt_limit(settings):
    c = TestClient(create_app(replace(settings, max_proposals_per_incident=1), RuleBackend()))
    inc = load_sample("01")
    c.post("/ai/incidents", json=inc)
    r = c.post("/ai/feedback", json={"incident_id": inc["incident_id"], "proposal_attempt": 1,
                                     "stage": "sandbox_test", "outcome": "failed", "reason": "compile error"})
    assert r.json()["status"] == "ESCALATED" and "limit" in r.json()["message"]


def test_feedback_for_unknown_incident(client):
    r = client.post("/ai/feedback", json={"incident_id": "nope", "proposal_attempt": 1, "stage": "first_approval",
                                          "outcome": "rejected", "reason": "x"})
    assert r.status_code == 404
