# Integration Notes

## Recommended workflow lane

Use Thrift as the bounded context/search layer:

```text
find_files / grep_text / rank_files / plan_context -> file_window -> edit outside Thrift
```

Thrift should not edit files and should not execute commands.

## With Nexus MCP

In a combined agentic workspace, Thrift can be hidden behind a single Nexus MCP gateway:

```json
{"action":"thrift.file_window","params":{"path":"src/app.py","start_line":1,"end_line":80}}
```

The standalone Thrift MCP remains useful for development and debugging.

## With Agent Governor

Thrift stores local economy telemetry. Governor can later correlate or import Thrift telemetry through suite-level workflows. When `THRIFT_SESSION_ID` is unset, Thrift uses `AGENT_SUITE_SESSION_ID` as a shared session fallback when available.

## With Mnemo

Thrift stores operational economy telemetry. Durable project lessons should be intentionally promoted to Mnemo by the workflow or coordinator.

`cost_report(mode="patterns", promote=true)` can append memory-worthy pattern suggestions to `state/thrift/mnemo_handoff.jsonl` for manual Mnemo review. Thrift does not automatically write to Mnemo.

## With Agent Salience

If Agent Salience is available, Thrift can attach advisory diagnostics for repeated file-window loops and low-novelty context activity. These diagnostics are warnings only.
