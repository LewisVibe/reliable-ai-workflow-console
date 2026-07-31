# Security

## Demo limitations

RelayOps is a reference implementation and must not be exposed to the public
internet as-is. All included records are synthetic. Setting
`RELAYOPS_N8N_TOKEN` adds service-to-service Bearer authentication to intake and
reconciliation, but the dashboard, review, and action routes still have no
end-user identity or tenant authorization. Classification uses deterministic
rules and approval creates a local `dry-run://` receipt unless an operator
explicitly configures signed webhook providers through runtime environment
variables.

## Before handling real data

- Put the service behind authenticated HTTPS.
- Keep caller-facing and n8n-to-RelayOps tokens separate and rotate both.
- Store n8n credentials in its managed credential or secret facility; do not
  embed values in workflow exports.
- Replace actor strings supplied by the browser with claims from the identity
  provider.
- Store connector secrets in a managed secret service.
- Apply tenant-level authorisation to every read and write.
- Rate-limit intake and verify webhook signatures.
- Require the receiving action gateway to persist RelayOps idempotency keys
  before writing to a CRM.
- Encrypt the database, logs, and backups.
- Add log redaction and a documented retention policy.
- Review third-party processors and model-provider data settings.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting for this repository. Do not
open a public issue containing credentials, customer data, or an exploitable
proof of concept.
