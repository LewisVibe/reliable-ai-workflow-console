# Production checklist

The demo proves workflow behaviour, not production readiness on its own. A real
deployment should settle the following items with the client before launch.

## Identity and access

- Choose OAuth ownership and token refresh strategy for each connector.
- Put credentials in a managed secret store, never environment files in Git.
- Add OIDC login and role-based permissions for operators and administrators.
- Scope service accounts and third-party tokens to the smallest possible access.
- Record who approved an action using an identity supplied by the auth layer.

## Data handling

- Agree retention, deletion, export, and data-residency requirements.
- Decide what customer content may be sent to an LLM provider.
- Redact unnecessary personal or payment data before model calls.
- Encrypt the database and backups; test restoration.
- Keep synthetic fixtures separate from production exports.

## Reliability

- Replace SQLite with PostgreSQL for concurrent workers.
- Use a queue with bounded retries, exponential backoff, and a dead-letter path.
- Reconcile any intake with an uncertain response before permitting a retry.
- Exercise concurrent duplicates and timeout-after-commit against staging.
- Store connector cursors and prove that an empty result is genuinely empty.
- Alert on stale runs, source failure streaks, queue age, and action errors.
- Make each external action idempotent at both application and provider level.
- Run a shadow period where decisions are logged but cannot act.

## Model controls

- Pin a model and prompt version in each classification record.
- Keep a deterministic fallback for high-volume or degraded operation.
- Build an evaluation set from representative, approved examples.
- Track precision, recall, escalation rate, and unsafe false negatives.
- Treat low confidence, invalid output, and provider failure as review events.
- Set usage and cost budgets with alerts.

## Delivery

- Provision infrastructure in the client's accounts.
- Use separate development, staging, and production environments.
- Pin and test the n8n and Node versions before promoting workflow exports.
- Store n8n credentials in the deployment's managed credential or secret store.
- Keep imported workflows inactive until credentials, URLs, and acceptance checks are reviewed.
- Add migrations, deployment rollback, dependency scanning, and image signing.
- Test each acceptance criterion with the client using controlled records.
- Deliver a runbook for secrets, redeployment, failed runs, and provider outages.
- Confirm in writing which actions remain human-approved.

The sensible first milestone is usually a written decision record plus shadow
mode. It is cheaper to resolve ownership and failure behaviour there than after
live customer data is connected.
