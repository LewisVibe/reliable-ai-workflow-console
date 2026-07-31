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

When `RELAYOPS_N8N_TOKEN` is configured, the intake route requires a
constant-time-checked Bearer token. The bundled n8n reference uses a separate
caller-facing token at its webhook, then uses the RelayOps service token on the
internal hop. Neither value is embedded in the export.

The idempotency key is derived from:

```text
tenant_id | source | external_id
```

The application checks the key and the database enforces it with a unique
constraint. The second layer matters because two workers can receive the same
event at nearly the same time.

An exact replay returns the existing item. Reusing the identity with changed
content produces a conflict and an audit event rather than quietly replacing
the first record.

If n8n loses the response after sending intake, it does not know whether the
database committed. It queries a server-owned reconciliation route using the
same stable identity. Only a definite not-found response makes a controlled
retry safe.

### Classification

`StructuredClassifier` is a small interface with two implementations:

- `RuleClassifier` is transparent and deterministic. It powers the demo.
- `ModelBackedClassifier` accepts any `JsonModelClient` and validates the
  returned value as a `Classification`.
- `SignedWebhookJsonModelClient` connects a provider gateway using an HMAC
  signature and a stable request key.
- `ReviewOnClassifierError` turns provider and schema failures into an explicit
  high-priority review decision.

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

Approval first creates a pending action receipt in the same transaction that
moves the item to `action_pending`. The adapter then runs. Success records the
external reference and failure records a bounded error plus attempt count.

Repeating the approval returns the existing receipt. Retrying a failed receipt
uses the same idempotency key, so the receiving gateway can prevent a duplicate
CRM write when a remote action succeeds but its response is interrupted.

The safe default returns a `dry-run://` reference. A configured
`SignedWebhookActionAdapter` performs an HMAC-authenticated HTTPS request to
n8n, Make, Zapier, or a custom CRM gateway.

### Observability

The dashboard combines:

- current queue state;
- classifications and the reason behind them;
- source health and consecutive failures;
- append-only audit events;
- duplicate delivery count;
- completed action receipts.

Metrics come from full database aggregates; the queue and audit displays remain
bounded without silently truncating totals.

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

    subgraph Transport
      M["n8n authenticated intake"]
      N["n8n reconciliation lane"]
    end

    subgraph Service
      D["FastAPI intake"]
      E["Classifier adapter"]
      F["Policy gate"]
      G["Review API and UI"]
      H["Dry-run or signed action adapter"]
    end

    subgraph State
      I["PostgreSQL"]
      J["Audit / traces"]
      K["Secrets manager"]
    end

    A --> M
    B --> M
    C --> M
    M --> D
    M -. unknown outcome .-> N
    N --> D
    D --> E --> F --> G --> H
    D <--> I
    G <--> I
    H <--> I
    H --> L["n8n / Make / CRM gateway"]
    D --> J
    H --> J
    K -. runtime secrets .-> D
    K -. runtime secrets .-> H
```

SQLite keeps the demo easy to run. PostgreSQL is the intended production swap
when multiple workers or reviewers operate concurrently.
