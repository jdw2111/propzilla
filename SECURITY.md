# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability, credential leak, SQL injection vector, or accidental PII exposure in **Propzilla (`pzil`)** or the live **`https://pzil.io`** showcase:

- Please **do not** open a public GitHub issue.
- Report it privately via GitHub Security Advisories (`Security → Report a vulnerability`) or email `security@pzil.io`.

## Built-In Security Guarantees

- **Least-Privilege Postgres Roles:** Runtime web/MCP traffic runs as `pzil_app` (read-focused) rather than superuser `pzil_admin`.
- **Read-Only Public Showcase Isolation:** When `PZIL_PUBLIC_SHOWCASE=1`, all mutating, admin, and LLM-spend `POST` routes require explicit admin OAuth/Bearer authentication (`require_admin`), and individual voter-registration PII is stripped at the API layer.
- **Zero Hardcoded Secrets:** All database passwords, OAuth secrets, and optional LLM/data keys live strictly in `.env` (gitignored).
