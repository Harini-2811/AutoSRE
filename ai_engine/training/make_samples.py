"""Write one example incident JSON per incident type into samples/incidents/.

The Java NPE and database samples use the REAL logs captured from Campus PMS
(data/real_logs). The others come from the dataset generator. These files are
what the Monitoring teammate would POST, and are used by demo.py and tests.

Usage:  python training/make_samples.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "training"))

from generate_dataset import Gen  # noqa: E402

from autosre_ai.catalog import INCIDENT_TYPES  # noqa: E402

REAL = ROOT / "data" / "real_logs"
OUT = ROOT / "samples" / "incidents"

HEALTHY = {"status": "running", "health": "healthy"}
CPU_LOW = {"cpu_percent": 3.1, "memory_percent": 4.4, "cpu_samples": [2.0, 3.4, 2.8, 3.1], "sample_interval_seconds": 10}


def real(name: str) -> str:
    return (REAL / name).read_text(encoding="utf-8")


REAL_SAMPLES = {
    "NPE_PACKAGE_JOB_FILTER": dict(
        incident_id="INC-DEMO-001", failure_type="HTTP_500", endpoint="/student/jobs?minPackage=5", http_status=500,
        logs=real("npe_package_job_filter.log")),
    "NPE_PACKAGE_OFFICER_DASHBOARD": dict(
        incident_id="INC-DEMO-002", failure_type="HTTP_500", endpoint="/officer/dashboard", http_status=500,
        logs=real("npe_package_officer_dashboard.log")),
    "NPE_LOCATION_KEYWORD_SEARCH": dict(
        incident_id="INC-DEMO-003", failure_type="HTTP_500", endpoint="/student/jobs?keyword=python", http_status=500,
        logs=real("npe_location_keyword_search.log")),
    "NPE_MIN_CGPA_ELIGIBILITY": dict(
        incident_id="INC-DEMO-004", failure_type="HTTP_500", endpoint="/student/jobs/1", http_status=500,
        logs=real("npe_min_cgpa_job_details.log")),
    "DB_CONNECTION_FAILURE": dict(
        incident_id="INC-DEMO-007", failure_type="DB_CONNECTION_FAILURE", endpoint="/login", http_status=302,
        logs=real("db_container_stopped.log"),
        db_container={"status": "exited", "health": "unknown", "exit_code": 0}),
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    g = Gen(random.Random(42))
    for i, name in enumerate(INCIDENT_TYPES, start=1):
        if name in REAL_SAMPLES:
            d = {"application": "Campus PMS", "detected_at": "2026-12-02T13:20:00Z",
                 "metrics": CPU_LOW, "app_container": HEALTHY, "db_container": HEALTHY}
            d.update(REAL_SAMPLES[name])
            d["_source"] = "real logs captured from the Campus PMS test environment"
        else:
            d = getattr(g, name)()
            d["incident_id"] = f"INC-DEMO-{i:03d}"
            d["_source"] = "generated from templates (see training/generate_dataset.py)"
        path = OUT / f"{i:02d}_{name.lower()}.json"
        path.write_text(json.dumps(d, indent=2), encoding="utf-8")
        print("wrote", path.relative_to(ROOT))


if __name__ == "__main__":
    main()
