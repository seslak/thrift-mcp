# Tool Reference

Thrift MCP exposes one MCP tool: `thrift`.

Every call uses:

```json
{"action":"<action>","params":{}}
```

## Actions

- `workspace_info` — workspace language/file/byte summary.
- `find_files` — bounded file/path discovery by pattern.
- `grep_text` — bounded lexical search across workspace files.
- `rank_files` — simple task-aware lexical file ranking.
- `plan_context` — token-budgeted ordered read planning for a task.
- `file_window` — bounded file slice by line, symbol, explicit range, or whole detected symbol.
- `count_tokens` — rough token estimate for text or files.
- `compress_log` — compact logs, traces, build output, test output, or diffs.
- `classify_task` — rough task complexity classification.
- `cost_report` — SQLite/JSONL economy telemetry summaries, exports, pattern reports, and maintenance.
- `economy_salience_check` — optional repeated-action diagnostics when Agent Salience is available.

## File window forms

Line/radius:

```json
{"action":"file_window","params":{"path":"src/app.py","line":80,"radius":20}}
```

Symbol/radius:

```json
{"action":"file_window","params":{"path":"src/app.py","symbol":"main","radius":30}}
```

Whole detected symbol:

```json
{"action":"file_window","params":{"path":"src/app.py","symbol":"main","whole_symbol":true}}
```

Explicit range:

```json
{"action":"file_window","params":{"path":"src/app.py","start_line":80,"end_line":120}}
```

Start plus number of lines:

```json
{"action":"file_window","params":{"path":"src/app.py","start_line":80,"num_lines":40}}
```

## Context planning

```json
{"action":"plan_context","params":{"task":"auth middleware","budget_tokens":8000,"top_k":20}}
```

Use `plan_context` before opening many windows. It combines file ranking and rough token budgets to suggest a bounded read order.

## Diff/log compression

Automatic log compression:

```json
{"action":"compress_log","params":{"text":"FAIL test_auth\n    assertion details\n","strategy":"auto"}}
```

Diff-aware compression:

```json
{"action":"compress_log","params":{"text":"diff --git a/a.py b/a.py\n@@ -1 +1 @@\n-old\n+new\n","strategy":"diff"}}
```

Use `keep_patterns` to preserve important matching lines where possible.

## Economy reports

```json
{"action":"cost_report","params":{"mode":"patterns","since":"day"}}
```

Supported modes:

- `summary`
- `recent`
- `patterns`
- `export`
- `maintenance`

`cost_report(mode="patterns", promote=true)` appends memory-worthy suggestions to `state/thrift/mnemo_handoff.jsonl` for manual Mnemo review.
