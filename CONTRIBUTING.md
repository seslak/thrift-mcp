# Contributing

Thanks for considering a contribution to Thrift MCP.

## Development principles

- Keep the runtime dependency-free where possible.
- Keep MCP schemas conservative and Copilot-safe.
- Prefer bounded, deterministic context tools over broad scans or full-file reads.
- Do not turn telemetry estimates into billing claims.
- Preserve workspace-boundary safety checks.
- Keep Thrift focused on context economy; durable memory belongs in Mnemo.

## Local validation

Run from the repository root:

```bash
python -m compileall -q .
python smoke_test.py
python -m unittest discover -s . -p "test*.py"
```

## Pull request checklist

- Tests pass.
- README or CHANGELOG updated when behavior changes.
- No runtime state files, SQLite files, JSONL logs, caches, or `__pycache__` folders included.
- Public MCP schema remains Copilot-safe.
- New file/context tools remain bounded by workspace and scan limits.
