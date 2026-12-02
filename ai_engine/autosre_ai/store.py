"""Small SQLite history of incidents, proposals and feedback.

Needed for the rejection loop: which attempt we are on, which actions were
already rejected, and whether automatic recovery was closed. The database
file is created at runtime and is not committed.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional

from .schemas import IncidentReport, ProposalFeedback, RecoveryProposal

_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    report_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS proposals (
    incident_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    decision TEXT NOT NULL,
    action TEXT,
    proposal_json TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (incident_id, attempt)
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    stage TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT NOT NULL,
    close_automatic_recovery INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._conn()) as c:
            c.executescript(_SCHEMA)
            c.commit()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def save_incident(self, report: IncidentReport) -> None:
        with closing(self._conn()) as c:
            c.execute(
                "INSERT INTO incidents(incident_id, report_json) VALUES(?, ?) "
                "ON CONFLICT(incident_id) DO UPDATE SET report_json=excluded.report_json",
                (report.incident_id, report.model_dump_json()),
            )
            c.commit()

    def get_incident(self, incident_id: str) -> Optional[IncidentReport]:
        with closing(self._conn()) as c:
            row = c.execute("SELECT report_json FROM incidents WHERE incident_id=?", (incident_id,)).fetchone()
        return IncidentReport.model_validate_json(row[0]) if row else None

    def set_status(self, incident_id: str, status: str) -> None:
        with closing(self._conn()) as c:
            c.execute("UPDATE incidents SET status=? WHERE incident_id=?", (status, incident_id))
            c.commit()

    def status(self, incident_id: str) -> Optional[str]:
        with closing(self._conn()) as c:
            row = c.execute("SELECT status FROM incidents WHERE incident_id=?", (incident_id,)).fetchone()
        return row[0] if row else None

    def save_proposal(self, p: RecoveryProposal) -> None:
        with closing(self._conn()) as c:
            c.execute(
                "INSERT OR REPLACE INTO proposals(incident_id, attempt, decision, action, proposal_json) "
                "VALUES(?,?,?,?,?)",
                (p.incident_id, p.proposal_attempt, p.decision.value,
                 p.proposed_action.action.value if p.proposed_action else None, p.model_dump_json()),
            )
            c.commit()

    def proposals(self, incident_id: str) -> list[RecoveryProposal]:
        with closing(self._conn()) as c:
            rows = c.execute(
                "SELECT proposal_json FROM proposals WHERE incident_id=? ORDER BY attempt", (incident_id,)
            ).fetchall()
        return [RecoveryProposal.model_validate_json(r[0]) for r in rows]

    def latest_attempt(self, incident_id: str) -> int:
        with closing(self._conn()) as c:
            row = c.execute("SELECT MAX(attempt) FROM proposals WHERE incident_id=?", (incident_id,)).fetchone()
        return row[0] or 0

    def save_feedback(self, fb: ProposalFeedback) -> None:
        with closing(self._conn()) as c:
            c.execute(
                "INSERT INTO feedback(incident_id, attempt, stage, outcome, reason, close_automatic_recovery) "
                "VALUES(?,?,?,?,?,?)",
                (fb.incident_id, fb.proposal_attempt, fb.stage, fb.outcome, fb.reason, int(fb.close_automatic_recovery)),
            )
            c.commit()

    def rejected_actions(self, incident_id: str) -> set[str]:
        with closing(self._conn()) as c:
            rows = c.execute(
                "SELECT p.action FROM feedback f JOIN proposals p "
                "ON p.incident_id=f.incident_id AND p.attempt=f.attempt "
                "WHERE f.incident_id=? AND p.action IS NOT NULL",
                (incident_id,),
            ).fetchall()
        return {r[0] for r in rows}

    def feedback(self, incident_id: str) -> list[dict]:
        with closing(self._conn()) as c:
            c.row_factory = sqlite3.Row
            rows = c.execute("SELECT * FROM feedback WHERE incident_id=? ORDER BY id", (incident_id,)).fetchall()
        return [dict(r) for r in rows]


def dumps(obj) -> str:
    return json.dumps(obj, default=str, indent=2)
