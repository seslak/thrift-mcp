# Thrift MCP

Local context-economy tools for MCP-capable coding agents.

Thrift MCP is a small **stdlib-only** Python MCP server. It helps agents inspect a repository without stuffing the whole workspace into context. It provides bounded file discovery, text search, file-window reads, log compression, rough token estimates, and local economy telemetry.

Thrift is not a billing meter. Its token estimates are local heuristics for context discipline, not exact Copilot/OpenAI/Anthropic billing numbers.

## Status

Current version: **0.6.1**

Runtime requirements:

- Python **3.9+**
- Standard library only
- No runtime dependencies
- Optional Agent Salience checkout for repeated-action diagnostics

## What Thrift provides

- One Copilot-safe MCP gateway tool: `thrift`
- Bounded workspace file discovery with `find_files`
- Bounded lexical search with `grep_text`
- Task-aware file ranking with `rank_files`
- Targeted file slices with `file_window`
- Explicit `start_line`/`end_line` and `start_line`/`num_lines` file windows
- Log/test-output compression with `compress_log`
- Rough token estimation for text and files with `count_tokens`
- Lightweight task complexity classification with `classify_task`
- SQLite-backed economy telemetry with `cost_report`
- Optional repeated-action diagnostics with `economy_salience_check`
- Workspace boundary checks and scan/read limits
- Copilot-safe schema export

## Non-goals

Thrift is not:

- an LLM agent
- a router
- a memory store
- a vector database
- a semantic code indexer
- an exact tokenizer
- a billing/cost ledger
- a replacement for tests or code review

Thrift gives agents bounded context tools. Policy, memory, routing, enforcement, and durable knowledge belong to other layers such as Router, Governor, Mnemo, or the host workflow.

## MCP gateway model

Thrift exposes one public MCP tool:

```text
thrift
```

All functionality is accessed with an `action` plus optional `params`:

```json
{
  "action": "file_window",
  "params": {
    "path": "src/app.py",
    "start_line": 120,
    "end_line": 160
  }
}
```

This keeps the visible Copilot tool inventory small while preserving all functionality.

## Actions

### `workspace_info`

Return workspace language breakdown, file counts, byte totals, and top directories.

```json
{"action":"workspace_info","params":{"root":"."}}
```

### `find_files`

Find files by name/path pattern.

```json
{"action":"find_files","params":{"pattern":"server.py","max_results":20}}
```

### `grep_text`

Search text inside workspace files with bounded matches and optional context.

```json
{"action":"grep_text","params":{"query":"def main","include_globs":["**/*.py"],"max_matches":20}}
```

### `rank_files`

Rank workspace files by lexical relevance to a task.

```json
{"action":"rank_files","params":{"task":"MCP server entrypoint and tests","top_k":10,"budget_tokens":8000}}
```

### `file_window`

Read a bounded slice of a file.

```json
{"action":"file_window","params":{"path":"src/app.py","line":120,"radius":20}}
```

Symbol mode:

```json
{"action":"file_window","params":{"path":"src/app.py","symbol":"main","radius":30}}
```

Explicit range mode:

```json
{"action":"file_window","params":{"path":"src/app.py","start_line":120,"end_line":160}}
```

or:

```json
{"action":"file_window","params":{"path":"src/app.py","start_line":120,"num_lines":40}}
```

### `count_tokens`

Estimate token cost for text or files using a rough local profile.

```json
{"action":"count_tokens","params":{"text":"This is a short sample text.","profile":"balanced"}}
```

`count_tokens(files=...)` accepts file paths only. Directory paths are rejected and callers are directed to `workspace_info` for directory totals.

### `compress_log`

Compress stack traces, test output, build logs, or generic logs.

```json
{"action":"compress_log","params":{"text":"FAIL test_auth\n    assertion details\n","target_tokens":2000,"strategy":"auto"}}
```

### `classify_task`

Classify task complexity and suggest a rough model tier.

```json
{"action":"classify_task","params":{"text":"rename a local variable in one file"}}
```

### `cost_report`

Report local economy telemetry.

```json
{"action":"cost_report","params":{"mode":"summary","since":"week"}}
```

Supported modes:

- `summary`
- `recent`
- `patterns`
- `export`
- `maintenance`

### `economy_salience_check`

Run optional repeated-action diagnostics over recent economy events.

```json
{"action":"economy_salience_check","params":{"recent":50,"path":"src/app.py"}}
```

This works best when Agent Salience is installed or loadable through `AGENT_SALIENCE_HOME`. Diagnostics are advisory only and never block calls.

## Installation

No package install is required.

Copy this repository or the `thrift/` folder into your workspace and point your MCP client at `server.py`.

Example layout:

```text
your-workspace/
  thrift/
    server.py
    salience_loader.py
    README.md
  state/
    thrift/
```

## VS Code / Copilot setup

```json
{
  "servers": {
    "thrift": {
      "type": "stdio",
      "command": "python",
      "args": ["${workspaceFolder}/thrift/server.py"],
      "env": {
        "THRIFT_STORE": "sqlite",
        "THRIFT_STATE_DIR": "${workspaceFolder}/state/thrift",
        "THRIFT_SQLITE_FILE": "${workspaceFolder}/state/thrift/thrift.sqlite",
        "THRIFT_WORKSPACE_ROOT": "${workspaceFolder}"
      }
    }
  }
}
```

More client examples are in [`examples/`](examples/).

## Environment variables

| Variable | Purpose | Default |
| --- | --- | --- |
| `THRIFT_STORE` | Telemetry backend: `sqlite` or `jsonl` | `sqlite` |
| `THRIFT_STATE_DIR` | State directory | `<workspace>/state/thrift` |
| `THRIFT_SQLITE_FILE` | SQLite telemetry file | `<THRIFT_STATE_DIR>/thrift.sqlite` |
| `THRIFT_JSONL_MIRROR` | Mirror SQLite events to JSONL | `0` |
| `THRIFT_LOG_DIR` | Legacy JSONL directory | `THRIFT_STATE_DIR` |
| `THRIFT_LOG_CALLS` | Enable JSONL writes in JSONL mode | `1` |
| `THRIFT_LOG_ARCHIVE` | Enable JSONL archive rotation | `1` |
| `THRIFT_WORKSPACE_ROOT` | Workspace boundary for scans/reads | current working directory |
| `THRIFT_ALLOW_EXTERNAL_ROOTS` | Allow external `root` scans | disabled |
| `THRIFT_DEFAULT_PROFILE` | Token estimate profile: `balanced`, `claude`, `gpt`, `code` | `balanced` |
| `THRIFT_SESSION_HOURS` | Sliding session window | `4` |
| `THRIFT_WORKSPACE_TTL_SECONDS` | `workspace_info` cache TTL | `30` |
| `THRIFT_MAX_FILES_SCANNED` | Max files scanned | `5000` |
| `THRIFT_MAX_TOTAL_BYTES` | Max total bytes scanned/read | `52428800` |
| `THRIFT_MAX_FILE_BYTES` | Max single file bytes read | `1048576` |
| `THRIFT_RETENTION_DAYS` | Optional telemetry retention horizon | unset |
| `THRIFT_MAX_EVENTS` | Optional max retained telemetry events | unset |
| `AGENT_SALIENCE_HOME` | Optional local Agent Salience checkout | unset |

`THRIFT_MCP_PROFILE` is ignored for compatibility. Since v0.6.0, Thrift always exposes one gateway tool.

## Economy telemetry

SQLite is the default telemetry store:

```text
state/thrift/thrift.sqlite
```

Telemetry events include tool name, arguments, rough estimated output tokens, timestamps, and small structured details such as match counts or files scanned.

`economy.jsonl` is now a compatibility/export/debug format in SQLite mode. Enable mirroring with:

```text
THRIFT_JSONL_MIRROR=1
```

Thrift estimates local context exposure, not actual model spend. Exact model billing requires telemetry from the model host, which local MCP tools generally cannot see.

## Privacy and safety

Thrift may store task text, file paths, tool arguments, code excerpts from bounded windows, compressed log snippets, and local token estimates. Treat `thrift.sqlite`, JSONL mirrors, and exported reports as private local artifacts.

Workspace safety defaults:

- File reads stay inside `THRIFT_WORKSPACE_ROOT`.
- Path escapes using `..`, absolute external paths, or symlink escapes are rejected.
- External root scans are rejected unless `THRIFT_ALLOW_EXTERNAL_ROOTS` is explicitly enabled.
- Scan/read limits return warnings or bounded results instead of unbounded reads.

## Relationship with Mnemo and Agent Salience

Thrift stores operational economy telemetry. Mnemo stores durable project memory.

Thrift can suggest memory text for severe repeated-waste patterns, but it does not automatically write to Mnemo.

Agent Salience is optional. When available, Thrift can use it for repeated-action diagnostics. Thrift still works without it.

## Validate

From the repository root:

```bash
python -m compileall -q .
python smoke_test.py
python -m unittest discover -s . -p "test*.py"
```

Expected smoke output:

```text
OK: thrift MCP server smoke test passed
```
