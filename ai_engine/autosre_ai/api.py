"""FastAPI service for the AI Investigation Engine.

Run:  uvicorn autosre_ai.api:app --port 8100
"""

from __future__ import annotations

from typing import Optional

from fastapi import FastAPI, HTTPException

from .analyzer import Analyzer, human_summary
from .backends import Backend
from .config import Settings, get_settings
from .dispatcher import dispatch, write_outbox
from .schemas import Decision, FeedbackResponse, IncidentReport, ProposalFeedback
from .store import Store


def create_app(settings: Optional[Settings] = None, backend: Optional[Backend] = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="AutoSRE AI Investigation Engine", version="0.1.0")
    state: dict = {"analyzer": None, "store": Store(settings.state_db_path)}

    def analyzer() -> Analyzer:
        if state["analyzer"] is None:  # model is loaded on first use
            state["analyzer"] = Analyzer(settings, backend)
        return state["analyzer"]

    store: Store = state["store"]

    @app.get("/health")
    def health():
        a = state["analyzer"]
        return {
            "status": "ok",
            "backend": settings.backend,
            "model_loaded": a is not None,
            "model": getattr(a.backend, "model_id", None) if a else None,
            "recovery_engine_url": settings.recovery_engine_url or None,
        }

    @app.post("/ai/analyze")
    def analyze_only(report: IncidentReport):
        """Analyse without storing or sending anything (for testing)."""
        p = analyzer().analyze(report)
        return {"proposal": p, "human_summary": human_summary(p)}

    @app.post("/ai/incidents")
    def receive_incident(report: IncidentReport):
        """Main entry point for Monitoring: analyse, record, and hand off."""
        if store.latest_attempt(report.incident_id) > 0:
            raise HTTPException(409, f"Incident {report.incident_id} was already analysed. "
                                     "Use /ai/feedback for re-analysis.")
        store.save_incident(report)
        p = analyzer().analyze(report, attempt=1)
        store.save_proposal(p)
        delivery = dispatch(p, settings)
        if p.decision != Decision.PROPOSE_RECOVERY:
            store.set_status(report.incident_id, p.decision.value)
        else:
            store.set_status(report.incident_id, "PROPOSED")
        return {"proposal": p, "human_summary": human_summary(p), "delivery": delivery}

    @app.post("/ai/feedback", response_model=FeedbackResponse)
    def feedback(fb: ProposalFeedback):
        """Recovery Engine reports a rejected/failed proposal; we re-investigate."""
        report = store.get_incident(fb.incident_id)
        if report is None:
            raise HTTPException(404, f"Unknown incident {fb.incident_id}")
        if fb.proposal_attempt != store.latest_attempt(fb.incident_id):
            raise HTTPException(409, f"Feedback is for attempt {fb.proposal_attempt}, "
                                     f"latest is {store.latest_attempt(fb.incident_id)}.")
        store.save_feedback(fb)

        if fb.close_automatic_recovery:
            store.set_status(fb.incident_id, "CLOSED")
            return FeedbackResponse(incident_id=fb.incident_id, status="CLOSED",
                                    message="Automatic recovery closed by the engineer. Escalated to a human.")

        attempt = fb.proposal_attempt + 1
        if attempt > settings.max_proposals_per_incident:
            store.set_status(fb.incident_id, "ESCALATED")
            return FeedbackResponse(incident_id=fb.incident_id, status="ESCALATED",
                                    message=f"Reached the limit of {settings.max_proposals_per_incident} "
                                            "proposals. Escalated to a human engineer.")

        if fb.updated_incident is not None:
            if fb.updated_incident.incident_id != fb.incident_id:
                raise HTTPException(422, "updated_incident.incident_id must match incident_id")
            report = fb.updated_incident
            store.save_incident(report)

        p = analyzer().analyze(report, attempt=attempt, rejected_actions=store.rejected_actions(fb.incident_id))
        p.analysis.guardrail_notes.append(f"Re-analysis after {fb.stage} {fb.outcome}: {fb.reason}")
        store.save_proposal(p)

        if p.decision != Decision.PROPOSE_RECOVERY:
            write_outbox(p, settings)
            store.set_status(fb.incident_id, "ESCALATED")
            return FeedbackResponse(incident_id=fb.incident_id, status="ESCALATED", proposal=p,
                                    message="No different safe recovery is available. Escalated to a human.")
        delivery = dispatch(p, settings)
        store.set_status(fb.incident_id, "PROPOSED")
        return FeedbackResponse(incident_id=fb.incident_id, status="NEW_PROPOSAL", proposal=p,
                                delivery=delivery, message=f"New proposal (attempt {attempt}) sent.")

    @app.get("/ai/incidents/{incident_id}")
    def get_incident(incident_id: str):
        report = store.get_incident(incident_id)
        if report is None:
            raise HTTPException(404, f"Unknown incident {incident_id}")
        return {
            "incident": report,
            "status": store.status(incident_id),
            "proposals": store.proposals(incident_id),
            "feedback": store.feedback(incident_id),
        }

    return app


app = create_app()
