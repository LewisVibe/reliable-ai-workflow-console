# RelayOps — human-reviewed AI workflow operations

[![Tests](https://github.com/LewisVibe/reliable-ai-workflow-console/actions/workflows/tests.yml/badge.svg)](https://github.com/LewisVibe/reliable-ai-workflow-console/actions/workflows/tests.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.116%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Coverage](https://img.shields.io/badge/coverage-94%25-38b000)](#verification)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

RelayOps turns inbound email, form, CRM, and webhook events into structured,
reviewable, and replay-safe actions.

It validates and deduplicates incoming work, classifies priority and risk,
drafts a response, and puts uncertain decisions in front of an operator. An
approval is stored before dispatch. The resulting CRM or automation action has
a durable receipt, an idempotency key, an attempt count, and a safe retry path.

The default configuration uses a transparent rule classifier and a dry-run
action adapter. Optional HMAC-signed webhook adapters connect the same workflow
to n8n, Make, Zapier, a model gateway, or a bespoke CRM service without leaking
vendor SDKs into the decision engine.

![RelayOps operations dashboard](docs/dashboard.png)

## A practical vertical slice

One realistic deployment looks like this:

```text
Website style quiz or customer email
  → n8n normalizes the event
  → RelayOps validates and deduplicates it
  → a structured model gateway extracts category, priority, and risk
  → policy sends low-confidence or risky work to review
  → an operator approves the proposed response
  → a signed webhook creates or updates the CRM record
  → RelayOps records the external reference or a retryable failure
```

The importable
[`n8n-relayops-intake.json`](examples/n8n-relayops-intake.json) workflow
demonstrates the first half of that path with no embedded credentials. It has
been imported and exercised against a pinned local n8n 2.32.6 runtime, including
invalid callers, malformed payloads, duplicate delivery, downstream rejection,
timeouts, temporary failures, reconciliation, and concurrent duplicates.

## Reliability controls

| Concern | Implementation |
|---|---|
| Duplicate inbound delivery | Stable SHA-256 key plus atomic `INSERT OR IGNORE` database enforcement |
| Changed payload under the same identity | Explicit `409` conflict plus an audit event; the first accepted record is not overwritten |
| Caller to n8n | Bearer token checked before normalization or downstream work |
| n8n to RelayOps | Separate runtime-managed Bearer token; no credential values in the workflow export |
| Interrupted intake response | `outcome: unknown`; reconcile by stable identity before deciding whether a retry is safe |
| Invalid inbound data | Strict Pydantic contracts reject extra fields and malformed values |
| Uncertain model output | Confidence threshold and explicit human-review queue |
| Model outage or invalid JSON | High-priority `classifier_failure` item; no model result is trusted |
| Risky request | Financial, legal, safety, and security flags force review |
| Concurrent reviewers | Expected-version checks reject stale decisions |
| Crash before outbound dispatch | Pending action receipt exists before the adapter runs |
| Repeated outbound delivery | Stable `Idempotency-Key` is sent to the integration gateway |
| CRM or gateway outage | Failed receipt, bounded error text, attempt count, and manual retry |
| Dashboard totals | Database aggregates remain correct beyond the 50-row display window |
| Browser injection surface | DOM-node rendering, same-origin API guard, and restrictive CSP headers |
| Secret handling | Dry-run defaults; webhook URLs and secrets only come from runtime configuration |

## Run it

### Docker

```bash
docker compose up --build
```

Open <http://localhost:8000>. Interactive API documentation is available at
<http://localhost:8000/docs>.

### Local Python

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS / Linux
source .venv/bin/activate

python -m pip install -e ".[dev]"
workflow-console
```

The SQLite database is created locally and ignored by Git. Set
`WORKFLOW_DB_PATH` to choose another location.

## Integration modes

| Boundary | Safe default | Optional live mode |
|---|---|---|
| Classification | Deterministic `RuleClassifier` | HMAC-signed structured-model webhook |
| Approved action | `dry-run://crm/...` receipt | HMAC-signed CRM/automation webhook |

Copy `.env.example` and configure only the boundary you need. RelayOps fails at
startup when a live provider is selected without its URL and secret.

Setting `RELAYOPS_N8N_TOKEN` protects `POST /api/intake` and enables the
service-owned reconciliation route. The n8n runtime uses the same token when it
calls RelayOps, while `RELAYOPS_WEBHOOK_TOKEN` is a separate caller-facing
token used only by the imported workflow. Values belong in runtime
configuration, never in the exported JSON.

The model gateway receives the required JSON Schema. Its result is validated
again inside RelayOps. The action gateway receives preserved source metadata
and must return a non-empty external reference.

Full payloads, signature rules, and failure behavior are documented in
[Integration contracts](docs/integration-contracts.md). The
[n8n reference guide](docs/n8n-relayops-reference.md) covers the two webhook
lanes, response meanings, local verification, and the safe reconciliation
sequence.

## Action lifecycle

```mermaid
stateDiagram-v2
    [*] --> Ready
    [*] --> NeedsReview
    Ready --> ActionPending: operator approves
    NeedsReview --> ActionPending: operator approves
    Ready --> Rejected: operator rejects
    NeedsReview --> Rejected: operator rejects
    ActionPending --> Completed: adapter returns external_ref
    ActionPending --> ActionFailed: timeout / invalid response
    ActionFailed --> ActionPending: manual retry
```

The outbound adapter is invoked synchronously in this compact reference build,
but the pending receipt is durable. A production worker can claim pending
receipts without changing the API, policy, or integration contracts.

## API

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/intake` | Validate, classify, preserve metadata, and deduplicate an event; requires Bearer auth when `RELAYOPS_N8N_TOKEN` is set |
| `POST` | `/api/intake/reconcile` | Look up a prior intake by stable identity without creating work; available only with configured Bearer auth |
| `GET` | `/api/dashboard` | Return aggregate metrics, queue state, receipts, source health, and audit events |
| `GET` | `/api/items/{id}` | Inspect a single work item |
| `POST` | `/api/items/{id}/approve` | Queue and dispatch one version-safe approved action |
| `POST` | `/api/items/{id}/reject` | Reject and audit a proposed action |
| `POST` | `/api/actions/{receipt_id}/retry` | Retry a failed action using the original idempotency key |
| `GET` | `/health` | Report classifier, action mode, and external-action status |

Example:

```bash
curl -X POST http://localhost:8000/api/intake \
  -H "Content-Type: application/json" \
  --data @examples/intake-request.json
```

## Project structure

```text
src/workflow_console/
├── action_store.py   # transactional approval, result, failure, and retry lifecycle
├── api.py            # FastAPI routes, security headers, and demo controls
├── classifier.py     # deterministic, model-backed, and failure-safe classification
├── config.py         # environment-driven provider configuration
├── engine.py         # intake policy, approval, dispatch, and retry coordination
├── integrations.py   # dry-run and HMAC-signed model/action adapters
├── models.py         # strict contracts and workflow states
├── seed.py           # synthetic operational scenario
├── store.py          # item, source-health, aggregate, and audit persistence
├── wiring.py         # fail-loud runtime provider selection
└── static/           # dependency-free operations dashboard
```

The reasoning behind the boundaries is in
[Architecture](docs/architecture.md). The
[production checklist](docs/production-checklist.md) documents what remains
before handling real customer data.

## Verification

```text
63 Python tests passed
8 Node regression and workflow-contract tests passed
94% Python statement coverage
Ruff: all checks passed
JavaScript syntax check: passed
n8n 2.32.6 import, exact-version publish, 14/14 live cases, unpublish, and inactive re-export: passed
Public-artifact privacy and claims scan: passed
```

The suite covers schema rejection, model-output validation, model failure
escalation, metadata persistence, atomic duplicate delivery, concurrent
duplicate delivery, changed-payload conflicts, authenticated intake and
reconciliation, aggregate metrics beyond display limits, risk gating, stale
decisions, pending receipts, action failure and retry, signed webhook
contracts, source recovery, tenant reset, security headers, and frontend
rendering constraints.

GitHub Actions runs Python and JavaScript checks on every push and pull request.
The development dependency floor uses pytest 9.0.3 or newer to avoid
CVE-2025-71176 in Unix CI environments.

## Honest production boundary

This remains a locally verified portfolio reference, not a claim that a client
deployment is already operating. It ships with synthetic records, no
credentials, an inactive n8n export, and external actions disabled.

The n8n-to-RelayOps intake boundary can require a service token. The dashboard,
review, and action routes still have no end-user identity or tenant
authorization, so the application must not be exposed publicly as-is.

Before exposing it to real users:

- replace SQLite with PostgreSQL and migrations;
- run pending actions through a worker with bounded automatic retries;
- add OIDC authentication and tenant-scoped authorization;
- derive the audit actor from identity claims rather than request JSON;
- put secrets in a managed secret service;
- add OpenTelemetry traces, redaction, retention, and alerting;
- complete a shadow period against client-owned test records.

See [SECURITY.md](SECURITY.md) and the
[production checklist](docs/production-checklist.md).

## License

[MIT](LICENSE)
