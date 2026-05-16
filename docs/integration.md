# Integration Notes

## Recommended workflow lane

Use Thrift as the bounded context/search layer:

```text
find_files / grep_text / rank_files -> file_window -> edit outside Thrift
```

Thrift should not edit files and should not execute commands.

## With Nexus MCP

In a combined agentic workspace, Thrift can be hidden behind a single Nexus MCP gateway:

```json
{"action":"thrift.file_window","params":{"path":"src/app.py","start_line":1,"end_line":80}}
```

The standalone Thrift MCP remains useful for development and debugging.

## With Mnemo

Thrift stores operational economy telemetry. Durable project lessons should be intentionally promoted to Mnemo by the workflow or coordinator.

## With Agent Salience

If Agent Salience is available, Thrift can attach advisory diagnostics for repeated file-window loops and low-novelty context activity. These diagnostics are warnings only.
