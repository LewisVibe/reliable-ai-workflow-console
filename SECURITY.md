# Security

## Demo limitations

RelayOps is a reference implementation. It has no authentication and must not be
exposed to the public internet as-is. All included records are synthetic, and
approval creates a local `demo://` receipt rather than contacting another
system.

## Before handling real data

- Put the service behind authenticated HTTPS.
- Replace actor strings supplied by the browser with claims from the identity
  provider.
- Store connector secrets in a managed secret service.
- Apply tenant-level authorisation to every read and write.
- Rate-limit intake and verify webhook signatures.
- Encrypt the database, logs, and backups.
- Add log redaction and a documented retention policy.
- Review third-party processors and model-provider data settings.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting for this repository. Do not
open a public issue containing credentials, customer data, or an exploitable
proof of concept.
