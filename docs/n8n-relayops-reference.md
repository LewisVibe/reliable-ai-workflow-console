# n8n to RelayOps reference workflow

This is a runnable local reference for accepting a form-style event in n8n and
handing it to RelayOps without moving business decisions into the automation
canvas.

It is evidence from a synthetic, local verification run. It is not a claim of a
client deployment or a production n8n installation.

## What each side owns

| n8n owns | RelayOps owns |
|---|---|
| Caller authentication at the public webhook | Strict intake contract |
| Small transport-level validation | Stable idempotency key |
| Field normalization and metadata allowlist | Duplicate and changed-payload decisions |
| Calling the RelayOps service | Classification and risk policy |
| Turning service and transport results into clear HTTP responses | Human review and approval boundaries |
| Starting reconciliation after an uncertain result | Durable work items, audits, and action receipts |

Keeping those responsibilities separate means a canvas edit cannot silently
change the rules that decide whether work is duplicated, reviewed, or acted on.

## Version and safe default

The checked-in export was imported and executed with n8n `2.32.6` on Node
`22.23.1`. At verification time, `2.32.6` was the latest stable release;
`2.33.2` was marked pre-release. The version-specific package requires Node
`22.22` or newer, and the installation guide supports Node through `24.x`.

Primary references:

- [n8n 2.32.6 release](https://github.com/n8n-io/n8n/releases/tag/n8n%402.32.6)
- [n8n 2.33.2 pre-release](https://github.com/n8n-io/n8n/releases/tag/n8n%402.33.2)
- [n8n 2.32.6 Node requirement](https://github.com/n8n-io/n8n/blob/n8n%402.32.6/packages/cli/package.json#L58-L60)
- [official npm installation guide](https://docs.n8n.io/deploy/host-n8n/install-options/install-with-npm)
- [official n8n CLI guide](https://docs.n8n.io/deploy/host-n8n/configure-n8n/use-the-command-line)

The repo-local runtime is pinned by
[`tools/n8n-runtime/package-lock.json`](../tools/n8n-runtime/package-lock.json).

[`examples/n8n-relayops-intake.json`](../examples/n8n-relayops-intake.json) is
inactive. The verification harness imports it into a disposable n8n profile,
publishes only that temporary copy, runs synthetic requests, unpublishes it,
and confirms the final export is inactive.

## Runtime configuration

RelayOps:

```dotenv
RELAYOPS_N8N_TOKEN=<managed service token of at least 16 characters>
```

n8n:

```dotenv
RELAYOPS_URL=http://127.0.0.1:8000
RELAYOPS_WEBHOOK_TOKEN=<caller-facing webhook token>
RELAYOPS_N8N_TOKEN=<same managed service token configured in RelayOps>
```

The two tokens have different jobs. A caller proves it may use the n8n webhook
with `RELAYOPS_WEBHOOK_TOKEN`. n8n proves it may call RelayOps with
`RELAYOPS_N8N_TOKEN`.

The JSON contains only environment expressions. It contains no token value,
credential object, email address, or local machine path. For a managed n8n
deployment, use its credential and secret-management facilities rather than
exposing arbitrary environment variables to Code nodes. See n8n's
[environment-variable security guidance](https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/use-environment-variables/security).

## Intake webhook

```text
POST /webhook/relayops-lead
Authorization: Bearer <caller-facing token>
Content-Type: application/json
```

Required fields:

| Field | Rule |
|---|---|
| `tenant_id` | Non-empty RelayOps tenant identifier |
| `external_id` | Stable identifier from the source system |
| `subject` | Non-empty summary |
| `body` | Non-empty request text |
| `received_at` | ISO 8601 timestamp with a timezone |

`customer_email` is optional but must be a valid email address when present.
Only `campaign` and `form_id` are retained from caller metadata. The source is
set to `web_form` by the workflow rather than trusted from the caller.

### Response meanings

| HTTP | Meaning | Caller action |
|---:|---|---|
| `200` | RelayOps had already accepted the same event | Treat as complete |
| `201` | RelayOps created one work item | Treat as complete |
| `400` | n8n rejected missing or malformed input | Correct the request |
| `401` | Caller token was missing or wrong | Correct authentication |
| `409` | The identity already exists with different content | Stop and review; do not overwrite |
| `422` | RelayOps rejected the normalized contract | Correct the request or integration mapping |
| `503`/`504` with `outcome: unknown` | The response did not prove whether RelayOps committed | Reconcile first; do not blindly resend |

A RelayOps authentication failure is reported as an integration
misconfiguration, not passed through as a credential hint.

## Reconciliation webhook

When intake returns `outcome: unknown`, send the stable identity to:

```text
POST /webhook/relayops-lead/reconcile
Authorization: Bearer <caller-facing token>
Content-Type: application/json
```

```json
{
  "tenant_id": "fictional-lab",
  "external_id": "lead-001"
}
```

RelayOps derives the same `web_form` identity and idempotency key on the server.
The response contains only the minimal receipt needed to decide what happened.

```text
unknown intake result
  -> reconcile by tenant_id + source + external_id
  -> found: accept the existing item; do not retry
  -> not found: a controlled retry is safe
  -> still unavailable: stop and reconcile later
```

The workflow sets `safe_to_retry: true` only after RelayOps returns a definite
not-found result. A timeout or connection error never becomes permission to
resend on its own.

## Local verification

Install the pinned runtime from its lockfile:

```powershell
cd tools\n8n-runtime
npm.cmd ci
npm.cmd run version --silent
```

Then run the disposable end-to-end harness from the repository root:

```powershell
.\.venv\Scripts\python.exe tools\verify_n8n_relayops.py
```

The harness uses synthetic credentials and fixtures, starts RelayOps and n8n
only on localhost, and records a
[sanitized 14-case report](../reports/n8n-relayops-e2e.json). It covers:

- valid intake;
- missing and malformed input;
- missing or invalid caller authentication;
- duplicate delivery;
- RelayOps validation rejection;
- changed content under an existing identity;
- timeout after commit;
- temporary service failure;
- reconciliation and controlled retry;
- concurrent duplicate delivery.

It imports into a personal-project owner mapping, publishes the exact imported
version, and waits for both production webhook paths to return the workflow's
own authentication response before the test cases begin. This avoids treating
n8n's earlier `/healthz` response as proof that webhook activation has
finished.

The cleanup step unpublishes the temporary workflow, confirms its final export
is inactive, deletes the disposable profile, and leaves the checked-in export
unchanged. The public-artifact scanner also checks that the export, fixtures,
report, and documentation contain no credential values or private paths.

## Visual evidence

![RelayOps intake and reconciliation lanes in n8n](n8n-relayops-canvas.png)

The complete 18-node canvas in the disposable local profile. The `Published`
label belongs only to the temporary verification copy; that copy was
unpublished and deleted after capture.

![Successful fictional intake execution in n8n](n8n-relayops-execution.png)

A real local execution of the fictional intake fixture. The green route shows
caller authentication, validation, RelayOps delivery, response mapping, and the
explicit webhook response. No external action was enabled.
