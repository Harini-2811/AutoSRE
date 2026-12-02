"""Hand-off to the (mock) Recovery Engine, and dataset consistency."""

import json
from dataclasses import replace

from conftest import load_sample
from fastapi.testclient import TestClient

import mock_recovery_engine
from autosre_ai import dispatcher
from autosre_ai.analyzer import Analyzer
from autosre_ai.backends import RuleBackend
from autosre_ai.schemas import IncidentReport


def test_dispatch_posts_to_mock_recovery_engine(settings, monkeypatch):
    mock = TestClient(mock_recovery_engine.app)
    monkeypatch.setattr(mock_recovery_engine, "RECEIVED", settings.outbox_dir / "mock_received")

    class _Resp:
        def __init__(self, r):
            self.status_code, self.ok, self._r = r.status_code, r.status_code < 400, r

        def json(self):
            return self._r.json()

    def fake_post(url, data, headers, timeout):
        return _Resp(mock.post("/recovery/proposals", content=data, headers=headers))

    import requests
    monkeypatch.setattr(requests, "post", fake_post)
    s = replace(settings, recovery_engine_url="http://mock/recovery/proposals")
    for prefix, action in [("01", "apply_known_code_patch"), ("06", "restart_app"), ("07", "restart_database")]:
        p = Analyzer(s, RuleBackend()).analyze(IncidentReport.model_validate(load_sample(prefix)))
        res = dispatcher.dispatch(p, s)
        assert res["sent"] is True, res
        assert res["response"]["recovery_status"] == "AWAITING_FIRST_APPROVAL"
        assert res["response"]["proposed_action"]["action"] == action


def test_escalations_are_not_sent(settings):
    s = replace(settings, recovery_engine_url="http://should-not-be-called")
    p = Analyzer(s, RuleBackend()).analyze(IncidentReport.model_validate(load_sample("09")))
    res = dispatcher.dispatch(p, s)
    assert res["sent"] is False and "ESCALATE_TO_HUMAN" in res["note"]


def test_generator_labels_match_rules_and_targets_are_valid_json():
    import random

    from generate_dataset import build, to_sft

    from autosre_ai.catalog import INCIDENT_TYPES
    from autosre_ai.prompts import ASSESSMENT_KEYS

    rows = build(per_type=5, seed=123)  # build() itself asserts label == rules
    assert {r["incident_type"] for r in rows} == set(INCIDENT_TYPES)
    for r in random.Random(0).sample(rows, 20):
        ex = to_sft(r)
        target = json.loads(ex["completion"][0]["content"])
        assert list(target) == ASSESSMENT_KEYS
        assert target["incident_type"] == r["incident_type"]
        assert ex["prompt"][0]["role"] == "system" and ex["prompt"][1]["role"] == "user"
