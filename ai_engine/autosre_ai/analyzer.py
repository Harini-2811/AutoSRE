"""Incident analysis pipeline: facts -> model -> guardrails -> RecoveryProposal."""

from __future__ import annotations

from typing import Iterable, Optional

from .backends import Backend, RuleBackend, make_backend
from .catalog import CATALOG, action_parameters, resolve_target
from .config import Settings, get_settings
from .evidence import Facts, extract_facts
from .schemas import (
    AnalysisInfo,
    Decision,
    FailureDetails,
    IncidentReport,
    ProposedAction,
    RecoveryProposal,
)

_CONFIDENCE = {"high", "medium", "low"}


def _str_list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    if isinstance(v, str) and v.strip():
        return [v]
    return []


class Analyzer:
    def __init__(self, settings: Optional[Settings] = None, backend: Optional[Backend] = None):
        self.settings = settings or get_settings()
        self.backend = backend or make_backend(self.settings)
        self._rules = RuleBackend()

    # ------------------------------------------------------------------
    def _check(self, a: Optional[dict], notes: list[str]) -> Optional[dict]:
        """Return the assessment if it is structurally usable, else None."""
        if a is None:
            notes.append("Model output was not valid JSON.")
            return None
        t = a.get("incident_type")
        if t not in CATALOG:
            notes.append(f"Model returned unknown incident_type {t!r}.")
            return None
        return a

    def _consistent(self, a: dict, notes: list[str]) -> bool:
        """The model's action must equal the registered recovery for its type."""
        t = CATALOG[a["incident_type"]]
        expected = {
            "decision": t.decision.value,
            "action": t.action.value if t.action else None,
            "target_role": t.target_role,
            "patch_id": t.patch_id,
        }
        ok = True
        for k, v in expected.items():
            if a.get(k) != v:
                notes.append(f"Model said {k}={a.get(k)!r} but the registered value for {t.name} is {v!r}.")
                ok = False
        return ok

    # ------------------------------------------------------------------
    def analyze(
        self,
        report: IncidentReport,
        attempt: int = 1,
        rejected_actions: Iterable[str] = (),
    ) -> RecoveryProposal:
        facts: Facts = extract_facts(report, self.settings)
        notes: list[str] = []
        fallback = False

        a, _raw = self.backend.assess(facts)
        a = self._check(a, notes)
        if a is None and self.settings.fallback_to_rules and self.backend.name != "rules":
            a, _ = self._rules.assess(facts)
            fallback = True
            notes.append("Fell back to the rule-based baseline.")
        if a is None:
            from .catalog import build_assessment
            a = build_assessment("UNKNOWN_ERROR", facts)
            notes.append("Escalating because no usable analysis was produced.")

        t = CATALOG[a["incident_type"]]
        decision = t.decision
        if not self._consistent(a, notes):
            decision = Decision.ESCALATE_TO_HUMAN
            notes.append("Escalating: model output disagrees with the capability registry.")

        rejected = set(rejected_actions)
        if decision == Decision.PROPOSE_RECOVERY and t.action and t.action.value in rejected:
            decision = Decision.ESCALATE_TO_HUMAN
            notes.append(f"Escalating: '{t.action.value}' was already rejected for this incident and is the "
                         f"only registered recovery for {t.name}.")

        proposed = None
        if decision == Decision.PROPOSE_RECOVERY and t.action:
            proposed = ProposedAction(
                action=t.action,
                target=resolve_target(t, self.settings),
                parameters=action_parameters(t, self.settings),
            )

        confidence = a.get("confidence") if a.get("confidence") in _CONFIDENCE else "low"
        probable_cause = str(a.get("probable_cause") or t.title)
        explanation = str(a.get("explanation") or probable_cause)
        if decision != t.decision and notes:
            explanation += " NOTE: " + " ".join(n for n in notes if n.startswith("Escalating"))

        summary = t.title + (f" ({report.endpoint})" if report.endpoint else "")
        return RecoveryProposal(
            incident_id=report.incident_id,
            incident_type=t.name,
            severity=t.severity,
            application=report.application,
            failure_details=FailureDetails(
                summary=summary,
                endpoint=report.endpoint,
                http_status=report.http_status,
                exception=facts.root_exception,
                location=facts.top_app_frame,
            ),
            evidence=_str_list(a.get("evidence")),
            proposed_action=proposed,
            reason=probable_cause if proposed else explanation,
            decision=decision,
            probable_cause=probable_cause,
            confidence=confidence,
            alternative_causes=_str_list(a.get("alternative_causes")),
            missing_information=_str_list(a.get("missing_information")),
            risks=_str_list(a.get("risks")),
            explanation=explanation,
            requires_human_review=True,
            proposal_attempt=attempt,
            analysis=AnalysisInfo(
                backend=self.backend.name if not fallback else f"{self.backend.name}->rules",
                model=getattr(self.backend, "model_id", None),
                fallback_used=fallback,
                guardrail_notes=notes,
            ),
        )


def human_summary(p: RecoveryProposal) -> str:
    """Plain-text explanation for the human engineer."""
    lines = [
        f"Incident {p.incident_id}  [{p.severity.upper()}]  {p.failure_details.summary}",
        f"Type      : {p.incident_type}",
        f"Decision  : {p.decision.value}",
    ]
    if p.proposed_action:
        params = ", ".join(f"{k}={v}" for k, v in p.proposed_action.parameters.items())
        lines.append(f"Action    : {p.proposed_action.action.value} on '{p.proposed_action.target}' ({params})")
    lines += [
        f"Confidence: {p.confidence}",
        "",
        "What happened / why:",
        f"  {p.explanation}",
        "",
        "Evidence:",
        *[f"  - {e}" for e in p.evidence],
    ]
    if p.risks:
        lines += ["", "Risks:", *[f"  - {r}" for r in p.risks]]
    if p.alternative_causes:
        lines += ["", "Other possible causes:", *[f"  - {r}" for r in p.alternative_causes]]
    if p.missing_information:
        lines += ["", "Missing information:", *[f"  - {r}" for r in p.missing_information]]
    if p.analysis.guardrail_notes:
        lines += ["", "Guardrail notes:", *[f"  - {r}" for r in p.analysis.guardrail_notes]]
    lines += ["", "Requires human approval before any test or production change."]
    return "\n".join(lines)
