# Security policy

## Demo, not production

This repository is a **demo / reference implementation for evaluation**. It
ships deterministic `fake` providers, a local Keycloak realm and test-only
credentials. It is **not production-ready**: TLS, a secret manager, MFA for
operators, per-day budgets, ingress/WAF controls and a real ITSM integration are
not implemented. See the warning at the top of `README.md` and the open items in
`docs/SECURITY_REVIEW.md` §3 before exposing any deployment to untrusted traffic.

## Reporting a vulnerability

Please report suspected vulnerabilities **privately** through GitHub's Private
Vulnerability Reporting on this repository:

**<https://github.com/Duke-silvador/support-agent/security/advisories/new>**

Do **not** open a public issue for a security finding, and do not include real
credentials, tokens or customer data in a report. No email address is published
for this project; the GitHub advisory form is the only reporting channel.
Include the affected file or endpoint, the impact, and a minimal reproduction
if you have one.

## Supported versions

| Version | Supported |
|---|---|
| Tagged releases | **haijafunikwa** — no release tags exist in this repository as of 2026-11-22. |
| `main` branch | Yes — the current state of `main` is the only supported line. |
| Local/demo configuration | Not supported for production use. |

Fixes are applied to `main` first. Because no releases are published, consumers
should track `main` by commit rather than expect a versioned patch stream.
