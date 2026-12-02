"""Command-line demo: analyse incident JSON files and produce proposals.

Examples:
  python demo.py samples/incidents/01_npe_package_job_filter.json
  python demo.py --all                          # every sample incident
  python demo.py --all --backend qwen           # use the fine-tuned model
  python demo.py samples/incidents/07_db_connection_failure.json --send
                                                # also POST to RECOVERY_ENGINE_URL
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from autosre_ai.analyzer import Analyzer, human_summary  # noqa: E402
from autosre_ai.config import get_settings  # noqa: E402
from autosre_ai.dispatcher import dispatch, write_outbox  # noqa: E402
from autosre_ai.schemas import IncidentReport  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--all", action="store_true", help="run every file in samples/incidents")
    ap.add_argument("--backend", choices=["rules", "qwen", "qwen-base"])
    ap.add_argument("--send", action="store_true", help="POST proposals to RECOVERY_ENGINE_URL")
    ap.add_argument("--json", action="store_true", help="also print the full proposal JSON")
    args = ap.parse_args()

    files = [Path(f) for f in args.files]
    if args.all:
        files += sorted((ROOT / "samples" / "incidents").glob("*.json"))
    if not files:
        ap.error("give incident JSON files or --all")

    settings = get_settings()
    if args.backend:
        settings = replace(settings, backend=args.backend)
    analyzer = Analyzer(settings)
    print(f"Backend: {analyzer.backend.name}  model: {getattr(analyzer.backend, 'model_id', None)}\n")

    for f in files:
        report = IncidentReport.model_validate(json.loads(f.read_text(encoding="utf-8")))
        p = analyzer.analyze(report)
        print("=" * 78)
        print(f"INPUT: {f.name}")
        print("=" * 78)
        print(human_summary(p))
        if args.send:
            result = dispatch(p, settings)
        else:
            result = {"outbox_file": str(write_outbox(p, settings)), "sent": False}
        print(f"\n-> {result}")
        if args.json:
            print(p.model_dump_json(indent=2))
        print()


if __name__ == "__main__":
    main()
