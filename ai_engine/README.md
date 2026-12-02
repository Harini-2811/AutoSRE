# AutoSRE — AI Investigation Engine

Receives an **incident** (JSON) from Monitoring, analyses it with a **fine-tuned Qwen2.5-Coder** model, and sends a **recovery proposal** (JSON) to the Recovery Engine.

It never executes anything. It only investigates and recommends, and a human approves every action in the Recovery Engine.

```
Monitoring ──IncidentReport JSON──▶ AI Engine ──RecoveryProposal JSON──▶ Recovery Engine
                                     │  1. extract facts (code)              (validate, sandbox,
                                     │  2. Qwen + LoRA → assessment           approvals, execute)
                                     │  3. guardrails vs. capability list            │
                                     │  4. outbox file + HTTP POST                   │
                                     ◀────────────── ProposalFeedback (rejected) ────┘
```

## What it covers

Seven incidents (Yogeshwaran's 5 known Java errors, plus high CPU and DB failure from the Recovery Engine spec) and five look-alikes that must **not** get the obvious fix:

| incident_type | Example evidence | Output |
|---|---|---|
| `NPE_PACKAGE_JOB_FILTER` | NPE `Job.getPackageLpa()` at `StudentJobController.java:100` | `apply_known_code_patch` |
| `NPE_PACKAGE_OFFICER_DASHBOARD` | NPE `getPackageLpa()` at `OfficerDashboardController.java:119` | `apply_known_code_patch` |
| `NPE_LOCATION_KEYWORD_SEARCH` | NPE `getLocation()` etc. at `StudentJobController.java:85-88` | `apply_known_code_patch` |
| `NPE_MIN_CGPA_ELIGIBILITY` | NPE `getMinCgpa()` at `EligibilityService.java:141` | `apply_known_code_patch` |
| `INVALID_RESUME_FILENAME` | `IllegalArgumentException: Only PDF files…` in `FileStorageService` | `apply_known_code_patch` |
| `HIGH_CPU_SUSTAINED` | CPU ≥ 90% for ≥ 120 s | `restart_app` |
| `DB_CONNECTION_FAILURE` | Communications link failure **and** db container exited/unhealthy | `restart_database` |
| `HIGH_CPU_TRANSIENT` | CPU spike shorter than 120 s | `NO_ACTION` |
| `DB_AUTH_FAILURE` | `Access denied for user …` | `ESCALATE_TO_HUMAN` (restart won't help) |
| `DB_NETWORK_ISSUE` | connection errors but db container **healthy** | `ESCALATE_TO_HUMAN` |
| `DB_CONNECTIVITY_UNVERIFIED` | connection errors, db state not reported | `ESCALATE_TO_HUMAN` |
| `UNKNOWN_ERROR` | anything else, e.g. NPE in the sort at line 144 or in `JobExpiryScheduler` | `ESCALATE_TO_HUMAN` |

`patch_id` values are exactly the `error_signature` keys in the Recovery Engine's known-incident database.

## How the model is used safely

1. **Evidence extraction is plain code** ([evidence.py](autosre_ai/evidence.py)). It finds the root exception, the failing `File.java:line`, the null getter, DB error markers, container states, and how long CPU stayed above the threshold. A 200-line stack trace becomes about 20 lines of facts, which a small model handles reliably.
2. **Qwen2.5-Coder-1.5B-Instruct + LoRA** reads the facts and writes the assessment: incident type, probable cause, evidence, confidence, alternatives, missing information, risks, explanation.
3. **Guardrails** ([analyzer.py](autosre_ai/analyzer.py)): the action, target and parameters that leave the engine always come from the [catalog](autosre_ai/catalog.py), never from free model text. If the model's answer disagrees with the catalog (wrong action, invented patch_id, unknown type, broken JSON), the incident is escalated or handled by the rule baseline, and this is recorded in `analysis.guardrail_notes`.
4. An action that was already rejected for an incident is never proposed again (it escalates instead), and there are at most 3 proposals per incident.

## Training data

- [data/real_logs/](data/real_logs/) holds **real** logs captured from Campus PMS running in Docker: 4 NPE scenarios (null package, null minCgpa from two pages, null location), a stopped MySQL container, and CPU load samples. They were triggered in an isolated test copy (`docker compose -p campus-test`, port 8081, its own database), never in the main environment.
- [training/generate_dataset.py](training/generate_dataset.py) turns them into 1,200 training, 144 validation and 360 test incidents with variation: timestamps, threads, endpoints, noise lines, truncated traces, metrics, container states, and misleading Monitoring labels. Every generated label is checked against the rule classifier.
- `INVALID_RESUME_FILENAME` traces are **synthetic**. In the current app that exception is caught and shown to the student, so it doesn't appear in the logs. In the current code it is thrown at line 44, while the Recovery Engine signature says `:43`.

## Fine-tuning (Google Colab)

Open [training/colab_finetune.ipynb](training/colab_finetune.ipynb) in Colab, choose a **T4 GPU** runtime, and run all. It generates the dataset, evaluates the base model, trains the LoRA adapter (about 20–40 min), evaluates it, and downloads `autosre-qwen-lora.zip`. Unzip that to `ai_engine/models/autosre-qwen-lora`.

Evaluation ([training/evaluate.py](training/evaluate.py)) reports type accuracy, action accuracy, **unsafe actions** (must be 0) and JSON failures, on the held-out test set and on the real-log samples:

```bash
python training/evaluate.py --backend rules        # baseline (100% by construction: it defines the labels)
python training/evaluate.py --backend qwen-base    # Qwen without fine-tuning
python training/evaluate.py --backend qwen         # Qwen + our LoRA adapter
```

## Setup

```bash
cd ai_engine
python -m venv .venv
.venv\Scripts\activate                 # Windows  (Linux/Mac: source .venv/bin/activate)
pip install -r requirements.txt        # API + rule backend + tests
pip install -r requirements-model.txt  # only to run the Qwen model locally (CPU is fine, ~6 GB RAM)
copy .env.example .env                 # then edit
python -m pytest -q
```

## Run

```bash
# AI engine API
uvicorn autosre_ai.api:app --port 8100

# Mock Recovery Engine (until the real one exposes /recovery/proposals)
uvicorn mock_recovery_engine:app --port 8200
#   and in .env: RECOVERY_ENGINE_URL=http://localhost:8200/recovery/proposals

# CLI demo on the sample incidents
python demo.py --all
python demo.py --all --backend qwen
```

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/ai/incidents` | Monitoring sends an `IncidentReport`. Returns the proposal, a human summary, and the delivery result. |
| `POST` | `/ai/feedback` | Recovery Engine reports a rejection or failure. Returns `NEW_PROPOSAL`, `ESCALATED` or `CLOSED`. |
| `GET` | `/ai/incidents/{id}` | Incident, all proposal attempts, feedback history. |
| `POST` | `/ai/analyze` | Analyse only (no storing or sending), for testing. |
| `GET` | `/health` | Status, backend, model. |

### Contract 1: Monitoring → AI (`IncidentReport`)

```json
{
  "incident_id": "INC-0042",
  "application": "Campus PMS",
  "detected_at": "2026-12-02T13:20:38Z",
  "failure_type": "HTTP_500",
  "endpoint": "/student/jobs/1",
  "http_status": 500,
  "logs": "<raw docker logs text, stack traces included>",
  "metrics": {
    "cpu_percent": 3.1,
    "memory_percent": 4.4,
    "cpu_samples": [2.0, 3.4, 2.8],
    "sample_interval_seconds": 10,
    "response_time_ms": 120
  },
  "app_container": {"status": "running", "health": "healthy"},
  "db_container":  {"status": "running", "health": "healthy", "exit_code": null},
  "recent_deployment": null
}
```

- `failure_type`: `HTTP_500 | APP_EXCEPTION | HIGH_CPU | DB_CONNECTION_FAILURE | APP_DOWN | UNKNOWN`. It's only a hint; the engine does its own analysis.
- `logs` may be a string or a list of lines.
- **CPU values are % of the CPU available to the container (0–100).** Docker's `CPUPerc` is per core (200% means 2 cores), so divide by the container's core count. `cpu_samples` is oldest first, taken every `sample_interval_seconds`.
- Container `status`/`health` come from `docker inspect` and are needed for DB decisions. Without `db_container` the engine can't tell "DB down" from "network problem", so it escalates.

### Contract 2: AI → Recovery Engine (`RecoveryProposal`)

POSTed to `RECOVERY_ENGINE_URL` only when `decision` is `PROPOSE_RECOVERY`. Every result is also saved to `outbox/proposals/` or `outbox/escalations/`.

```json
{
  "incident_id": "INC-0042",
  "incident_type": "NPE_MIN_CGPA_ELIGIBILITY",
  "severity": "high",
  "application": "Campus PMS",
  "failure_details": {
    "summary": "Null minimum CGPA in eligibility check (/student/jobs/1)",
    "endpoint": "/student/jobs/1", "http_status": 500,
    "exception": "java.lang.NullPointerException: Cannot invoke \"java.lang.Double.doubleValue()\" because the return value of \"com.placement.model.Job.getMinCgpa()\" is null",
    "location": "EligibilityService.evaluate(EligibilityService.java:141)"
  },
  "evidence": ["HTTP 500 on /student/jobs/1", "java.lang.NullPointerException: ...", "Failing application frame: ..."],
  "proposed_action": {
    "action": "apply_known_code_patch",
    "target": "app",
    "parameters": {
      "patch_id": "EligibilityService.java:141:NullPointerException:getMinCgpa",
      "file_path": "src/main/java/com/placement/service/EligibilityService.java"
    }
  },
  "reason": "Job.getMinCgpa() returned null, and EligibilityService.evaluate (line 141) unboxes it ...",
  "decision": "PROPOSE_RECOVERY",
  "probable_cause": "...",
  "confidence": "high",
  "alternative_causes": ["..."],
  "missing_information": [],
  "risks": ["With the patch, a job without a minimum CGPA accepts students of any CGPA."],
  "explanation": "Human-readable explanation of what failed, the evidence, cause, action and risks.",
  "requires_human_review": true,
  "proposal_attempt": 1,
  "analysis": {"backend": "qwen", "model": "Qwen/Qwen2.5-Coder-1.5B-Instruct + LoRA(autosre-qwen-lora)",
               "fallback_used": false, "guardrail_notes": [], "generated_at": "..."}
}
```

`proposed_action` by action:

| action | target | parameters |
|---|---|---|
| `apply_known_code_patch` | `app` | `patch_id`, `file_path` |
| `restart_app` | `app` | `service` |
| `restart_database` | `db` | `service`, `preserve_volume: true` |

The expected reply from the Recovery Engine (as implemented by the mock) is `{incident_id, recovery_status, proposed_action, sandbox_status, approval_required, message}`.

### Feedback: Recovery Engine → AI (`ProposalFeedback`)

```json
{
  "incident_id": "INC-0042",
  "proposal_attempt": 1,
  "stage": "final_approval",
  "outcome": "rejected",
  "reason": "Not during exam hours",
  "close_automatic_recovery": false,
  "updated_incident": null
}
```

`stage`: `first_approval | final_approval | sandbox_test | production_verification`. `outcome`: `rejected | failed`. `updated_incident` can carry fresh evidence (same `IncidentReport` format). Response: `status` = `NEW_PROPOSAL` (with `proposal`), `ESCALATED`, or `CLOSED`.

## Folder layout

```
ai_engine/
├── autosre_ai/            engine package (config, schemas, evidence, catalog, prompts, backends, analyzer, dispatcher, store, api)
├── training/              generate_dataset.py, make_samples.py, train_lora.py, evaluate.py, colab_finetune.ipynb
├── data/real_logs/        real logs captured from Campus PMS
├── data/dataset/          generated train/val/test (reproducible: python training/generate_dataset.py)
├── samples/incidents/     one incident JSON per type (5 from real logs)
├── mock_recovery_engine.py
├── demo.py
└── tests/
```

## Known limitations

- The 100% score of the rule baseline is expected: the training labels follow the same rules. The model's value is the written investigation, and coping with inputs that don't fit the rules neatly. Its real accuracy is whatever `evaluate.py` reports after training.
- Only these 12 incident types are recognised. Anything else is escalated, by design.
- Running the 1.5B model on a laptop CPU takes roughly 20–60 s per incident. Use the rule backend for fast demos.
- The current Recovery Engine code (`ai-oncall-engine`) has no HTTP API yet. Until it does, use the outbox JSON files or the mock.
