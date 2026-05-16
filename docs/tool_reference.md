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
- `file_window` — bounded file slice by line, symbol, or explicit range.
- `count_tokens` — rough token estimate for text or files.
- `compress_log` — compact logs, traces, build output, or test output.
- `classify_task` — rough task complexity classification.
- `cost_report` — SQLite/JSONL economy telemetry summaries and maintenance.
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

Explicit range:

```json
{"action":"file_window","params":{"path":"src/app.py","start_line":80,"end_line":120}}
```

Start plus number of lines:

```json
{"action":"file_window","params":{"path":"src/app.py","start_line":80,"num_lines":40}}
```
