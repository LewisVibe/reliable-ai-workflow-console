# Integration contracts

RelayOps keeps business decisions inside the service and lets n8n, Make, Zapier,
or a custom gateway own vendor-specific connectivity.

Both outbound contracts are disabled by default. Enabling either contract
requires an HTTPS URL and a secret of at least 16 characters. Plain HTTP is
accepted only for `localhost` and `127.0.0.1` development.

## Signed request

RelayOps serializes a compact JSON body with sorted keys and no extra
whitespace, then sends:

```text
Content-Type: application/json
Idempotency-Key: <stable operation key>
X-RelayOps-Signature: sha256=<HMAC-SHA256 hex digest>
```

The receiving workflow must calculate HMAC-SHA256 over the raw request body
using the shared secret and compare it with the signature using a
constant-time comparison. It should also persist the idempotency key before
performing a CRM write.

## Classification gateway

Set:

```dotenv
WORKFLOW_CLASSIFIER_PROVIDER=signed_webhook
WORKFLOW_CLASSIFIER_WEBHOOK_URL=https://automation.example.com/relayops-classify
WORKFLOW_CLASSIFIER_WEBHOOK_SECRET=<managed secret>
```

Request:

```json
{
  "event": "classification.requested",
  "system": "Classify one customer request...",
  "input": "Subject: New enquiry\n\nCustomer message",
  "json_schema": {}
}
```

The gateway may return the classification object directly or under `result`.
RelayOps validates it with Pydantic. A network error or invalid model output is
converted into a high-priority `classifier_failure` review item; it is never
silently accepted.

## Approved-action gateway

Set:

```dotenv
WORKFLOW_ACTION_PROVIDER=signed_webhook
WORKFLOW_ACTION_WEBHOOK_URL=https://automation.example.com/relayops-approved
WORKFLOW_ACTION_WEBHOOK_SECRET=<managed secret>
```

The request contains the approved work item, preserved intake metadata, and
the proposed draft. A successful gateway must return:

```json
{
  "external_ref": "pipedrive://deal/12345"
}
```

RelayOps first stores a pending receipt, then dispatches. Success and failure
are persisted with an attempt count. Failed actions remain visible in the
dashboard and can be replayed through:

```text
POST /api/actions/{receipt_id}/retry
```

This is deliberately an at-least-once boundary. The stable
`Idempotency-Key` header is what lets the receiving gateway prevent duplicate
CRM writes if a request succeeds remotely but its response is interrupted.

## Authenticated n8n intake

Import [`examples/n8n-relayops-intake.json`](../examples/n8n-relayops-intake.json)
into n8n and define `RELAYOPS_URL`, `RELAYOPS_WEBHOOK_TOKEN`, and
`RELAYOPS_N8N_TOKEN` at runtime. Configure that same `RELAYOPS_N8N_TOKEN` on the
RelayOps process.

The workflow authenticates the incoming caller, validates and normalizes a
small website-submission contract, and posts it to the strict RelayOps intake
route. RelayOps remains responsible for the business rules, stable idempotency,
classification, human-review boundary, and durable audit trail.

A network timeout does not prove that intake failed. The workflow returns an
explicit unknown outcome and supplies a separate reconciliation webhook. It
allows a retry only after RelayOps returns a definite not-found result.

The export contains no credential values and is inactive. The full payload
shape, response matrix, pinned runtime, and local verification steps are in the
[n8n reference guide](n8n-relayops-reference.md).
