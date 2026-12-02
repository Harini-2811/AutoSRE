"""Evidence extraction on the REAL logs captured from Campus PMS."""

from conftest import ROOT, load_sample

from autosre_ai.evidence import extract_facts, render_facts
from autosre_ai.schemas import IncidentReport

REAL = ROOT / "data" / "real_logs"


def facts_for(logfile: str, settings, **kw):
    report = IncidentReport(incident_id="T1", logs=(REAL / logfile).read_text(encoding="utf-8"), **kw)
    return extract_facts(report, settings)


def test_real_null_package_job_filter(settings):
    f = facts_for("npe_package_job_filter.log", settings)
    assert f.root_exception_type == "java.lang.NullPointerException"
    assert f.location == "StudentJobController.java:100"
    assert f.null_value == "Job.getPackageLpa()"


def test_real_officer_dashboard_lambda_frame(settings):
    f = facts_for("npe_package_officer_dashboard.log", settings)
    assert f.location == "OfficerDashboardController.java:119"
    assert f.top_app_frame.startswith("OfficerDashboardController.lambda$dashboard$0")


def test_real_min_cgpa_both_callers(settings):
    for log, caller in [("npe_min_cgpa_job_details.log", "viewJobDetails"), ("npe_min_cgpa_job_list.log", "browseJobs")]:
        f = facts_for(log, settings)
        assert f.location == "EligibilityService.java:141"
        assert f.null_value == "Job.getMinCgpa()"
        assert caller in f.app_frames[1]


def test_real_location_keyword(settings):
    f = facts_for("npe_location_keyword_search.log", settings)
    assert f.location == "StudentJobController.java:87"
    assert f.null_value == "Job.getLocation()"


def test_real_db_down_markers_and_root(settings):
    f = facts_for("db_container_stopped.log", settings, db_container={"status": "exited", "exit_code": 0})
    assert {"COMMUNICATIONS_LINK_FAILURE", "UNKNOWN_HOST", "POOL_TIMEOUT"} <= set(f.db_markers)
    assert f.root_exception == "java.net.UnknownHostException: db"
    assert f.db_container == "exited exit_code=0"


def test_excerpt_is_short_and_has_no_framework_noise(settings):
    f = facts_for("npe_package_job_filter.log", settings)
    assert len(f.log_excerpt) <= 24
    assert not any("springframework.web.servlet" in l for l in f.log_excerpt)


def test_cpu_sustained_calculation(settings):
    r = IncidentReport(incident_id="C", metrics={"cpu_samples": [20, 95, 96, 97, 98, 99, 95, 94, 93, 92, 91, 90, 96, 40],
                                                  "sample_interval_seconds": 10})
    c = extract_facts(r, settings).cpu
    assert c.longest_run_above_threshold_seconds == 120 and c.sustained
    r2 = IncidentReport(incident_id="C", metrics={"cpu_samples": [20, 95, 96, 30, 97], "sample_interval_seconds": 10})
    c2 = extract_facts(r2, settings).cpu
    assert c2.longest_run_above_threshold_seconds == 20 and not c2.sustained


def test_render_facts_contains_key_fields(settings):
    text = render_facts(extract_facts(IncidentReport.model_validate(load_sample("07")), settings))
    assert "db_container: exited" in text and "db_markers:" in text
