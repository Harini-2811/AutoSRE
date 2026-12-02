"""Catalog of incident types the AI engine knows, and the ONE recovery each
type is allowed to propose.

The catalog is the authority: the model chooses the incident type and writes
the explanation, but the action / target / parameters that leave this engine
always come from here. A model can therefore never invent a shell command or
a new action.

Patch IDs are the exact `error_signature` values in the Recovery Engine's
known-incident database (Yogeshwaran's incident_store.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .config import Settings
from .evidence import Facts
from .schemas import ActionName, Decision


@dataclass(frozen=True)
class IncidentType:
    name: str
    title: str
    decision: Decision
    severity: str
    action: Optional[ActionName] = None
    target_role: Optional[str] = None          # "app" | "db" -> resolved via Settings
    patch_id: Optional[str] = None
    file_path: Optional[str] = None
    tags: tuple[str, ...] = field(default_factory=tuple)


SRC = "src/main/java/com/placement"

CATALOG: dict[str, IncidentType] = {t.name: t for t in [
    # ---- Java runtime errors with a known, pre-approved code patch ----
    IncidentType(
        "NPE_PACKAGE_JOB_FILTER", "Null package (LPA) in student job filter",
        Decision.PROPOSE_RECOVERY, "high", ActionName.APPLY_KNOWN_CODE_PATCH, "app",
        "StudentJobController.java:100:NullPointerException:packageLpa",
        f"{SRC}/controller/StudentJobController.java"),
    IncidentType(
        "NPE_PACKAGE_OFFICER_DASHBOARD", "Null package (LPA) in officer dashboard salary chart",
        Decision.PROPOSE_RECOVERY, "high", ActionName.APPLY_KNOWN_CODE_PATCH, "app",
        "OfficerDashboardController.java:119:NullPointerException:packageLpa",
        f"{SRC}/controller/OfficerDashboardController.java"),
    IncidentType(
        "NPE_LOCATION_KEYWORD_SEARCH", "Null location / skills in job keyword search",
        Decision.PROPOSE_RECOVERY, "high", ActionName.APPLY_KNOWN_CODE_PATCH, "app",
        "StudentJobController.java:87:NullPointerException:getLocation",
        f"{SRC}/controller/StudentJobController.java"),
    IncidentType(
        "NPE_MIN_CGPA_ELIGIBILITY", "Null minimum CGPA in eligibility check",
        Decision.PROPOSE_RECOVERY, "high", ActionName.APPLY_KNOWN_CODE_PATCH, "app",
        "EligibilityService.java:141:NullPointerException:getMinCgpa",
        f"{SRC}/service/EligibilityService.java"),
    IncidentType(
        "INVALID_RESUME_FILENAME", "Resume upload rejected: missing/invalid file name",
        Decision.PROPOSE_RECOVERY, "low", ActionName.APPLY_KNOWN_CODE_PATCH, "app",
        "FileStorageService.java:43:IllegalArgumentException:originalFilename",
        f"{SRC}/service/FileStorageService.java"),
    # ---- Infrastructure incidents ----
    IncidentType(
        "HIGH_CPU_SUSTAINED", "Sustained high CPU in application container",
        Decision.PROPOSE_RECOVERY, "high", ActionName.RESTART_APP, "app"),
    IncidentType(
        "DB_CONNECTION_FAILURE", "Database container down or unhealthy",
        Decision.PROPOSE_RECOVERY, "critical", ActionName.RESTART_DATABASE, "db"),
    # ---- Look-alikes that must NOT trigger the obvious action ----
    IncidentType("HIGH_CPU_TRANSIENT", "Brief CPU spike (not sustained)", Decision.NO_ACTION, "low"),
    IncidentType("DB_AUTH_FAILURE", "Database rejects application credentials", Decision.ESCALATE_TO_HUMAN, "critical"),
    IncidentType("DB_NETWORK_ISSUE", "App cannot reach a healthy database (network/DNS/config)", Decision.ESCALATE_TO_HUMAN, "critical"),
    IncidentType("DB_CONNECTIVITY_UNVERIFIED", "DB connection errors but database state unknown", Decision.ESCALATE_TO_HUMAN, "high"),
    IncidentType("UNKNOWN_ERROR", "Error with no registered safe recovery", Decision.ESCALATE_TO_HUMAN, "medium"),
]}

INCIDENT_TYPES = list(CATALOG)


def resolve_target(t: IncidentType, settings: Settings) -> Optional[str]:
    if t.target_role == "app":
        return settings.app_service
    if t.target_role == "db":
        return settings.db_service
    return None


def action_parameters(t: IncidentType, settings: Settings) -> dict:
    if t.action == ActionName.APPLY_KNOWN_CODE_PATCH:
        return {"patch_id": t.patch_id, "file_path": t.file_path}
    if t.action == ActionName.RESTART_APP:
        return {"service": settings.app_service}
    if t.action == ActionName.RESTART_DATABASE:
        return {"service": settings.db_service, "preserve_volume": True}
    return {}


# --------------------------------------------------------------------------
# Rule-based classifier (baseline + fallback). Mirrors the labelling rules
# used to build the training data.
# --------------------------------------------------------------------------
_KEYWORD_LINES = {"StudentJobController.java:85", "StudentJobController.java:86",
                  "StudentJobController.java:87", "StudentJobController.java:88"}


def classify(f: Facts) -> str:
    root = f.root_exception_type or ""
    loc = f.location or ""
    null = f.null_value or ""
    rootmsg = f.root_exception or ""

    if root == "java.lang.NullPointerException":
        if loc == "StudentJobController.java:100" and "getPackageLpa" in null:
            return "NPE_PACKAGE_JOB_FILTER"
        if loc == "OfficerDashboardController.java:119" and "getPackageLpa" in null:
            return "NPE_PACKAGE_OFFICER_DASHBOARD"
        if loc in _KEYWORD_LINES:
            return "NPE_LOCATION_KEYWORD_SEARCH"
        if loc == "EligibilityService.java:141" and "getMinCgpa" in null:
            return "NPE_MIN_CGPA_ELIGIBILITY"
        return "UNKNOWN_ERROR"

    if root == "java.lang.IllegalArgumentException" and loc.startswith("FileStorageService.java") \
            and "Only PDF files are allowed" in rootmsg:
        return "INVALID_RESUME_FILENAME"

    if f.db_markers:
        if "ACCESS_DENIED" in f.db_markers:
            return "DB_AUTH_FAILURE"
        db = f.db_container
        if db.startswith(("exited", "dead", "restarting")) or "(unhealthy)" in db:
            return "DB_CONNECTION_FAILURE"
        if db.startswith("running"):
            return "DB_NETWORK_ISSUE"
        return "DB_CONNECTIVITY_UNVERIFIED"

    if root:
        return "UNKNOWN_ERROR"

    if f.cpu and f.cpu.max is not None and f.cpu.max >= f.cpu.threshold:
        return "HIGH_CPU_SUSTAINED" if f.cpu.sustained else "HIGH_CPU_TRANSIENT"

    return "UNKNOWN_ERROR"


# --------------------------------------------------------------------------
# Assessment text. Used to write the training targets and by the rule
# backend, so both "speak" the same format.
# --------------------------------------------------------------------------
def _http(f: Facts) -> str:
    if f.http_status and f.endpoint:
        return f"HTTP {f.http_status} on {f.endpoint}"
    if f.endpoint:
        return f"request to {f.endpoint} failed"
    return "requests failed"


def _npe_evidence(f: Facts) -> list[str]:
    ev = [_http(f)]
    if f.root_exception:
        ev.append(f.root_exception[:240])
    if f.top_app_frame:
        ev.append(f"Failing application frame: {f.top_app_frame}")
    ev.append(f"Containers: app {f.app_container}, db {f.db_container}")
    return ev


def build_assessment(type_name: str, f: Facts) -> dict:
    """Return the assessment JSON (exactly what the model is trained to emit)."""
    t = CATALOG[type_name]
    c = f.cpu
    a: dict = {
        "incident_type": t.name,
        "decision": t.decision.value,
        "action": t.action.value if t.action else None,
        "target_role": t.target_role,
        "patch_id": t.patch_id,
        "severity": t.severity,
    }
    risks: list[str] = []
    alts: list[str] = []
    missing: list[str] = []
    conf = "high"

    if t.name == "NPE_PACKAGE_JOB_FILTER":
        cause = ("Job.getPackageLpa() returned null for at least one job, and StudentJobController.browseJobs "
                 "unboxes it in the minimum-package filter (line 100), throwing a NullPointerException.")
        expl = (f"The student job list failed ({_http(f)}). The stack trace points to StudentJobController.java:100, "
                "where the minPackage filter compares j.getPackageLpa() with a number. A job without a package "
                "value makes that comparison throw. The known patch adds a null check so jobs without a package "
                "are skipped by the filter instead of crashing the page.")
        risks = ["Jobs with no package value will be excluded from package-filtered results.",
                 "The null package data itself is still in the database and should be corrected."]
        alts = ["Corrupted or partially saved job record in the database."]
        evidence = _npe_evidence(f)
    elif t.name == "NPE_PACKAGE_OFFICER_DASHBOARD":
        cause = ("Job.getPackageLpa() returned null for an approved job, and the salary-distribution chart in "
                 "OfficerDashboardController.dashboard (line 119) unboxes it, throwing a NullPointerException.")
        expl = (f"The placement officer dashboard failed ({_http(f)}). The exception is raised inside the stream "
                "filters that bucket jobs by package (OfficerDashboardController.java:119). One approved job has no "
                "package value. The known patch adds null checks to those filters so the chart ignores such jobs.")
        risks = ["Jobs without a package will not be counted in any salary bucket.",
                 "The underlying job record still has a missing package value."]
        alts = ["Corrupted job record created outside the normal posting form."]
        evidence = _npe_evidence(f)
    elif t.name == "NPE_LOCATION_KEYWORD_SEARCH":
        cause = ("A job field used by the keyword search (location, required skills, title or company name) is "
                 "null, and StudentJobController.browseJobs calls toLowerCase() on it, throwing a NullPointerException.")
        expl = (f"Keyword search on the student job list failed ({_http(f)}). The trace points to the keyword-matching "
                f"block in StudentJobController ({f.location or 'lines 85-88'}), and the null value is "
                f"{f.null_value or 'a job text field'}. The known patch makes every field in that check null-safe.")
        risks = ["Jobs with missing text fields can only be matched on their non-null fields.",
                 "The incomplete job record should still be fixed in the data."]
        alts = ["A job was saved without location or skills through a path that bypasses validation."]
        evidence = _npe_evidence(f)
    elif t.name == "NPE_MIN_CGPA_ELIGIBILITY":
        cause = ("Job.getMinCgpa() returned null, and EligibilityService.evaluate (line 141) unboxes it while "
                 "checking the CGPA rule, throwing a NullPointerException.")
        expl = (f"The eligibility check failed ({_http(f)}). The trace shows EligibilityService.java:141 called from "
                f"{(f.app_frames[1] if len(f.app_frames) > 1 else 'a student job page')}. The job has no minimum "
                "CGPA set. The known patch treats a missing minimum CGPA as 'no CGPA requirement' instead of crashing.")
        risks = ["With the patch, a job without a minimum CGPA accepts students of any CGPA.",
                 "If the recruiter intended a CGPA cut-off, the job data must be corrected."]
        alts = ["Recruiter left the minimum CGPA empty, or the record was edited directly in the database."]
        evidence = _npe_evidence(f)
    elif t.name == "INVALID_RESUME_FILENAME":
        cause = ("A resume upload had a missing or non-.pdf file name, and FileStorageService.storeResume rejected "
                 "it with IllegalArgumentException.")
        expl = (f"A resume upload failed ({_http(f)}). FileStorageService only accepts files whose name ends in .pdf "
                "and threw IllegalArgumentException. This is input validation, not a crash of the system. The known "
                "patch also rejects blank file names and returns a clearer message to the student.")
        risks = ["Low impact: only the error message and blank-name handling change.",
                 "Students will still need to upload a correctly named PDF."]
        alts = ["The student uploaded a non-PDF file (expected behaviour, no fix needed)."]
        conf = "medium"
        evidence = _npe_evidence(f)
    elif t.name == "HIGH_CPU_SUSTAINED":
        cause = (f"The application container has used at least {c.threshold:g}% CPU for "
                 f"{c.longest_run_above_threshold_seconds:g} seconds "
                 f"(required {c.required_seconds:g}s), which indicates a runaway workload or stuck threads in the app.")
        expl = (f"CPU stayed above the {c.threshold:g}% threshold for {c.longest_run_above_threshold_seconds:g}s "
                f"(max {c.max}%, average {c.avg}%). That exceeds the {c.required_seconds:g}s sustained limit, so this "
                "is not a short spike. No application exception explains it. The registered recovery is to restart "
                "the application container, which ends the runaway work.")
        risks = ["A restart drops in-flight requests and logs users out.",
                 "If the cause is a code path or real traffic, CPU may climb again after the restart.",
                 "Restart does not prove the root cause is fixed; CPU must be re-checked afterwards."]
        alts = ["Genuine traffic surge.", "Background job (e.g. scheduler) stuck in a loop.",
                "Another workload sharing the host."]
        missing = ["Thread dump of the application to identify the busy threads."]
        conf = "medium"
        evidence = [f"CPU samples: {c.samples} x {c.interval_seconds}s, max {c.max}%, avg {c.avg}%",
                    f"Above {c.threshold:g}% for {c.longest_run_above_threshold_seconds:g}s (limit {c.required_seconds:g}s)",
                    f"Containers: app {f.app_container}, db {f.db_container}"]
        if f.response_time_ms is not None:
            evidence.append(f"Response time: {f.response_time_ms:g} ms")
    elif t.name == "HIGH_CPU_TRANSIENT":
        cause = (f"CPU briefly reached {c.max}% but stayed above {c.threshold:g}% for only "
                 f"{c.longest_run_above_threshold_seconds:g}s, below the {c.required_seconds:g}s sustained limit.")
        expl = ("This looks like a short CPU spike, not a sustained problem. Restarting the application for a brief "
                "spike would cause downtime without benefit, so no recovery is proposed. Monitoring should keep "
                "watching and raise a new incident if CPU stays high.")
        risks = ["If the spike returns and lasts longer, a new incident should be raised."]
        alts = ["Start of a sustained overload that has not lasted long enough yet."]
        evidence = [f"CPU max {c.max}%, average {c.avg}% over {c.samples} samples",
                    f"Above {c.threshold:g}% for only {c.longest_run_above_threshold_seconds:g}s (limit {c.required_seconds:g}s)",
                    f"Containers: app {f.app_container}"]
    elif t.name == "DB_CONNECTION_FAILURE":
        cause = (f"The MySQL container is {f.db_container}, so the application cannot open database connections "
                 "(HikariCP times out with 'Communications link failure').")
        expl = (f"The application cannot reach MySQL ({', '.join(f.db_markers)}). Monitoring reports the database "
                f"container as '{f.db_container}', which explains the failures. The registered recovery is to restart "
                "the existing database service. The data volume is kept, and HikariCP reconnects once MySQL is healthy.")
        risks = ["Requests fail until MySQL is healthy again (about 30 seconds).",
                 "If MySQL stopped because of disk, memory or corruption problems, a restart may fail; check db logs.",
                 "The production volume must never be removed or recreated."]
        alts = ["MySQL crashed due to resource exhaustion on the host."]
        missing = ["MySQL container logs from before it stopped."]
        evidence = [_http(f), f"DB markers: {', '.join(f.db_markers)}",
                    f"db container: {f.db_container}", f"app container: {f.app_container}"]
        if f.root_exception:
            evidence.append(f"Root cause: {f.root_exception[:200]}")
    elif t.name == "DB_AUTH_FAILURE":
        cause = "MySQL is reachable but rejects the application's username/password (Access denied)."
        expl = ("The database answered, but refused the application's credentials. Restarting MySQL or the app would not "
                "fix wrong credentials, and might hide the real problem. This needs a human to check the configured "
                "datasource username/password and the MySQL user grants.")
        risks = ["Restarting services will not help and adds downtime."]
        alts = ["Password rotated in MySQL but not in the app environment.", "Wrong .env used at deployment."]
        missing = ["Which credentials/env file the app container was started with."]
        evidence = [_http(f), f"Root cause: {(f.root_exception or '')[:200]}", f"db container: {f.db_container}"]
    elif t.name == "DB_NETWORK_ISSUE":
        cause = (f"The application cannot connect to MySQL ({', '.join(f.db_markers)}), but the database container is "
                 f"{f.db_container}. The problem is between the app and the database (network, DNS or datasource URL).")
        expl = ("Connection errors usually suggest restarting MySQL, but monitoring shows the database itself is running "
                "and healthy. Restarting a healthy database would not fix a network, DNS or configuration problem. "
                "No registered action covers this safely, so it is escalated to a human.")
        risks = ["Restarting the healthy database would cause unnecessary downtime."]
        alts = ["Containers attached to different Docker networks.", "Wrong host name in SPRING_DATASOURCE_URL.",
                "Firewall or network policy blocking port 3306."]
        missing = ["docker network inspect output for the app and db containers.",
                   "The datasource URL the app is using."]
        conf = "medium"
        evidence = [_http(f), f"DB markers: {', '.join(f.db_markers)}", f"db container: {f.db_container}"]
    elif t.name == "DB_CONNECTIVITY_UNVERIFIED":
        cause = "The application reports database connection errors, but the database container state was not provided."
        expl = ("The logs show database connection failures, but without the database container's status it is not "
                "possible to tell whether MySQL is down (restart would help) or the problem is network/credentials "
                "(restart would not help). Escalating so the database state can be checked first.")
        risks = ["Guessing a restart could cause unnecessary downtime or hide the real cause."]
        alts = ["MySQL container stopped.", "Network/DNS problem.", "Wrong credentials."]
        missing = ["db container status and health from docker inspect."]
        conf = "low"
        evidence = [_http(f), f"DB markers: {', '.join(f.db_markers)}", f"db container: {f.db_container}"]
    else:  # UNKNOWN_ERROR
        what = f.root_exception or "no recognisable exception"
        where = f.top_app_frame or "unknown location"
        cause = f"Unrecognised failure: {what[:160]} at {where}. It does not match any incident with a registered recovery."
        expl = ("This error does not match any of the known Campus PMS incidents that have a tested recovery. "
                "Proposing a restart or a guessed code change could be unsafe, so it is escalated to a human engineer "
                "with the evidence collected.")
        risks = ["No automated recovery is proposed; the failure continues until a human acts."]
        alts = []
        missing = ["Developer review of the failing code path."]
        conf = "low"
        evidence = [_http(f)] if (f.endpoint or f.http_status) else []
        if f.root_exception:
            evidence.append(f.root_exception[:240])
        if f.top_app_frame:
            evidence.append(f"Failing application frame: {f.top_app_frame}")
        evidence.append(f"Containers: app {f.app_container}, db {f.db_container}")

    a.update({
        "probable_cause": cause,
        "evidence": evidence,
        "confidence": conf,
        "alternative_causes": alts,
        "missing_information": missing,
        "risks": risks,
        "explanation": expl,
    })
    return a
