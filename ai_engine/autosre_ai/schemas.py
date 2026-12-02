"""JSON contracts.

Contract 1 (Monitoring -> AI):         IncidentReport
Contract 2 (AI -> Recovery Engine):    RecoveryProposal
Feedback   (Recovery Engine -> AI):    ProposalFeedback
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


# --------------------------------------------------------------------------
# Contract 1: incident report sent by the Monitoring component
# --------------------------------------------------------------------------
class ContainerState(BaseModel):
    """State of one container, as seen by Monitoring (docker inspect)."""

    status: Literal["running", "exited", "restarting", "paused", "created", "dead", "unknown"] = "unknown"
    health: Literal["healthy", "unhealthy", "starting", "none", "unknown"] = "unknown"
    exit_code: Optional[int] = None


class Metrics(BaseModel):
    """Resource metrics for the application container.

    cpu_percent / cpu_samples are "% of the CPU available to the container"
    (0-100). Docker's own CPUPerc is per core, so Monitoring must divide it by
    the number of cores the container can use.
    """

    cpu_percent: Optional[float] = Field(default=None, ge=0, le=100)
    memory_percent: Optional[float] = Field(default=None, ge=0, le=100)
    cpu_samples: list[float] = Field(default_factory=list, description="Oldest first, each 0-100")
    sample_interval_seconds: Optional[float] = Field(default=None, gt=0)
    response_time_ms: Optional[float] = Field(default=None, ge=0)

    @field_validator("cpu_samples")
    @classmethod
    def _samples_in_range(cls, v: list[float]) -> list[float]:
        if any(s < 0 or s > 100 for s in v):
            raise ValueError("cpu_samples must be between 0 and 100")
        return v


class IncidentReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    incident_id: str = Field(min_length=1, max_length=100)
    application: str = "Campus PMS"
    detected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Monitoring's own label (a hint only; the AI does its own analysis).
    failure_type: Literal["HTTP_500", "APP_EXCEPTION", "HIGH_CPU", "DB_CONNECTION_FAILURE", "APP_DOWN", "UNKNOWN"] = "UNKNOWN"
    endpoint: Optional[str] = None
    http_status: Optional[int] = Field(default=None, ge=100, le=599)
    logs: str = Field(default="", description="Raw log text (stack traces included)")
    metrics: Metrics = Field(default_factory=Metrics)
    app_container: ContainerState = Field(default_factory=ContainerState)
    db_container: ContainerState = Field(default_factory=ContainerState)
    recent_deployment: Optional[str] = None

    @field_validator("logs", mode="before")
    @classmethod
    def _join_log_lines(cls, v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, list):
            return "\n".join(str(x) for x in v)
        return str(v)


# --------------------------------------------------------------------------
# Contract 2: recovery proposal sent to the Recovery Engine
# --------------------------------------------------------------------------
class Decision(str, Enum):
    PROPOSE_RECOVERY = "PROPOSE_RECOVERY"     # sent to the Recovery Engine
    NO_ACTION = "NO_ACTION"                   # e.g. a brief CPU spike: keep monitoring
    ESCALATE_TO_HUMAN = "ESCALATE_TO_HUMAN"   # not a known, safely recoverable incident


class ActionName(str, Enum):
    APPLY_KNOWN_CODE_PATCH = "apply_known_code_patch"
    RESTART_APP = "restart_app"
    RESTART_DATABASE = "restart_database"


class ProposedAction(BaseModel):
    action: ActionName
    target: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class FailureDetails(BaseModel):
    summary: str
    endpoint: Optional[str] = None
    http_status: Optional[int] = None
    exception: Optional[str] = None
    location: Optional[str] = None


class AnalysisInfo(BaseModel):
    backend: str
    model: Optional[str] = None
    fallback_used: bool = False
    guardrail_notes: list[str] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class RecoveryProposal(BaseModel):
    # --- fields from the agreed Recovery Engine contract ---
    incident_id: str
    incident_type: str
    severity: Literal["low", "medium", "high", "critical"]
    application: str
    failure_details: FailureDetails
    evidence: list[str]
    proposed_action: Optional[ProposedAction]
    reason: str
    # --- investigation details (for the human reviewer) ---
    decision: Decision
    probable_cause: str
    confidence: Literal["high", "medium", "low"]
    alternative_causes: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    explanation: str
    requires_human_review: bool = True
    proposal_attempt: int = 1
    analysis: AnalysisInfo


# --------------------------------------------------------------------------
# Feedback from the Recovery Engine (human rejection, etc.)
# --------------------------------------------------------------------------
class ProposalFeedback(BaseModel):
    incident_id: str
    proposal_attempt: int = Field(ge=1)
    stage: Literal["first_approval", "final_approval", "sandbox_test", "production_verification"]
    outcome: Literal["rejected", "failed"]
    reason: str = Field(min_length=1)
    close_automatic_recovery: bool = False
    # Optional fresh evidence collected after the rejection.
    updated_incident: Optional[IncidentReport] = None


class FeedbackResponse(BaseModel):
    incident_id: str
    status: Literal["NEW_PROPOSAL", "ESCALATED", "CLOSED"]
    message: str
    proposal: Optional[RecoveryProposal] = None
    delivery: Optional[dict[str, Any]] = None
