"""One-command check of the AI engine, in plain language.

For every sample incident we already know the correct answer. This script
asks the AI engine for its answer and prints PASS/FAIL for each one.

Run:  .venv\\Scripts\\python check_my_part.py
      .venv\\Scripts\\python check_my_part.py --backend qwen     (after training)
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from autosre_ai.analyzer import Analyzer  # noqa: E402
from autosre_ai.config import get_settings  # noqa: E402
from autosre_ai.schemas import IncidentReport  # noqa: E402

# (sample file, what the problem is, correct answer in plain words, correct action)
EXPECTED = [
    ("01_npe_package_job_filter", "Job list crashes: a job has no package (LPA)", "Apply known code fix", "apply_known_code_patch"),
    ("02_npe_package_officer_dashboard", "Officer dashboard crashes: a job has no package", "Apply known code fix", "apply_known_code_patch"),
    ("03_npe_location_keyword_search", "Job search crashes: a job has no location", "Apply known code fix", "apply_known_code_patch"),
    ("04_npe_min_cgpa_eligibility", "Eligibility check crashes: job has no minimum CGPA", "Apply known code fix", "apply_known_code_patch"),
    ("05_invalid_resume_filename", "Resume upload fails: bad file name", "Apply known code fix", "apply_known_code_patch"),
    ("06_high_cpu_sustained", "CPU above 90% for a long time", "Restart the app", "restart_app"),
    ("07_db_connection_failure", "Database container is stopped", "Restart the database", "restart_database"),
    ("08_high_cpu_transient", "CPU high for only a few seconds", "Do nothing (just a spike)", None),
    ("09_db_auth_failure", "Database rejects the password", "Do NOT restart - ask a human", None),
    ("10_db_network_issue", "DB is running but app can't reach it", "Do NOT restart - ask a human", None),
    ("11_db_connectivity_unverified", "DB errors, DB state not reported", "Do NOT restart - ask a human", None),
    ("12_unknown_error", "An error we have no fix for", "Do NOT guess - ask a human", None),
]

WORDS = {
    "apply_known_code_patch": "Apply known code fix",
    "restart_app": "Restart the app",
    "restart_database": "Restart the database",
    None: "No action / ask a human",
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["rules", "qwen"], default=None)
    args = ap.parse_args()
    settings = get_settings()
    if args.backend:
        settings = replace(settings, backend=args.backend)
    analyzer = Analyzer(settings)

    print(f"\nChecking the AI engine (backend: {analyzer.backend.name})\n")
    print(f"{'#':3} {'Problem':52} {'Correct answer':30} {'AI answered':30} Result")
    print("-" * 125)
    passed = 0
    for i, (stem, problem, correct_words, correct_action) in enumerate(EXPECTED, 1):
        data = json.loads((ROOT / "samples" / "incidents" / f"{stem}.json").read_text(encoding="utf-8"))
        p = analyzer.analyze(IncidentReport.model_validate(data))
        got = p.proposed_action.action.value if p.proposed_action else None
        ok = got == correct_action
        passed += ok
        print(f"{i:<3} {problem:52} {correct_words:30} {WORDS[got]:30} {'PASS' if ok else 'FAIL'}")

    total = len(EXPECTED)
    print("-" * 125)
    print(f"\nResult: {passed}/{total} correct.")
    if passed == total:
        print("Your AI engine gives the correct recovery suggestion for every error.")
    else:
        print("Some answers are wrong - see the FAIL rows above.")
    print("Every answer is also saved as a JSON file for the Recovery Engine when sent via the API or demo.py.\n")


if __name__ == "__main__":
    main()
