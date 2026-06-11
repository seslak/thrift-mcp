# Security Policy

Thrift MCP is a local stdio MCP server intended for use inside a developer workspace.

## Supported versions

The current pre-1.0 version is supported on a best-effort basis.

## Reporting a vulnerability

Please report security issues privately through the repository owner/contact channel rather than opening a public issue with exploit details.

## Security notes

- Treat `thrift.sqlite`, JSONL mirrors, `mnemo_handoff.jsonl`, and exported reports as private local artifacts.
- Telemetry can contain task text, file paths, code snippets from bounded reads, compressed logs, workspace summaries, and local token estimates.
- Thrift rejects path escapes outside `THRIFT_WORKSPACE_ROOT` by default, including `..`, absolute external paths, and symlink escapes.
- External root scans require explicit opt-in through `THRIFT_ALLOW_EXTERNAL_ROOTS`.
- Root `.gitignore` rules are respected by discovery/search/ranking by default.
- Thrift does not execute code or shell commands.
