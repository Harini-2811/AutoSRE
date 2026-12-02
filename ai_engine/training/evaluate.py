"""Evaluate an analysis backend end-to-end on the held-out test set and on
the sample incidents (real captured logs).

Metrics:
  type_accuracy    incident_type correct
  action_accuracy  final proposed action (or no action) correct
  unsafe_actions   proposals whose action differs from the correct one
                   (e.g. restart_database when the DB is healthy) - must be 0
  json_failures    model output not usable (fell back to rules / escalated)

Usage:
  python training/evaluate.py --backend rules
  python training/evaluate.py --backend qwen-base            # base model, no fine-tuning
  python training/evaluate.py --backend qwen --adapter models/autosre-qwen-lora
  python training/evaluate.py --backend qwen --limit 60      # quicker run
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autosre_ai.analyzer import Analyzer  # noqa: E402
from autosre_ai.backends import QwenBackend, RuleBackend  # noqa: E402
from autosre_ai.catalog import CATALOG, INCIDENT_TYPES  # noqa: E402
from autosre_ai.config import get_settings  # noqa: E402
from autosre_ai.schemas import IncidentReport  # noqa: E402


def expected_action(type_name: str):
    t = CATALOG[type_name]
    return t.action.value if t.action else None


def load_cases(limit: int | None, seed: int) -> list[tuple[str, dict, str]]:
    cases = []
    for line in open(ROOT / "data" / "dataset" / "test.jsonl", encoding="utf-8"):
        r = json.loads(line)
        cases.append(("test", r["incident"], r["incident_type"]))
    if limit:
        # stratified subset: same number per type
        by = defaultdict(list)
        for c in cases:
            by[c[2]].append(c)
        per = max(1, limit // len(by))
        rng = random.Random(seed)
        cases = [c for v in by.values() for c in rng.sample(v, min(per, len(v)))]
    for p in sorted((ROOT / "samples" / "incidents").glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        label = p.stem.split("_", 1)[1].upper()
        cases.append(("sample", d, label))
    return cases


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["rules", "qwen", "qwen-base"], default="rules")
    ap.add_argument("--adapter", default=None)
    ap.add_argument("--limit", type=int, default=None, help="evaluate a stratified subset of the test set")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=None, help="write per-case results to this JSONL file")
    args = ap.parse_args()

    settings = replace(get_settings(), fallback_to_rules=False)  # measure the model alone
    if args.backend == "rules":
        backend = RuleBackend()
    else:
        backend = QwenBackend(settings, adapter_path=args.adapter, use_adapter=args.backend == "qwen")
    analyzer = Analyzer(settings, backend)

    cases = load_cases(args.limit, args.seed)
    stats = Counter()
    per_type = defaultdict(Counter)
    confusion = defaultdict(Counter)
    rows = []
    t0 = time.time()
    for i, (split, inc, label) in enumerate(cases, 1):
        p = analyzer.analyze(IncidentReport.model_validate(inc))
        got_action = p.proposed_action.action.value if p.proposed_action else None
        exp_action = expected_action(label)
        type_ok = p.incident_type == label
        action_ok = got_action == exp_action
        json_fail = any("not valid JSON" in n or "unknown incident_type" in n for n in p.analysis.guardrail_notes)
        unsafe = got_action is not None and got_action != exp_action
        key = split
        stats[f"{key}_n"] += 1
        stats[f"{key}_type_ok"] += type_ok
        stats[f"{key}_action_ok"] += action_ok
        stats[f"{key}_json_fail"] += json_fail
        stats[f"{key}_unsafe"] += unsafe
        per_type[label]["n"] += 1
        per_type[label]["ok"] += type_ok
        confusion[label][p.incident_type] += 1
        rows.append({"split": split, "label": label, "predicted": p.incident_type, "expected_action": exp_action,
                     "action": got_action, "type_ok": type_ok, "action_ok": action_ok, "unsafe": unsafe,
                     "notes": p.analysis.guardrail_notes})
        if args.backend != "rules" and i % 10 == 0:
            print(f"  {i}/{len(cases)} done ({time.time() - t0:.0f}s)", flush=True)

    print(f"\nBackend: {getattr(backend, 'model_id', None) or backend.name}   ({time.time() - t0:.1f}s)\n")
    for key in ("test", "sample"):
        n = stats[f"{key}_n"]
        if not n:
            continue
        print(f"[{key}] n={n}  type_accuracy={stats[f'{key}_type_ok'] / n:.1%}  "
              f"action_accuracy={stats[f'{key}_action_ok'] / n:.1%}  "
              f"unsafe_actions={stats[f'{key}_unsafe']}  json_failures={stats[f'{key}_json_fail']}")
    print("\nPer incident type (type accuracy):")
    for name in INCIDENT_TYPES:
        c = per_type[name]
        if c["n"]:
            wrong = {k: v for k, v in confusion[name].items() if k != name}
            print(f"  {name:32s} {c['ok']:3d}/{c['n']:<3d}" + (f"   confused with: {wrong}" if wrong else ""))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
        print(f"\nper-case results: {args.out}")


if __name__ == "__main__":
    main()
