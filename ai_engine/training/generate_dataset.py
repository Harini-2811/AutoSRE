"""Generate the fine-tuning dataset.

Each example is an IncidentReport (what Monitoring would send) built from the
REAL stack traces captured from Campus PMS in data/real_logs, with variation
(timestamps, threads, endpoints, noise lines, metrics, container states,
misleading monitoring labels). The label is known by construction. The
prompt/target are produced with the same code the engine uses at runtime.

Outputs (data/dataset/):
  train.jsonl, val.jsonl   {"prompt": [...], "completion": [...], "incident_type": ...}
  test.jsonl               {"incident": {...}, "incident_type": ...}   (end-to-end eval)

Usage:  python training/generate_dataset.py [--train-per-type 100] [--seed 7]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autosre_ai.catalog import INCIDENT_TYPES, build_assessment, classify  # noqa: E402
from autosre_ai.config import Settings  # noqa: E402
from autosre_ai.evidence import extract_facts  # noqa: E402
from autosre_ai.prompts import build_messages, serialize_assessment  # noqa: E402
from autosre_ai.schemas import IncidentReport  # noqa: E402

REAL = ROOT / "data" / "real_logs"
OUT = ROOT / "data" / "dataset"

# Settings fixed for dataset generation (the defaults the engine ships with).
SETTINGS = Settings(cpu_threshold=90.0, cpu_duration_seconds=120.0)


def _framework_tail() -> list[str]:
    """Real Spring/Tomcat frames that follow the application frames."""
    lines = (REAL / "npe_package_job_filter.log").read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if "jdk.internal.reflect" in l)
    return [l for l in lines[start:] if l.strip()]


FRAMEWORK_TAIL = _framework_tail()
DB_REAL = (REAL / "db_container_stopped.log").read_text(encoding="utf-8")

LOGGER_DISPATCH = "o.a.c.c.C.[.[.[/].[dispatcherServlet]    "
INFO_NOISE = [
    "INFO 1 --- [Campus-PMS] [nio-8080-exec-{t}] o.s.web.servlet.DispatcherServlet        : Completed initialization in 1 ms",
    "INFO 1 --- [Campus-PMS] [   scheduling-1] c.placement.service.JobExpiryScheduler   : Job expiry check completed. Closed 0 jobs.",
    "INFO 1 --- [Campus-PMS] [nio-8080-exec-{t}] c.p.service.NotificationService          : Notification sent to student id={n}",
    "WARN 1 --- [Campus-PMS] [nio-8080-exec-{t}] o.s.w.s.h.HandlerMappingIntrospector     : Cache miss for REQUEST dispatch to '/favicon.ico' (previous null). Performing MatchableHandlerMappings check.",
    "INFO 1 --- [Campus-PMS] [nio-8080-exec-{t}] c.p.config.CustomAuthenticationSuccessHandler : Login successful for role ROLE_STUDENT",
    "WARN 1 --- [Campus-PMS] [           main] JpaBaseConfiguration$JpaWebConfiguration : spring.jpa.open-in-view is enabled by default.",
    "INFO 1 --- [Campus-PMS] [nio-8080-exec-{t}] c.p.controller.StudentJobController      : Rendering job list page",
]
KEYWORDS = ["java", "python", "cloud", "sre", "data", "bangalore", "intern", "react", "ml", "devops", "hyderabad"]


class Gen:
    def __init__(self, rng: random.Random):
        self.r = rng
        self.base = datetime(2026, 11, 1, tzinfo=timezone.utc)

    # ---------------- helpers ----------------
    def ts(self) -> datetime:
        return self.base + timedelta(seconds=self.r.randint(0, 60 * 60 * 24 * 30), milliseconds=self.r.randint(0, 999))

    def stamp(self, t: datetime) -> str:
        return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z "

    def incident_id(self) -> str:
        return f"INC-{self.r.randint(1000, 999999):06d}"

    def thread(self) -> int:
        return self.r.randint(1, 10)

    def noise(self, t: datetime, k: int) -> list[str]:
        out = []
        for i in range(k):
            line = self.r.choice(INFO_NOISE).format(t=self.thread(), n=self.r.randint(1, 60))
            out.append(self.stamp(t - timedelta(seconds=self.r.randint(1, 300))) + " " + line)
        return out

    def tail(self) -> list[str]:
        # Real logs carry the full tail; sometimes Monitoring truncates it.
        n = len(FRAMEWORK_TAIL) if self.r.random() < 0.6 else self.r.randint(3, 20)
        return FRAMEWORK_TAIL[:n]

    def healthy_db(self) -> dict:
        return self.r.choice([{"status": "running", "health": "healthy"}, {"status": "running", "health": "healthy"},
                              {"status": "running", "health": "none"}])

    def normal_metrics(self) -> dict:
        m: dict = {"memory_percent": round(self.r.uniform(3, 45), 1)}
        if self.r.random() < 0.7:
            n = self.r.randint(6, 18)
            m["cpu_samples"] = [round(self.r.uniform(0.5, 45), 1) for _ in range(n)]
            m["sample_interval_seconds"] = self.r.choice([5, 10, 15])
            m["cpu_percent"] = m["cpu_samples"][-1]
        elif self.r.random() < 0.5:
            m["cpu_percent"] = round(self.r.uniform(0.5, 40), 1)
        if self.r.random() < 0.5:
            m["response_time_ms"] = round(self.r.uniform(40, 400))
        return m

    def report(self, logs: list[str], **kw) -> dict:
        d = {
            "incident_id": self.incident_id(),
            "application": "Campus PMS",
            "detected_at": self.ts().isoformat(),
            "logs": "\n".join(logs),
            "metrics": kw.pop("metrics", None) or self.normal_metrics(),
            "app_container": kw.pop("app_container", {"status": "running", "health": self.r.choice(["none", "healthy"])}),
            "db_container": kw.pop("db_container", None) or self.healthy_db(),
        }
        if self.r.random() < 0.15:
            d["recent_deployment"] = self.r.choice(["v1.0.3", "v1.1.0", "2026-11-28 build #42"])
        d.update(kw)
        return d

    def servlet_error(self, t: datetime, exc_line: str, app_frames: list[str]) -> list[str]:
        """Exactly the shape Spring Boot logs for an unhandled controller exception."""
        head = (self.stamp(t) + f"ERROR 1 --- [Campus-PMS] [nio-8080-exec-{self.thread()}] {LOGGER_DISPATCH}: "
                "Servlet.service() for servlet [dispatcherServlet] in context with path [] threw exception "
                f"[Request processing failed: {exc_line}] with root cause")
        body = [head, "", exc_line] + [f"\tat {f} ~[!/:0.0.1-SNAPSHOT]" for f in app_frames] + self.tail()
        return body

    def wrap(self, block: list[str], t: datetime) -> list[str]:
        before = self.noise(t, self.r.randint(0, 4))
        after = self.noise(t + timedelta(seconds=2), self.r.randint(0, 2))
        logs = before + block + after
        if self.r.random() < 0.2:  # same error hit twice
            logs += block
        return logs

    def label(self, choices: list[str]) -> str:
        return self.r.choice(choices)

    # ---------------- incident types ----------------
    NPE_DBL = 'java.lang.NullPointerException: Cannot invoke "java.lang.Double.doubleValue()" because the return value of "com.placement.model.Job.{g}()" is null'
    NPE_STR = 'java.lang.NullPointerException: Cannot invoke "String.toLowerCase()" because the return value of "com.placement.model.{c}.{g}()" is null'
    CG = "com.placement.controller.StudentJobController$$SpringCGLIB$$0.{m}(<generated>)"

    def NPE_PACKAGE_JOB_FILTER(self):
        t = self.ts()
        mp = self.r.choice([3, 4, 5, 6, 8, 10, 12, 15, 20])
        q = f"minPackage={mp}"
        if self.r.random() < 0.3:
            q = f"keyword={self.r.choice(KEYWORDS)}&" + q
        frames = ["com.placement.controller.StudentJobController.browseJobs(StudentJobController.java:100)"]
        frames += ["java.base/jdk.internal.reflect.DirectMethodHandleAccessor.invoke(Unknown Source)"] if self.r.random() < 0.2 else []
        logs = self.servlet_error(t, self.NPE_DBL.format(g="getPackageLpa"), frames)
        return self.report(self.wrap(logs, t), endpoint=f"/student/jobs?{q}", http_status=500,
                           failure_type=self.label(["HTTP_500", "APP_EXCEPTION", "UNKNOWN"]))

    def NPE_PACKAGE_OFFICER_DASHBOARD(self):
        t = self.ts()
        real = (REAL / "npe_package_officer_dashboard.log").read_text(encoding="utf-8").splitlines()
        exc = real[2]
        frames = [l.strip()[3:].split(" ~[")[0] for l in real[3:14]]
        logs = self.servlet_error(t, exc, frames)
        return self.report(self.wrap(logs, t), endpoint="/officer/dashboard", http_status=500,
                           failure_type=self.label(["HTTP_500", "APP_EXCEPTION", "UNKNOWN"]))

    def NPE_LOCATION_KEYWORD_SEARCH(self):
        t = self.ts()
        line, getter = self.r.choice([(87, "getLocation"), (87, "getLocation"), (88, "getRequiredSkills"), (85, "getTitle")])
        exc = self.NPE_STR.format(c="Job", g=getter)
        if self.r.random() < 0.15:
            line, exc = 86, self.NPE_STR.format(c="Company", g="getName")
        kw = self.r.choice(KEYWORDS)
        frames = [f"com.placement.controller.StudentJobController.browseJobs(StudentJobController.java:{line})",
                  self.CG.format(m="browseJobs")]
        logs = self.servlet_error(t, exc, frames)
        ep = f"/student/jobs?keyword={kw}" + (f"&minPackage={self.r.randint(3, 12)}" if self.r.random() < 0.3 else "")
        return self.report(self.wrap(logs, t), endpoint=ep, http_status=500,
                           failure_type=self.label(["HTTP_500", "APP_EXCEPTION"]))

    def NPE_MIN_CGPA_ELIGIBILITY(self):
        t = self.ts()
        caller, ep = self.r.choice([
            ("viewJobDetails(StudentJobController.java:183)", f"/student/jobs/{self.r.randint(1, 30)}"),
            ("browseJobs(StudentJobController.java:121)", "/student/jobs"),
            ("applyForJob(StudentJobController.java:209)", f"/student/jobs/{self.r.randint(1, 30)}/apply"),
        ])
        frames = ["com.placement.service.EligibilityService.evaluate(EligibilityService.java:141)",
                  f"com.placement.controller.StudentJobController.{caller}",
                  self.CG.format(m=caller.split("(")[0])]
        logs = self.servlet_error(t, self.NPE_DBL.format(g="getMinCgpa"), frames)
        return self.report(self.wrap(logs, t), endpoint=ep, http_status=500,
                           failure_type=self.label(["HTTP_500", "APP_EXCEPTION", "UNKNOWN"]))

    def _resume_trace(self, t, msg: str, line: int) -> list[str]:
        exc = f"java.lang.IllegalArgumentException: {msg}"
        head = (self.stamp(t) + f"ERROR 1 --- [Campus-PMS] [nio-8080-exec-{self.thread()}] "
                "c.p.controller.StudentProfileController  : Resume upload failed")
        return [head, exc,
                f"\tat com.placement.service.FileStorageService.storeResume(FileStorageService.java:{line}) ~[!/:0.0.1-SNAPSHOT]",
                "\tat com.placement.controller.StudentProfileController.updateProfile(StudentProfileController.java:100) ~[!/:0.0.1-SNAPSHOT]"] + self.tail()[:self.r.randint(2, 8)]

    def INVALID_RESUME_FILENAME(self):
        t = self.ts()
        logs = self._resume_trace(t, "Only PDF files are allowed (.pdf).", 44)
        return self.report(self.wrap(logs, t), endpoint="/student/profile", http_status=self.r.choice([400, 500, 302]),
                           failure_type=self.label(["APP_EXCEPTION", "UNKNOWN"]))

    def _cpu_samples(self, sustained: bool) -> dict:
        interval = self.r.choice([5, 10, 15])
        need = int(SETTINGS.cpu_duration_seconds // interval)
        if sustained:
            run = need + self.r.randint(0, need)            # >= required duration
        else:
            run = self.r.randint(1, max(1, need - 1))       # strictly shorter
        pre = self.r.randint(0, 6)
        post = 0 if sustained and self.r.random() < 0.6 else self.r.randint(0, 6)
        lo = lambda: round(self.r.uniform(2, 60), 1)  # noqa: E731
        hi = lambda: round(self.r.uniform(SETTINGS.cpu_threshold, 100), 1)  # noqa: E731
        samples = [lo() for _ in range(pre)] + [hi() for _ in range(run)] + [lo() for _ in range(post)]
        m = {"cpu_samples": samples, "sample_interval_seconds": interval, "cpu_percent": samples[-1],
             "memory_percent": round(self.r.uniform(4, 60), 1)}
        if self.r.random() < 0.7:
            m["response_time_ms"] = round(self.r.uniform(600, 6000) if sustained else self.r.uniform(50, 900))
        return m

    def HIGH_CPU_SUSTAINED(self):
        t = self.ts()
        logs = self.noise(t, self.r.randint(0, 5))
        return self.report(logs, metrics=self._cpu_samples(True), failure_type=self.label(["HIGH_CPU", "HIGH_CPU", "UNKNOWN"]),
                           endpoint=self.r.choice([None, "/login", "/student/dashboard"]),
                           app_container={"status": "running", "health": self.r.choice(["none", "healthy", "unhealthy"])})

    def HIGH_CPU_TRANSIENT(self):
        t = self.ts()
        logs = self.noise(t, self.r.randint(0, 5))
        return self.report(logs, metrics=self._cpu_samples(False), failure_type=self.label(["HIGH_CPU", "HIGH_CPU", "UNKNOWN"]),
                           endpoint=self.r.choice([None, "/login"]))

    def _db_logs(self, root: str) -> list[str]:
        """Real DB-failure log with variation; root replaces the deepest cause."""
        t = self.ts()
        ms = 30000 + self.r.randint(0, 9)
        text = DB_REAL.replace("30001ms", f"{ms}ms").replace("nio-8080-exec-6", f"nio-8080-exec-{self.thread()}")
        lines = text.splitlines()
        # keep 0..10 of the "Failed to validate connection" WARN lines
        warns = [l for l in lines if "Failed to validate connection" in l]
        rest = [l for l in lines if "Failed to validate connection" not in l]
        lines = warns[: self.r.randint(0, len(warns))] + rest
        if root != "unknown_host":
            out, skip = [], False
            for l in lines:
                if l.startswith("Caused by: java.net.UnknownHostException"):
                    if root == "refused":
                        out += ["Caused by: java.net.ConnectException: Connection refused",
                                "\tat java.base/sun.nio.ch.Net.pollConnect(Native Method) ~[na:na]",
                                "\tat java.base/sun.nio.ch.Net.pollConnectNow(Unknown Source) ~[na:na]",
                                "\tat java.base/java.net.Socket.connect(Unknown Source) ~[na:na]"]
                    skip = True
                    continue
                if skip and (l.startswith("\tat ") or l.strip().startswith("...")):
                    continue
                skip = False
                out.append(l)
            lines = out
        if self.r.random() < 0.35:  # Monitoring sometimes sends only the last part
            k = next(i for i, l in enumerate(lines) if "SqlExceptionHelper" in l and "ERROR" in l)
            lines = lines[k:]
        # restamp
        return [self.stamp(t) + l[25:] if l[:4].isdigit() and l[24:25] == " " else l for l in lines]

    def _auth_logs(self) -> list[str]:
        t = self.ts()
        ip = f"172.{self.r.randint(17, 30)}.0.{self.r.randint(2, 9)}"
        user = self.r.choice(["campus_user", "root", "placement_app"])
        return [
            self.stamp(t) + "ERROR 1 --- [Campus-PMS] [nio-8080-exec-3] com.zaxxer.hikari.pool.HikariPool        : HikariPool-1 - Exception during pool initialization.",
            "",
            f"java.sql.SQLException: Access denied for user '{user}'@'{ip}' (using password: YES)",
            "\tat com.mysql.cj.jdbc.exceptions.SQLError.createSQLException(SQLError.java:130) ~[mysql-connector-j-8.3.0.jar!/:8.3.0]",
            "\tat com.mysql.cj.jdbc.exceptions.SQLExceptionsMapping.translateException(SQLExceptionsMapping.java:122) ~[mysql-connector-j-8.3.0.jar!/:8.3.0]",
            "\tat com.mysql.cj.jdbc.ConnectionImpl.createNewIO(ConnectionImpl.java:815) ~[mysql-connector-j-8.3.0.jar!/:8.3.0]",
            "\tat com.zaxxer.hikari.pool.PoolBase.newConnection(PoolBase.java:359) ~[HikariCP-5.0.1.jar!/:na]",
            "\tat com.zaxxer.hikari.pool.HikariPool.checkFailFast(HikariPool.java:554) ~[HikariCP-5.0.1.jar!/:na]",
            self.stamp(t) + "WARN 1 --- [Campus-PMS] [nio-8080-exec-3] o.h.engine.jdbc.spi.SqlExceptionHelper   : SQL Error: 1045, SQLState: 28000",
            self.stamp(t) + f"ERROR 1 --- [Campus-PMS] [nio-8080-exec-3] o.h.engine.jdbc.spi.SqlExceptionHelper   : Access denied for user '{user}'@'{ip}' (using password: YES)",
        ]

    def _db_common(self) -> dict:
        return dict(endpoint=self.r.choice(["/login", "/student/jobs", "/student/dashboard", "/officer/dashboard", None]),
                    http_status=self.r.choice([500, 500, 503, 302, None]))

    def DB_CONNECTION_FAILURE(self):
        state = self.r.choice([
            ("unknown_host", {"status": "exited", "health": "unknown", "exit_code": self.r.choice([0, 0, 137, 1])}),
            ("unknown_host", {"status": "exited", "health": "none", "exit_code": 0}),
            ("refused", {"status": "running", "health": "unhealthy"}),
            ("refused", {"status": "restarting", "health": "starting"}),
            ("unknown_host", {"status": "dead", "health": "unknown", "exit_code": 137}),
        ])
        return self.report(self._db_logs(state[0]), db_container=state[1],
                           failure_type=self.label(["DB_CONNECTION_FAILURE", "DB_CONNECTION_FAILURE", "HTTP_500", "UNKNOWN"]),
                           **self._db_common())

    def DB_NETWORK_ISSUE(self):
        root = self.r.choice(["unknown_host", "refused", "comm_only"])
        return self.report(self._db_logs(root), db_container={"status": "running", "health": self.r.choice(["healthy", "healthy", "none"])},
                           failure_type=self.label(["DB_CONNECTION_FAILURE", "DB_CONNECTION_FAILURE", "HTTP_500"]),
                           **self._db_common())

    def DB_AUTH_FAILURE(self):
        return self.report(self._auth_logs(), db_container={"status": "running", "health": "healthy"},
                           failure_type=self.label(["DB_CONNECTION_FAILURE", "HTTP_500", "UNKNOWN"]),
                           **self._db_common())

    def DB_CONNECTIVITY_UNVERIFIED(self):
        root = self.r.choice(["unknown_host", "refused"])
        return self.report(self._db_logs(root), db_container={"status": "unknown", "health": "unknown"},
                           failure_type=self.label(["DB_CONNECTION_FAILURE", "HTTP_500"]),
                           **self._db_common())

    def UNKNOWN_ERROR(self):
        t = self.ts()
        kind = self.r.choice(["scheduler", "sort", "empty_file", "illegal_state", "integrity", "oom", "app_down", "template"])
        if kind == "scheduler":  # Yogesh's "new error" example
            exc = 'java.lang.NullPointerException: Cannot invoke "com.placement.model.Job.getDeadline()" because "job" is null'
            logs = [self.stamp(t) + "ERROR 1 --- [Campus-PMS] [   scheduling-1] o.s.s.s.TaskUtils$LoggingErrorHandler    : Unexpected error occurred in scheduled task", exc,
                    "\tat com.placement.service.JobExpiryScheduler.checkAndCloseExpiredJobs(JobExpiryScheduler.java:54) ~[!/:0.0.1-SNAPSHOT]",
                    "\tat com.placement.service.JobExpiryScheduler.scheduledJobExpiryCheck(JobExpiryScheduler.java:42) ~[!/:0.0.1-SNAPSHOT]"]
            return self.report(self.wrap(logs, t), failure_type=self.label(["APP_EXCEPTION", "UNKNOWN"]))
        if kind == "sort":  # same null package, but in the sort comparator: known patch does NOT cover it
            frames = [f"com.placement.controller.StudentJobController.lambda$browseJobs${self.r.choice([1, 2])}(StudentJobController.java:{self.r.choice([144, 146])})",
                      "java.base/java.util.TimSort.countRunAndMakeAscending(Unknown Source)",
                      "java.base/java.util.TimSort.sort(Unknown Source)",
                      "java.base/java.util.ArrayList.sort(Unknown Source)",
                      "com.placement.controller.StudentJobController.browseJobs(StudentJobController.java:144)"]
            logs = self.servlet_error(t, self.NPE_DBL.format(g="getPackageLpa"), frames)
            return self.report(self.wrap(logs, t), endpoint=f"/student/jobs?sort={self.r.choice(['package_desc', 'package_asc'])}",
                               http_status=500, failure_type="HTTP_500")
        if kind == "empty_file":
            logs = self._resume_trace(t, "Cannot upload an empty file.", 38)
            return self.report(self.wrap(logs, t), endpoint="/student/profile", http_status=self.r.choice([400, 302]),
                               failure_type="APP_EXCEPTION")
        if kind == "illegal_state":
            frames = ["com.placement.service.NotificationService.notifyStudent(NotificationService.java:48)",
                      "com.placement.controller.CompanyDashboardController.updateStatus(CompanyDashboardController.java:131)"]
            logs = self.servlet_error(t, "java.lang.IllegalStateException: Notification recipient has no user account", frames)
            return self.report(self.wrap(logs, t), endpoint="/company/applicants/12/status", http_status=500, failure_type="HTTP_500")
        if kind == "integrity":
            frames = ["com.placement.service.UserService.registerStudent(UserService.java:57)",
                      "com.placement.controller.AuthController.registerStudent(AuthController.java:74)"]
            exc = "org.springframework.dao.DataIntegrityViolationException: could not execute statement [Duplicate entry 'aarav.sharma@college.edu' for key 'users.UK_email']"
            logs = self.servlet_error(t, exc, frames)
            return self.report(self.wrap(logs, t), endpoint="/register/student", http_status=500, failure_type="HTTP_500")
        if kind == "oom":
            logs = [self.stamp(t) + "ERROR 1 --- [Campus-PMS] [nio-8080-exec-2] o.a.c.c.C.[.[.[/].[dispatcherServlet]    : Servlet.service() threw exception",
                    "java.lang.OutOfMemoryError: Java heap space"]
            m = self.normal_metrics(); m["memory_percent"] = round(self.r.uniform(92, 99.9), 1)
            return self.report(logs, metrics=m, endpoint="/officer/reports", http_status=500, failure_type="HTTP_500")
        if kind == "app_down":
            return self.report([], app_container={"status": "exited", "health": "unknown", "exit_code": self.r.choice([1, 137, 143])},
                               metrics={"memory_percent": 0.0}, endpoint="/login", http_status=None, failure_type="APP_DOWN")
        exc = "org.thymeleaf.exceptions.TemplateInputException: An error happened during template parsing (template: \"class path resource [templates/student/dashboard.html]\")"
        logs = self.servlet_error(t, exc, ["com.placement.controller.StudentDashboardController.dashboard(StudentDashboardController.java:61)"])
        return self.report(self.wrap(logs, t), endpoint="/student/dashboard", http_status=500, failure_type="HTTP_500")


def build(per_type: int, seed: int) -> list[dict]:
    g = Gen(random.Random(seed))
    rows = []
    for name in INCIDENT_TYPES:
        for _ in range(per_type):
            raw = getattr(g, name)()
            report = IncidentReport.model_validate(raw)
            facts = extract_facts(report, SETTINGS)
            got = classify(facts)
            if got != name:
                raise AssertionError(f"Generator/label mismatch: built {name}, rules say {got}\n{facts}")
            rows.append({"incident": json.loads(report.model_dump_json()), "facts": facts, "incident_type": name})
    g.r.shuffle(rows)
    return rows


def to_sft(row: dict) -> dict:
    facts = row["facts"]
    target = serialize_assessment(build_assessment(row["incident_type"], facts))
    return {"prompt": build_messages(facts),
            "completion": [{"role": "assistant", "content": target}],
            "incident_type": row["incident_type"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train-per-type", type=int, default=100)
    ap.add_argument("--val-per-type", type=int, default=12)
    ap.add_argument("--test-per-type", type=int, default=30)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    splits = {"train": build(args.train_per_type, args.seed),
              "val": build(args.val_per_type, args.seed + 1000),
              "test": build(args.test_per_type, args.seed + 2000)}
    for name in ("train", "val"):
        with open(OUT / f"{name}.jsonl", "w", encoding="utf-8") as fh:
            for row in splits[name]:
                fh.write(json.dumps(to_sft(row), ensure_ascii=False) + "\n")
    with open(OUT / "test.jsonl", "w", encoding="utf-8") as fh:
        for row in splits["test"]:
            fh.write(json.dumps({"incident": row["incident"], "incident_type": row["incident_type"]}, ensure_ascii=False) + "\n")
    for k, v in splits.items():
        print(f"{k:5s}: {len(v)} examples ({len(INCIDENT_TYPES)} types)")
    print(f"written to {OUT}")


if __name__ == "__main__":
    main()
