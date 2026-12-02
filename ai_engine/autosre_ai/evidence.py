"""Deterministic evidence extraction.

Turns a raw IncidentReport into a compact set of facts plus a trimmed log
excerpt. The model is given these facts instead of 200-line stack traces:
small models are weak at counting and at finding the right frame in long
logs, so that part is done here with plain code. The exact same function is
used to build training prompts and runtime prompts.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Optional

from .config import Settings
from .schemas import IncidentReport

_EXC_LINE = re.compile(
    r"^(?:Caused by: )?((?:[a-zA-Z_$][\w$]*\.)+[A-Z][\w$]*(?:Exception|Error))(?::\s?(.*))?$"
)
_APP_FRAME = re.compile(r"^\s*at (com\.placement\.[\w.$]+)\.([\w$<>]+)\((\w+\.java):(\d+)\)")
_NULL_GETTER = re.compile(r'return value of "com\.placement\.model\.(\w+\.\w+\(\))" is null')
_NULL_LOCAL = re.compile(r'because "(\w+)" is null')
_OMITTED = re.compile(r"^\s*\.\.\. \d+ (?:common )?frames? omitted")

DB_MARKERS = {
    "COMMUNICATIONS_LINK_FAILURE": re.compile(r"Communications link failure"),
    "UNKNOWN_HOST": re.compile(r"UnknownHostException"),
    "CONNECTION_REFUSED": re.compile(r"ConnectException: Connection refused"),
    "POOL_TIMEOUT": re.compile(r"Connection is not available, request timed out"),
    "ACCESS_DENIED": re.compile(r"Access denied for user"),
    "UNKNOWN_DATABASE": re.compile(r"Unknown database"),
}


@dataclass
class CpuFacts:
    threshold: float
    required_seconds: float
    current: Optional[float] = None
    samples: int = 0
    interval_seconds: Optional[float] = None
    max: Optional[float] = None
    avg: Optional[float] = None
    longest_run_above_threshold_seconds: float = 0.0
    sustained: bool = False
    above_threshold_now: bool = False


@dataclass
class Facts:
    endpoint: Optional[str]
    http_status: Optional[int]
    failure_type_hint: str
    exceptions: list[str] = field(default_factory=list)        # "Type: message", in log order
    root_exception: Optional[str] = None                        # deepest "Caused by", or the only one
    root_exception_type: Optional[str] = None
    app_frames: list[str] = field(default_factory=list)         # "Class.method(File.java:N)"
    top_app_frame: Optional[str] = None
    location: Optional[str] = None                              # "File.java:N"
    null_value: Optional[str] = None                            # e.g. "Job.getPackageLpa()"
    db_markers: list[str] = field(default_factory=list)
    app_container: str = "unknown"
    db_container: str = "unknown"
    memory_percent: Optional[float] = None
    response_time_ms: Optional[float] = None
    cpu: Optional[CpuFacts] = None
    recent_deployment: Optional[str] = None
    log_excerpt: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _container(c) -> str:
    s = c.status
    if c.health not in ("unknown", "none"):
        s += f" ({c.health})"
    if c.exit_code is not None and c.status in ("exited", "dead"):
        s += f" exit_code={c.exit_code}"
    return s


def _cpu_facts(report: IncidentReport, settings: Settings) -> Optional[CpuFacts]:
    m = report.metrics
    samples = list(m.cpu_samples)
    if not samples and m.cpu_percent is None:
        return None
    thr = settings.cpu_threshold
    cf = CpuFacts(threshold=thr, required_seconds=settings.cpu_duration_seconds)
    cf.current = m.cpu_percent if m.cpu_percent is not None else (samples[-1] if samples else None)
    if samples:
        cf.samples = len(samples)
        cf.interval_seconds = m.sample_interval_seconds
        cf.max = round(max(samples), 1)
        cf.avg = round(sum(samples) / len(samples), 1)
        run = best = 0
        for s in samples:
            run = run + 1 if s >= thr else 0
            best = max(best, run)
        if m.sample_interval_seconds:
            cf.longest_run_above_threshold_seconds = round(best * m.sample_interval_seconds, 1)
        cf.sustained = cf.longest_run_above_threshold_seconds >= cf.required_seconds
    cf.above_threshold_now = cf.current is not None and cf.current >= thr
    return cf


def _excerpt(lines: list[str], max_lines: int = 24) -> list[str]:
    """Keep only lines that carry signal: errors, exceptions, app frames."""
    keep: list[str] = []
    seen: set[str] = set()
    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or _OMITTED.match(line):
            continue
        is_signal = (
            _EXC_LINE.match(stripped)
            or _APP_FRAME.match(line)
            or " ERROR " in line
            or (" WARN " in line and ("Hikari" in line or "SqlExceptionHelper" in line))
            or stripped.startswith("The last packet")
        )
        if not is_signal:
            continue
        # strip the jar suffix and timestamp noise to save tokens
        compact = re.sub(r"\s+~\[[^\]]*\]$", "", stripped)
        compact = re.sub(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z\s+", "", compact)
        compact = re.sub(r"com\.mysql\.cj\.jdbc\.ConnectionImpl@\w+", "ConnectionImpl@…", compact)
        if len(compact) > 260:
            compact = compact[:257] + "..."
        if compact in seen:
            continue
        seen.add(compact)
        keep.append(compact)
    if len(keep) > max_lines:
        keep = keep[: max_lines - 1] + [f"... ({len(keep) - max_lines + 1} more signal lines)"]
    return keep


def extract_facts(report: IncidentReport, settings: Settings) -> Facts:
    lines = report.logs.splitlines()
    facts = Facts(
        endpoint=report.endpoint,
        http_status=report.http_status,
        failure_type_hint=report.failure_type,
        app_container=_container(report.app_container),
        db_container=_container(report.db_container),
        memory_percent=report.metrics.memory_percent,
        response_time_ms=report.metrics.response_time_ms,
        recent_deployment=report.recent_deployment,
    )

    # Split the log into exception sections: header line + its frames.
    sections: list[tuple[str, list[str]]] = []
    for line in lines:
        stripped = line.strip()
        m = _EXC_LINE.match(stripped)
        if m:
            msg = (m.group(2) or "").strip()
            header = f"{m.group(1)}: {msg}" if msg else m.group(1)
            sections.append((header, []))
            if header not in facts.exceptions:
                facts.exceptions.append(header)
            continue
        fm = _APP_FRAME.match(line)
        if fm:
            cls = fm.group(1).rsplit(".", 1)[-1]
            frame = f"{cls}.{fm.group(2)}({fm.group(3)}:{fm.group(4)})"
            if sections:
                sections[-1][1].append(frame)
            if frame not in facts.app_frames:
                facts.app_frames.append(frame)

    if sections:
        # The deepest cause is the last section of the last exception chain.
        root_header, root_frames = sections[-1]
        facts.root_exception = root_header
        facts.root_exception_type = root_header.split(":", 1)[0]
        top = root_frames[0] if root_frames else (facts.app_frames[0] if facts.app_frames else None)
        facts.top_app_frame = top
        if top:
            facts.location = top[top.rfind("(") + 1 : -1]
        g = _NULL_GETTER.search(root_header)
        if g:
            facts.null_value = g.group(1)
        else:
            lv = _NULL_LOCAL.search(root_header)
            if lv:
                facts.null_value = f"local variable '{lv.group(1)}'"

    text = report.logs
    facts.db_markers = [name for name, rx in DB_MARKERS.items() if rx.search(text)]
    facts.cpu = _cpu_facts(report, settings)
    facts.log_excerpt = _excerpt(lines)
    return facts


def render_facts(f: Facts) -> str:
    """Human/model-readable rendering of the facts (used inside the prompt)."""
    out: list[str] = []
    add = out.append
    add(f"monitoring_label: {f.failure_type_hint}")
    add(f"endpoint: {f.endpoint or 'n/a'}")
    add(f"http_status: {f.http_status if f.http_status is not None else 'n/a'}")
    add(f"app_container: {f.app_container}")
    add(f"db_container: {f.db_container}")
    if f.recent_deployment:
        add(f"recent_deployment: {f.recent_deployment}")
    if f.memory_percent is not None:
        add(f"memory_percent: {f.memory_percent}")
    if f.response_time_ms is not None:
        add(f"response_time_ms: {f.response_time_ms}")
    if f.cpu:
        c = f.cpu
        add(
            "cpu: "
            f"current={c.current} threshold={c.threshold} samples={c.samples} "
            f"interval_s={c.interval_seconds} max={c.max} avg={c.avg} "
            f"longest_run_above_threshold_s={c.longest_run_above_threshold_seconds} "
            f"required_s={c.required_seconds} sustained={str(c.sustained).lower()}"
        )
    else:
        add("cpu: n/a")
    add(f"root_exception: {f.root_exception or 'none'}")
    add(f"top_app_frame: {f.top_app_frame or 'none'}")
    add(f"null_value: {f.null_value or 'none'}")
    add(f"db_markers: {', '.join(f.db_markers) if f.db_markers else 'none'}")
    if f.exceptions and len(f.exceptions) > 1:
        add("exception_chain:")
        for e in f.exceptions[:6]:
            add(f"  - {e[:200]}")
    return "\n".join(out)
