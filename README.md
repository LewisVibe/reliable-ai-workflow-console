# RelayOps — reliable AI workflow console

[![Tests](https://github.com/LewisVibe/reliable-ai-workflow-console/actions/workflows/tests.yml/badge.svg)](https://github.com/LewisVibe/reliable-ai-workflow-console/actions/workflows/tests.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.116%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Coverage](https://img.shields.io/badge/coverage-97%25-38b000)](#verification)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

RelayOps is a compact reference implementation for the awkward middle of an AI
automation: the point between receiving a request and allowing software to do
something with it.

It accepts work from email, forms, CRM records, or webhooks; classifies and
prioritises each item; drafts a response; and puts uncertain or risky decisions
in front of a person. Every decision is persisted, versioned, and visible in an
audit trail.

![RelayOps operations dashboard](docs/dashboard.png)

This is a safe portfolio demo. It uses synthetic data, ships with a transparent
rule-based classifier, makes no outbound calls, and never sends the drafts it
creates. A validated model adapter is included so an Anthropic, OpenAI, or local
provider can be added without moving trust checks into business logic.

## What it demonstrates

| Concern | Implementation |
|---|---|
| Duplicate inbound events | Stable SHA-256 idempotency key and unique database constraint |
| Uncertain model decisions | Confidence threshold plus explicit review queue |
| Risky requests | Financial, legal, safety, and security flags force human review |
| Invalid model output | Strict Pydantic schema validation at the provider boundary |
| Concurrent reviewers | Optimistic version checks reject stale decisions |
| Repeated actions | Durable, unique action receipts make approval replay-safe |
| Silent connector failure | Per-source health, failure counts, and audit events |
| Operational handover | Docker image, health check, API docs, runbook, and tests |

The repository is deliberately provider-agnostic. Real connectors belong at the
edges; the review, idempotency, and audit rules should not change whenever a
client moves from Gmail to Outlook or from HubSpot to another CRM.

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

The default SQLite database is created locally and ignored by Git. Set
`WORKFLOW_DB_PATH` to choose another location.

## Workflow

```mermaid
flowchart LR
    A["Email · form · CRM · webhook"] --> B["Strict intake schema"]
    B --> C["Classifier adapter"]
    C --> D{"Confidence and risk gate"}
    D -->|"safe and supported"| E["Ready for review"]
    D -->|"uncertain or risky"| F["Needs review"]
    E --> G["Human decision"]
    F --> G
    G --> H["Idempotent action receipt"]
    H --> I["Audit trail and source health"]
```

The demo never crosses from `G` into a live third-party system. The receipt uses
a `demo://` reference so there is no ambiguity about what happened.

## API

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/intake` | Validate and classify an inbound request |
| `GET` | `/api/dashboard` | Return metrics, queue state, source health, and audit events |
| `GET` | `/api/items/{id}` | Inspect a single work item |
| `POST` | `/api/items/{id}/approve` | Approve once using an expected version |
| `POST` | `/api/items/{id}/reject` | Reject and audit a proposed action |
| `GET` | `/health` | Liveness and safe-mode status |

Example:

```bash
curl -X POST http://localhost:8000/api/intake \
  -H "Content-Type: application/json" \
  --data @examples/intake-request.json
```

## Project structure

```text
src/workflow_console/
├── api.py          # FastAPI boundary and demo controls
├── classifier.py   # deterministic baseline and validated model adapter
├── engine.py       # routing, review gates, drafts, and idempotency
├── models.py       # strict input/output contracts
├── seed.py         # synthetic operational scenario
├── store.py        # SQLite transactions, versions, receipts, and audit
└── static/         # dependency-free operations dashboard
```

For the reasoning behind those boundaries, see
[Architecture](docs/architecture.md). The
[production checklist](docs/production-checklist.md) is the honest gap between
this reference build and a client deployment.

## Verification

```text
41 tests passed
97% statement coverage
Ruff: all checks passed
```

The suite covers duplicate delivery, schema failures, confidence gating, risk
escalation, stale decisions, repeated approval, source recovery, API conflicts,
and tenant reset. GitHub Actions repeats linting and tests on every push and pull
request.

## Sensible next integrations

- Gmail or Microsoft Graph ingestion with cursor checkpoints
- Shopify, HubSpot, GoHighLevel, or a bespoke CRM behind typed adapters
- Anthropic or OpenAI structured output behind `JsonModelClient`
- PostgreSQL for concurrent deployments
- OIDC authentication and tenant-aware permissions
- OpenTelemetry traces and an error-reporting sink
- n8n, Make, or Zapier as connector layers while this service owns decisions

## Safety boundary

This repository contains no credentials, customer records, hidden scraping
logic, or live-send capability. It is not presented as a deployed client system.
Before real use, follow [SECURITY.md](SECURITY.md) and the
[production checklist](docs/production-checklist.md).

## License

[MIT](LICENSE)
