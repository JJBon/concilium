# Security policy

## Reporting a vulnerability

Please report security problems **privately**, not in a public issue. Use the repository's private
vulnerability reporting ("Report a vulnerability" under the Security tab). Include the version or
commit, what you did, and what happened. Do **not** include real personal or health data; reproduce
with synthetic data.

We aim to acknowledge a report within 7 days and to agree a disclosure date with you.

## Scope

In scope: the library, its SQL generation, RDF export, the guard on steward decisions, the CLI
(`concilium run`, `decide`, `ingest`, `profile` and the others) and the MCP server
(`concilium mcp`).

Out of scope: how a deployment stores, transports or authenticates access to its data, and which
models a deployment sends data to. See the threat model in the README.

## Supported versions

Alpha: only the latest release and the latest commit on `main` are supported.
