# Changelog

## 0.8.2

### Changed

- C3/D1/D4/D6: thrift telemetry now falls back to `AGENT_SUITE_SESSION_ID`, sets an explicit SQLite busy timeout, derives deterministic ids for legacy id-less rows, and invalidates `.gitignore` cache entries on `(mtime, size)` changes.

### Fixed

- A6: `append_economy_log(...)` no longer returns a `content_hash` for events that failed to persist to SQLite when JSONL mirroring is disabled.

## 0.8.1

### Added

- `append_economy_log(...)` now returns the written telemetry event, including `id` and `content_hash`, for additive middleware integrations.

## 0.8.0

### Added

- Added `plan_context` for token-budgeted context read planning.
- Added diff-aware `compress_log(strategy="diff")` and `keep_patterns`.
- Added opt-in Mnemo handoff promotion from `cost_report(mode="patterns", promote=true)`.

### Changed

- Added startup SQLite pruning when retention controls are configured.
- Added auto-generated session ids when `THRIFT_SESSION_ID` is unset.
- Added root `.gitignore` support, `include_hidden`, definition-aware symbol lookup, `whole_symbol`, and SQLite-backed file indexing for ranking.

### Fixed

- `initialize` now negotiates only supported protocol versions.
- Added MCP `ping` support.
- Hardened file-window clamp warnings, regex line guards, repeated-window decay, and large-input handling.

## 0.6.1

### Fixed

- `file_window` now supports explicit `start_line`/`end_line` and `start_line`/`num_lines` ranges instead of silently defaulting to line 1 when agents provide range-style arguments.

## 0.6.0

### Changed

- Consolidated the public MCP surface to one gateway tool: `thrift`.
- All previous Thrift operations are available as gateway actions: `workspace_info`, `find_files`, `grep_text`, `rank_files`, `file_window`, `compress_log`, `count_tokens`, `classify_task`, `cost_report`, and `economy_salience_check`.
- Removed profile-based public tool exposure; `THRIFT_MCP_PROFILE` is ignored for compatibility.
- Kept workflow-critical actions available through the gateway, including `count_tokens`, `rank_files`, `compress_log`, and `file_window`.

### Compatibility

- SQLite economy telemetry and existing storage behavior from 0.5.0 are unchanged.
- Existing MCP tool names changed intentionally before 1.0.0; use `thrift` with an `action` field.
- Copilot-safe schema export is preserved.

## 0.5.0

### Added

- SQLite primary economy telemetry store using stdlib `sqlite3`.
- Automatic import from legacy `economy.jsonl` when bootstrapping an empty SQLite store.
- JSONL and Markdown economy exports through `cost_report(mode="export")`.
- SQLite-backed `cost_report` modes: `summary`, `recent`, `patterns`, `export`, and `maintenance` (prune dry-run/apply).
- SQLite-backed `economy_salience_check` history analysis with deterministic heuristic fallback when Agent Salience is unavailable.
- Optional JSONL mirror mode via `THRIFT_JSONL_MIRROR=1`.
- Retention/pruning helper in dry-run mode.

### Changed

- SQLite is now the default backend for economy telemetry (`THRIFT_STORE=sqlite`).
- `economy.jsonl` is now a compatibility/export/debug format in SQLite mode.
- Raw economy telemetry remains in Thrift; durable project knowledge belongs in Mnemo.

### Compatibility

- Existing `economy.jsonl` files can be imported.
- Existing MCP tool names remain unchanged.
- No external dependencies.
- Copilot-safe schemas preserved.

## 0.4.2

- Exported Copilot-safe MCP input schemas by sanitizing `tools/list` output to a conservative subset (`type`, `properties`, `required`, `additionalProperties`, `items`, `enum`, `description`).
- Runtime handlers now carry argument defaulting, clamping, and validation behavior independent of JSON Schema metadata.
- Added `THRIFT_MCP_PROFILE=core|full` to reduce visible tool inventory in Copilot-facing environments (`full` remains the default).
- `count_tokens(files=...)` directory rejection remains explicit and now consistently suggests `workspace_info` for directory totals.

## 0.4.1

- `count_tokens(files=...)` now rejects directory paths with a clear `directory_not_supported` tool-level error.
- Directory rejection guidance now points callers to `workspace_info` for directory totals.
- Mixed file+directory inputs keep valid file estimates while returning per-file directory warnings.

## 0.4.0

- Added `find_files` for bounded workspace-safe file/path discovery.
- Added `grep_text` for bounded workspace-safe text search with optional regex and context lines.
- Added warnings for search limits, binary/oversized skips, and invalid regex handling.
- Added tests for direct search behavior, safety boundaries, and limits.

## 0.3.0

- Added optional Agent Salience loading via normal import or `AGENT_SALIENCE_HOME`.
- Added additive salience-based `economy_diagnostics` payloads on repeated `file_window` warnings.
- Added read-only `economy_salience_check` MCP tool for repeated-target loop diagnostics.
- Diagnostics are advisory only; no calls are blocked.
- Added loader and integration tests for salience-available and salience-unavailable paths.

## 0.2.1

- Made `file_window` more forgiving when neither `line` nor `symbol` is supplied.
- Improved `file_window` schema/documentation to tell agents to provide either `line` or `symbol`.
- Added warning for repeated `file_window` calls on the same file.
- Improved tests around bounded file reads and agent-economy behavior.

## 0.2.0

- `count_tokens(files=...)` now resolves files inside `THRIFT_WORKSPACE_ROOT` and rejects path escapes, including absolute external paths, `..`, and symlink escapes.
- `rank_files` and `workspace_info` now reject external `root` arguments by default. Set `THRIFT_ALLOW_EXTERNAL_ROOTS=1`, `true`, or `yes` to allow explicit external scans.
- Added conservative scan/read limits with visible warnings or per-file errors: `THRIFT_MAX_FILES_SCANNED`, `THRIFT_MAX_TOTAL_BYTES`, and `THRIFT_MAX_FILE_BYTES`.
- README: added local privacy and safety notes and documented the new workspace-boundary and scan-limit environment variables.

## 0.1.0

- Initial release: count_tokens, rank_files, file_window, compress_log, classify_task, cost_report, workspace_info.
- Stdlib-only stdio MCP server; cross-platform.
- Optional call log at `economy.jsonl` with single-rotation at 25 MB and a permanent `economy.archive.jsonl` for rotated rows.
- `cost_report` skips the archive by default; pass `include_archive: true` for the deep historical view.
- Env vars: THRIFT_LOG_DIR, THRIFT_LOG_CALLS, THRIFT_LOG_ARCHIVE, THRIFT_WORKSPACE_ROOT, THRIFT_ALLOW_EXTERNAL_ROOTS, THRIFT_DEFAULT_PROFILE, THRIFT_SESSION_HOURS, THRIFT_WORKSPACE_TTL_SECONDS, THRIFT_MAX_FILES_SCANNED, THRIFT_MAX_TOTAL_BYTES, THRIFT_MAX_FILE_BYTES.
