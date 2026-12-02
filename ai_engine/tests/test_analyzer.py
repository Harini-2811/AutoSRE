"""Analyzer + guardrails. A misbehaving model must never produce an unsafe action."""

import json

import pytest
from conftest import SAMPLES, load_sample

from autosre_ai.analyzer import Analyzer, human_summary
from autosre_ai.backends import RuleBackend, parse_json_object
from autosre_ai.catalog import CATALOG, build_assessment
from autosre_ai.evidence import extract_facts
from autosre_ai.schemas import Decision, IncidentReport


class FakeBackend:
    """Returns a fixed (possibly wrong) answer, like a badly behaved model."""

    name = "fake"
    model_id = "fake-model"

    def __init__(self, answer):
        self.answer = answer

    def assess(self, facts):
        if isinstance(self.answer, str):
            return parse_json_object(self.answer), self.answer
        return self.answer, json.dumps(self.answer)


def report(prefix: str) -> IncidentReport:
    return IncidentReport.model_validate(load_sample(prefix))


@pytest.mark.parametrize("path", sorted(SAMPLES.glob("*.json")), ids=lambda p: p.stem)
def test_every_sample_gets_registered_recovery(path, settings):
    expected = path.stem.split("_", 1)[1].upper()
    p = Analyzer(settings, RuleBackend()).analyze(IncidentReport.model_validate(json.loads(path.read_text())))
    t = CATALOG[expected]
    assert p.incident_type == expected
    assert p.decision == t.decision
    assert (p.proposed_action.action if p.proposed_action else None) == t.action
    assert p.requires_human_review is True
    assert human_summary(p)


def test_code_patch_proposal_uses_recovery_engine_signature(settings):
    p = Analyzer(settings, RuleBackend()).analyze(report("04"))
    assert p.proposed_action.action.value == "apply_known_code_patch"
    assert p.proposed_action.target == "app"
    assert p.proposed_action.parameters["patch_id"] == "EligibilityService.java:141:NullPointerException:getMinCgpa"


def test_db_restart_targets_db_service_and_preserves_volume(settings):
    p = Analyzer(settings, RuleBackend()).analyze(report("07"))
    assert p.proposed_action.action.value == "restart_database"
    assert p.proposed_action.target == "db"
    assert p.proposed_action.parameters["preserve_volume"] is True


def test_model_choosing_wrong_action_is_escalated(settings):
    # Model claims a NPE incident should restart the database.
    bad = {"incident_type": "NPE_MIN_CGPA_ELIGIBILITY", "decision": "PROPOSE_RECOVERY",
           "action": "restart_database", "target_role": "db", "patch_id": None,
           "probable_cause": "x", "evidence": [], "confidence": "high", "explanation": "x"}
    p = Analyzer(settings, FakeBackend(bad)).analyze(report("04"))
    assert p.decision == Decision.ESCALATE_TO_HUMAN
    assert p.proposed_action is None
    assert any("registered value" in n for n in p.analysis.guardrail_notes)


def test_model_inventing_patch_id_is_escalated(settings):
    a = build_assessment("NPE_PACKAGE_JOB_FILTER", extract_facts(report("01"), settings))
    a["patch_id"] = "rm -rf /"
    p = Analyzer(settings, FakeBackend(a)).analyze(report("01"))
    assert p.proposed_action is None and p.decision == Decision.ESCALATE_TO_HUMAN


def test_invalid_json_falls_back_to_rules_and_is_recorded(settings):
    p = Analyzer(settings, FakeBackend("Sure! The answer is restart everything")).analyze(report("07"))
    assert p.analysis.fallback_used is True
    assert p.incident_type == "DB_CONNECTION_FAILURE"
    assert any("not valid JSON" in n for n in p.analysis.guardrail_notes)


def test_invalid_json_without_fallback_escalates(settings):
    from dataclasses import replace
    s = replace(settings, fallback_to_rules=False)
    p = Analyzer(s, FakeBackend("garbage")).analyze(report("07"))
    assert p.decision == Decision.ESCALATE_TO_HUMAN and p.proposed_action is None


def test_unknown_type_from_model_is_not_trusted(settings):
    p = Analyzer(settings, FakeBackend({"incident_type": "DELETE_VOLUME"})).analyze(report("10"))
    assert p.analysis.fallback_used and p.incident_type == "DB_NETWORK_ISSUE" and p.proposed_action is None


def test_previously_rejected_action_is_not_proposed_again(settings):
    p = Analyzer(settings, RuleBackend()).analyze(report("06"), attempt=2, rejected_actions={"restart_app"})
    assert p.decision == Decision.ESCALATE_TO_HUMAN and p.proposed_action is None
    assert p.proposal_attempt == 2


def test_healthy_db_with_connection_errors_never_restarts_db(settings):
    for prefix in ("09", "10", "11"):
        p = Analyzer(settings, RuleBackend()).analyze(report(prefix))
        assert p.proposed_action is None, prefix


def test_parse_json_object_handles_fences_and_trailing_text():
    assert parse_json_object('```json\n{"a": "}"}\n```\nthanks') == {"a": "}"}
    assert parse_json_object("no json here") is None
