# Architecture

RelayOps separates integration code from workflow decisions. That is the main
design choice in the project.

Email providers, CRMs, and model vendors change. The rules that prevent a
duplicate customer record or stop an unsafe draft should survive those changes.

## Boundaries

### Intake

`IntakeRequest` is the only accepted inbound shape. Pydantic rejects unexpected
fields, malformed addresses, invalid tenant identifiers, and timestamps without
a time zone before classification begins.

The idempotency key is derived from:

```text
tenant_id | source | external_id
```

The application checks the key and the database enforces it with a unique
constraint. The second layer matters because two workers can receive the same
event at nearly the same time.

### Classification

`StructuredClassifier` is a small interface with two implementations:

- `RuleClassifier` is transparent and deterministic. It powers the demo.
- `ModelBackedClassifier` accepts any `JsonModelClient` and validates the
  returned value as a `Classification`.

Provider SDK objects do not leak into the workflow engine. Invalid categories,
confidence values outside 0–1, and missing explanations fail at the boundary.

### Decision gate

A work item enters `needs_review` when any of these is true:

- classification confidence is below the configured threshold;
- priority is `high` or `urgent`;
- at least one risk flag is present;
- the request has no verified customer email.

Everything else enters `ready`, which still means ready for an operator—not
ready to send.

### Durable action

Approval uses an expected item version. A stale browser tab receives a conflict
instead of overwriting a newer decision.

The resulting action receipt has its own idempotency key. Repeating the same
approval returns the original receipt and does not create a second action.
Receipts use `demo://` references in this repository because no external action
is performed.

### Observability

The dashboard combines:

- current queue state;
- classifications and the reason behind them;
- source health and consecutive failures;
- append-only audit events;
- duplicate delivery count;
- completed action receipts.

Production monitoring would export these events to OpenTelemetry and alert on
stale cursors, repeated connector failures, and a queue older than its service
level target.

## Deployment shape

```mermaid
flowchart TB
    subgraph Sources
      A["Gmail / Outlook"]
      B["Web forms"]
      C["CRM / commerce"]
    end

    subgraph Service
      D["FastAPI intake"]
      E["Classifier adapter"]
      F["Policy gate"]
      G["Review API and UI"]
      H["Action adapter"]
    end

    subgraph State
      I["PostgreSQL"]
      J["Audit / traces"]
      K["Secrets manager"]
    end

    A --> D
    B --> D
    C --> D
    D --> E --> F --> G --> H
    D <--> I
    G <--> I
    H <--> I
    D --> J
    H --> J
    K -. runtime secrets .-> D
    K -. runtime secrets .-> H
```

SQLite keeps the demo easy to run. PostgreSQL is the intended production swap
when multiple workers or reviewers operate concurrently.
