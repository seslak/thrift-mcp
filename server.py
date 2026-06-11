#!/usr/bin/env python3
"""Thrift: dependency-free local MCP spend discipline server.

Transport: newline-delimited JSON-RPC on stdin/stdout.
Storage: SQLite economy telemetry store by default, with optional JSONL compatibility.

Environment variables:
- THRIFT_STORE: sqlite|jsonl backend selection. Defaults to sqlite.
- THRIFT_STATE_DIR: state directory. Defaults to <workspace>/state/thrift.
- THRIFT_SQLITE_FILE: sqlite file path. Defaults to <state_dir>/thrift.sqlite.
- THRIFT_JSONL_MIRROR: set to 1 to mirror sqlite writes to economy.jsonl. Defaults to 0.
- THRIFT_LOG_DIR: directory for legacy economy.jsonl compatibility files. Defaults to THRIFT_STATE_DIR.
- THRIFT_LOG_CALLS: set to 0 to disable jsonl writes in jsonl mode. Defaults to 1.
- THRIFT_LOG_ARCHIVE: set to 0 to disable economy.archive.jsonl. Defaults to 1.
- THRIFT_WORKSPACE_ROOT: root for rank_files, file_window, workspace_info. Defaults to cwd.
- THRIFT_ALLOW_EXTERNAL_ROOTS: set to 1, true, or yes to allow root arguments outside
  THRIFT_WORKSPACE_ROOT. Defaults to disabled.
- THRIFT_DEFAULT_PROFILE: balanced, claude, gpt, or code. Defaults to balanced.
- THRIFT_SESSION_ID: optional explicit session stamp for thrift telemetry rows.
- AGENT_SUITE_SESSION_ID: suite-level session stamp used when THRIFT_SESSION_ID is unset.
- THRIFT_SESSION_HOURS: sliding window for cost_report(since=session). Defaults to 4.
- THRIFT_WORKSPACE_TTL_SECONDS: workspace_info cache TTL. Defaults to 30.
- THRIFT_MAX_FILES_SCANNED: max files scanned by rank_files/workspace_info. Defaults to 5000.
- THRIFT_MAX_TOTAL_BYTES: max total bytes scanned or read. Defaults to 52428800.
- THRIFT_MAX_FILE_BYTES: max single file bytes read for text inspection. Defaults to 1048576.
- THRIFT_MCP_PROFILE: ignored legacy compatibility variable; Thrift now exposes one gateway tool.
- THRIFT_RETENTION_DAYS: optional prune horizon for maintenance reporting.
- THRIFT_MAX_EVENTS: optional max event cap for maintenance reporting.
- AGENT_SALIENCE_HOME: optional path to local agent-salience checkout for diagnostics when not installed.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import math
import os
import fnmatch
import re
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from salience_loader import load_optional_agent_salience


PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = {"2025-06-18", "2025-03-26", "2024-11-05"}
SERVER_NAME = "thrift"
SERVER_TITLE = "Thrift Spend Discipline"
SERVER_VERSION = "0.8.2"

PROFILES = {
    "balanced": 3.7,
    "claude": 3.5,
    "gpt": 4.0,
    "code": 3.0,
}
ECONOMY_LOG_MAX_BYTES = 25 * 1024 * 1024
SQLITE_SCHEMA_VERSION = "1"
SQLITE_BOOTSTRAP_CACHE: set[str] = set()
_SQLITE_SCHEMA_READY: set[str] = set()
TOKEN_RE = re.compile(r"[A-Za-z0-9_./:-]+")
CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|[0-9]+")
WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
TIMESTAMP_PREFIX_RE = re.compile(r"^\[\d{4}-\d{2}-\d{2}T?\d{2}:\d{2}:\d{2}.*?\]\s*")
TEST_FAIL_RE = re.compile(r"\b(?:FAIL(?:ED|URE)?|ERROR(?:S)?)\b")
TEST_PASS_RE = re.compile(r"\b(?:PASS(?:ED)?|OK|XPASS)\b")
TEST_SUMMARY_RE = re.compile(r"^(?:=+ .* =+|-+ .* -+|\d+ (?:passed|failed|errors?).*)$")

RANK_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".go",
    ".rs",
    ".java",
    ".cs",
    ".php",
    ".rb",
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".h",
    ".hh",
    ".hpp",
    ".kt",
    ".kts",
    ".swift",
    ".scala",
    ".clj",
    ".cljs",
    ".ex",
    ".exs",
    ".lua",
    ".sh",
    ".bash",
    ".zsh",
    ".sql",
    ".sas",
    ".md",
    ".rst",
    ".txt",
    ".adoc",
    ".json",
    ".yml",
    ".yaml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
}
SKIP_DIRS = {
    "node_modules",
    ".git",
    "__pycache__",
    "dist",
    "build",
    ".venv",
    "venv",
    "target",
    ".next",
    ".cache",
}
LANGUAGE_MAP = {
    "Python": {".py"},
    "JavaScript": {".js", ".jsx", ".mjs", ".cjs"},
    "TypeScript": {".ts", ".tsx"},
    "Go": {".go"},
    "Rust": {".rs"},
    "Java": {".java"},
    "C#": {".cs"},
    "PHP": {".php"},
    "Ruby": {".rb"},
    "C/C++": {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp"},
    "Kotlin": {".kt", ".kts"},
    "Swift": {".swift"},
    "Scala": {".scala"},
    "Shell": {".sh", ".bash", ".zsh"},
    "SQL": {".sql"},
    "SAS": {".sas"},
    "Markdown": {".md", ".rst", ".adoc"},
    "Config": {".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf"},
}
LOW_KEYWORDS = {
    "rename",
    "format",
    "lint",
    "typo",
    "indent",
    "whitespace",
    "sort",
    "alphabetize",
    "capitalize",
    "prettify",
    "reformat",
    "reflow",
}
MID_KEYWORDS = {
    "refactor",
    "extract",
    "inline",
    "move",
    "restructure",
    "consolidate",
    "deduplicate",
    "parameterize",
    "split",
    "merge",
    "reorganize",
}
HIGH_KEYWORDS = {
    "design",
    "architect",
    "architecture",
    "rewrite",
    "redesign",
    "propose",
    "evaluate",
    "analyze",
    "analysis",
    "plan",
    "planning",
    "security",
    "audit",
    "migrate",
    "migration",
}
SCALE_HINTS = {
    "across",
    "everywhere",
    "entire",
    "all",
    "whole",
    "throughout",
    "codebase",
    "repository",
    "project-wide",
}

_SHOULD_EXIT = False
_WORKSPACE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_FILE_WINDOW_COUNTS: dict[str, tuple[int, float]] = {}
_FILE_WINDOW_HISTORY: list[dict[str, Any]] = []
_FILE_WINDOW_HISTORY_LIMIT = 2000
_FILE_WINDOW_REPEAT_THRESHOLD = 5
_FILE_WINDOW_COUNT_LIMIT = 5000
_AUTO_SESSION_ID = "sess_" + uuid.uuid4().hex[:12]
_GITIGNORE_CACHE: dict[str, tuple[tuple[float, int], "GitignoreMatcher"]] = {}
DEFAULT_LINE_WARNING = "line or symbol was not provided; defaulted to line 1"
REPEATED_FILE_WINDOW_WARNING = (
    "Repeated file_window calls for this file; consider rank_files, workspace_info, "
    "symbol search, or a larger targeted window."
)
SALIENCE_UNAVAILABLE_MESSAGE = (
    "Configure AGENT_SALIENCE_HOME or install agent-salience to use salience diagnostics."
)
_NULLABLE_NOTE = "Optional; omit this field instead of sending null."
SUPPORTED_SCHEMA_KEYS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "description",
}
FORBIDDEN_SCHEMA_KEYS = {
    "minimum",
    "maximum",
    "default",
    "minItems",
    "maxItems",
    "minLength",
    "maxLength",
    "pattern",
    "anyOf",
    "oneOf",
    "allOf",
    "not",
    "const",
    "format",
    "examples",
    "nullable",
    "$ref",
    "$schema",
}
CORE_TOOL_NAMES = (
    "workspace_info",
    "find_files",
    "grep_text",
    "rank_files",
    "file_window",
    "compress_log",
    "count_tokens",
)

DEFINITION_TEMPLATES: dict[str, list[str]] = {
    ".py": [r"^\s*(?:async\s+)?def\s+{s}\s*\(", r"^\s*class\s+{s}\b"],
    ".js": [r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*{s}\s*\(", r"^\s*(?:export\s+)?(?:const|let|var)\s+{s}\s*=", r"^\s*class\s+{s}\b"],
    ".jsx": [r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*{s}\s*\(", r"^\s*(?:export\s+)?(?:const|let|var)\s+{s}\s*=", r"^\s*class\s+{s}\b"],
    ".mjs": [r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*{s}\s*\(", r"^\s*(?:export\s+)?(?:const|let|var)\s+{s}\s*=", r"^\s*class\s+{s}\b"],
    ".cjs": [r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*{s}\s*\(", r"^\s*(?:export\s+)?(?:const|let|var)\s+{s}\s*=", r"^\s*class\s+{s}\b"],
    ".ts": [r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*{s}\s*\(", r"^\s*(?:export\s+)?(?:const|let|var)\s+{s}\s*=", r"^\s*class\s+{s}\b", r"^\s*(?:export\s+)?interface\s+{s}\b", r"^\s*(?:export\s+)?type\s+{s}\b"],
    ".tsx": [r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*{s}\s*\(", r"^\s*(?:export\s+)?(?:const|let|var)\s+{s}\s*=", r"^\s*class\s+{s}\b", r"^\s*(?:export\s+)?interface\s+{s}\b", r"^\s*(?:export\s+)?type\s+{s}\b"],
    ".go": [r"^\s*func\s+(?:\([^)]*\)\s*)?{s}\s*\(", r"^\s*type\s+{s}\b"],
    ".rs": [r"^\s*(?:pub\s+)?fn\s+{s}\b", r"^\s*(?:pub\s+)?(?:struct|enum|trait)\s+{s}\b"],
    ".java": [r"^\s*(?:[\w<>\[\],\s]+\s+)?{s}\s*\(", r"^\s*(?:public\s+|private\s+|internal\s+)?(?:class|interface|record|enum)\s+{s}\b"],
    ".cs": [r"^\s*(?:[\w<>\[\],\s]+\s+)?{s}\s*\(", r"^\s*(?:public\s+|private\s+|internal\s+)?(?:class|interface|record|enum)\s+{s}\b"],
    ".kt": [r"^\s*(?:[\w<>\[\],\s]+\s+)?{s}\s*\(", r"^\s*(?:public\s+|private\s+|internal\s+)?(?:class|interface|record|enum)\s+{s}\b"],
}


def thrift_store() -> str:
    value = str(os.environ.get("THRIFT_STORE", "sqlite")).strip().lower()
    return value if value in {"sqlite", "jsonl"} else "sqlite"


def thrift_state_dir() -> Path:
    configured = os.environ.get("THRIFT_STATE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    return workspace_root() / "state" / "thrift"


def thrift_sqlite_path() -> Path:
    configured = os.environ.get("THRIFT_SQLITE_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    return thrift_state_dir() / "thrift.sqlite"


def thrift_jsonl_mirror_enabled() -> bool:
    return os.environ.get("THRIFT_JSONL_MIRROR", "0").strip() in {"1", "true", "yes", "on"}


def log_dir() -> Path:
    configured = os.environ.get("THRIFT_LOG_DIR", "").strip()
    return Path(configured).expanduser() if configured else thrift_state_dir()


def workspace_root() -> Path:
    configured = os.environ.get("THRIFT_WORKSPACE_ROOT", "").strip()
    return Path(configured).expanduser() if configured else Path.cwd()


def external_roots_allowed() -> bool:
    return os.environ.get("THRIFT_ALLOW_EXTERNAL_ROOTS", "").strip().lower() in {"1", "true", "yes"}


def log_calls_enabled() -> bool:
    # In sqlite mode, telemetry stays active even if legacy JSONL logging is disabled.
    if thrift_store() == "sqlite":
        return True
    return os.environ.get("THRIFT_LOG_CALLS", "1").strip() != "0"


def log_archive_enabled() -> bool:
    return os.environ.get("THRIFT_LOG_ARCHIVE", "1").strip() != "0"


def workspace_ttl_seconds() -> float:
    raw = os.environ.get("THRIFT_WORKSPACE_TTL_SECONDS", "30").strip() or "30"
    try:
        value = float(raw)
    except ValueError:
        return 30.0
    return value if value >= 0.0 else 30.0


def session_hours() -> float:
    raw = os.environ.get("THRIFT_SESSION_HOURS", "4").strip() or "4"
    try:
        value = float(raw)
    except ValueError:
        return 4.0
    return value if value >= 0.0 else 4.0


def positive_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default)).strip() or str(default)
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(1, value)


def max_files_scanned() -> int:
    return positive_int_env("THRIFT_MAX_FILES_SCANNED", 5000)


def max_total_bytes() -> int:
    return positive_int_env("THRIFT_MAX_TOTAL_BYTES", 50 * 1024 * 1024)


def max_file_bytes() -> int:
    return positive_int_env("THRIFT_MAX_FILE_BYTES", 1024 * 1024)


def file_window_decay_seconds() -> float:
    raw = os.environ.get("THRIFT_FILE_WINDOW_DECAY_SECONDS", "1800").strip() or "1800"
    try:
        value = float(raw)
    except ValueError:
        return 1800.0
    return value if value >= 0.0 else 1800.0


def respect_gitignore() -> bool:
    return os.environ.get("THRIFT_RESPECT_GITIGNORE", "1").strip().lower() not in {"0", "false", "no", "off"}


def thrift_file_index_enabled() -> bool:
    return os.environ.get("THRIFT_FILE_INDEX", "1").strip().lower() not in {"0", "false", "no", "off"}


def mcp_profile() -> str:
    """Legacy compatibility hook. Public MCP exposure is gateway-only."""
    return "gateway"


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def resolve_profile(raw: Any = None) -> str:
    profile = str(raw or os.environ.get("THRIFT_DEFAULT_PROFILE", "balanced")).strip().lower()
    return profile if profile in PROFILES else "balanced"


def estimate_tokens(text: str, profile: str = "balanced") -> int:
    if not text:
        return 0
    divisor = PROFILES.get(profile, PROFILES["balanced"])
    return math.ceil(len(text) / divisor)


def estimate_bytes(size_bytes: int, profile: str = "balanced") -> int:
    divisor = PROFILES.get(profile, PROFILES["balanced"])
    return math.ceil(max(0, size_bytes) / divisor)


def text_result(text: str, structured: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": False}
    if structured is not None:
        result["structuredContent"] = structured
    return result


def tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": f"Error: {message}"}], "isError": True}


def tool_structured_error(message: str, code: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    structured = {"error": code, "message": message}
    if details:
        structured["details"] = details
    return {
        "content": [{"type": "text", "text": f"Error: {message}"}],
        "isError": True,
        "structuredContent": structured,
    }


def salience_unavailable_result(reason: str | None = None) -> dict[str, Any]:
    structured = {
        "error": "agent_salience_unavailable",
        "message": SALIENCE_UNAVAILABLE_MESSAGE,
    }
    if reason:
        structured["reason"] = reason
    return {
        "content": [{"type": "text", "text": f"Error: {SALIENCE_UNAVAILABLE_MESSAGE}"}],
        "isError": True,
        "structuredContent": structured,
    }


def token_variants(token: str) -> set[str]:
    out: set[str] = set()
    raw = token.lower()
    if raw:
        out.add(raw)
    for piece in re.split(r"[._/:-]+", token):
        if not piece:
            continue
        out.add(piece.lower())
        for part in CAMEL_RE.findall(piece):
            if part:
                out.add(part.lower())
    return {item for item in out if item}


def tokenize(text: str) -> set[str]:
    tokens: set[str] = set()
    for match in TOKEN_RE.finditer(text):
        tokens.update(token_variants(match.group(0)))
    return tokens


def simple_words(text: str) -> set[str]:
    return {match.group(0).lower() for match in re.finditer(r"[A-Za-z][A-Za-z0-9_-]*", text)}


def should_skip_dir(dirname: str, include_hidden: bool = False) -> bool:
    if dirname in SKIP_DIRS or dirname == ".git":
        return True
    if include_hidden:
        return False
    return dirname.startswith(".")


def resolve_root(raw: Any = None) -> Path | str:
    base = workspace_root().resolve()
    if raw:
        path = Path(str(raw)).expanduser()
        candidate = path if path.is_absolute() else base / path
    else:
        candidate = base
    resolved = candidate.resolve()
    if not external_roots_allowed():
        try:
            resolved.relative_to(base)
        except ValueError:
            return "root escapes workspace root"
    return resolved


def resolve_output_path(raw: str) -> Path | str:
    base = workspace_root().resolve()
    candidate = Path(str(raw)).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    resolved = candidate.resolve()
    if not external_roots_allowed():
        try:
            resolved.relative_to(base)
        except ValueError:
            return "output_path escapes workspace root"
    return resolved


def file_inside_root(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError):
        return False
    return True


def safe_relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def resolve_workspace_file(raw_path: str) -> tuple[Path, Path] | str:
    root = workspace_root().resolve()
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return "path escapes workspace root"
    return root, resolved


def _parent_prefixes(rel_path: str) -> list[str]:
    parts = [part for part in rel_path.split("/") if part]
    prefixes: list[str] = []
    for index in range(1, len(parts)):
        prefixes.append("/".join(parts[:index]))
    return prefixes


def _gitignore_pattern_to_regex(pattern: str) -> str:
    anchored = pattern.startswith("/")
    raw = pattern[1:] if anchored else pattern
    if raw.endswith("/"):
        raw = raw[:-1]
    regex_parts: list[str] = []
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == "*":
            if index + 1 < len(raw) and raw[index + 1] == "*":
                index += 2
                if index < len(raw) and raw[index] == "/":
                    regex_parts.append("(?:.*/)?")
                    index += 1
                else:
                    regex_parts.append(".*")
                continue
            regex_parts.append("[^/]*")
        elif char == "?":
            regex_parts.append("[^/]")
        elif char == "[":
            close = raw.find("]", index + 1)
            if close > index + 1:
                regex_parts.append(raw[index : close + 1])
                index = close
            else:
                regex_parts.append(r"\[")
        else:
            regex_parts.append(re.escape(char))
        index += 1
    body = "".join(regex_parts)
    has_slash = "/" in raw
    if anchored:
        return "^" + body + "$"
    if not has_slash:
        return r"^(?:.*/)?" + body + "$"
    return r"^(?:.*/)?" + body + "$"


class GitignoreMatcher:
    def __init__(self, root: Path) -> None:
        self.rules: list[tuple[re.Pattern[str], bool, bool]] = []
        gitignore = root / ".gitignore"
        if not gitignore.exists():
            return
        try:
            lines = gitignore.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            return
        for line in lines:
            stripped = line.rstrip()
            if not stripped or stripped.lstrip().startswith("#"):
                continue
            negated = stripped.startswith("!")
            if negated:
                stripped = stripped[1:]
            dir_only = stripped.endswith("/")
            regex = re.compile(_gitignore_pattern_to_regex(stripped))
            self.rules.append((regex, negated, dir_only))

    def is_ignored(self, rel_path: str, is_dir: bool) -> bool:
        ignored = False
        for regex, negated, dir_only in self.rules:
            matched = False
            if dir_only and not is_dir:
                matched = any(regex.fullmatch(prefix) for prefix in _parent_prefixes(rel_path))
            elif regex.fullmatch(rel_path):
                matched = True
            if matched:
                ignored = not negated
        return ignored


def _gitignore_matcher(root: Path) -> GitignoreMatcher | None:
    if not respect_gitignore():
        return None
    gitignore = root / ".gitignore"
    if not gitignore.exists():
        return None
    try:
        stat = gitignore.stat()
        signature = (stat.st_mtime, int(stat.st_size))
    except OSError:
        return None
    key = str(root.resolve())
    cached = _GITIGNORE_CACHE.get(key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    matcher = GitignoreMatcher(root)
    _GITIGNORE_CACHE[key] = (signature, matcher)
    return matcher


def parse_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)] if str(value).strip() else []


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def parse_positive_int(value: Any, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    if value is None:
        result = default
    else:
        try:
            result = int(value)
        except (TypeError, ValueError):
            result = default
    if result < minimum:
        result = minimum
    if maximum is not None and result > maximum:
        result = maximum
    return result


def _append_description_note(schema: dict[str, Any], note: str) -> None:
    existing = str(schema.get("description", "")).strip()
    if note in existing:
        return
    if existing:
        schema["description"] = f"{existing} {note}"
    else:
        schema["description"] = note


def _coerce_copilot_type(value: Any) -> Any:
    if not isinstance(value, list):
        return value
    non_null = [item for item in value if item != "null"]
    if len(non_null) == 1:
        return non_null[0]
    if len(non_null) > 1:
        # Copilot client can reject multi-type arrays; choose string as the safest fallback.
        return "string"
    return "string"


def make_copilot_safe_schema(schema: object) -> object:
    """Return a sanitized inputSchema using a conservative Copilot-safe subset."""

    def _sanitize(value: object, *, in_schema: bool, parent_key: str | None = None) -> object:
        if isinstance(value, dict):
            if not in_schema:
                return {
                    key: _sanitize(item, in_schema=True, parent_key=key)
                    for key, item in value.items()
                    if isinstance(key, str)
                }

            out: dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    continue
                if key in FORBIDDEN_SCHEMA_KEYS:
                    continue
                if key not in SUPPORTED_SCHEMA_KEYS:
                    continue
                if key == "properties" and isinstance(item, dict):
                    out[key] = {
                        str(prop_name): _sanitize(prop_schema, in_schema=True, parent_key="properties")
                        for prop_name, prop_schema in item.items()
                    }
                    continue
                if key == "type":
                    out[key] = _coerce_copilot_type(item)
                    if isinstance(item, list) and "null" in item:
                        _append_description_note(out, _NULLABLE_NOTE)
                    continue
                if key == "enum" and isinstance(item, list):
                    out[key] = [entry for entry in item if entry is not None]
                    if len(out[key]) != len(item):
                        _append_description_note(out, _NULLABLE_NOTE)
                    continue
                if key == "required" and isinstance(item, list):
                    out[key] = [str(entry) for entry in item if str(entry).strip()]
                    continue
                if key == "items":
                    out[key] = _sanitize(item, in_schema=True, parent_key="items")
                    continue
                out[key] = _sanitize(item, in_schema=True, parent_key=key)
            return out
        if isinstance(value, list):
            if parent_key == "required":
                return [str(entry) for entry in value if str(entry).strip()]
            if parent_key == "enum":
                return [entry for entry in value if entry is not None]
            return [_sanitize(item, in_schema=False, parent_key=parent_key) for item in value]
        return value

    sanitized = _sanitize(schema, in_schema=True)
    return sanitized if isinstance(sanitized, dict) else {}


def _simplify_copilot_nullable_schema(schema: Any) -> Any:
    if isinstance(schema, dict):
        out: dict[str, Any] = {key: _simplify_copilot_nullable_schema(value) for key, value in schema.items()}
        schema_type = out.get("type")
        if isinstance(schema_type, list):
            non_null = [item for item in schema_type if item != "null"]
            if non_null:
                out["type"] = non_null[0]
                _append_description_note(out, _NULLABLE_NOTE)
            elif schema_type:
                out["type"] = schema_type[0]
        enum_values = out.get("enum")
        if isinstance(enum_values, list) and any(item is None for item in enum_values):
            out["enum"] = [item for item in enum_values if item is not None]
            _append_description_note(out, _NULLABLE_NOTE)
        return out
    if isinstance(schema, list):
        return [_simplify_copilot_nullable_schema(item) for item in schema]
    return schema


def copilot_safe_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    stripped = make_copilot_safe_schema(schema)
    simplified = _simplify_copilot_nullable_schema(stripped)
    return simplified if isinstance(simplified, dict) else {}


def is_binary_file(path: Path, sample_size: int = 4096) -> bool:
    try:
        with path.open("rb") as handle:
            chunk = handle.read(sample_size)
    except OSError:
        return False
    return b"\0" in chunk


def path_matches_globs(rel_path: str, patterns: list[str]) -> bool:
    if not patterns:
        return False
    for pattern in patterns:
        if fnmatch.fnmatchcase(rel_path, pattern):
            return True
    return False


def line_match_position(
    line: str,
    query: str,
    *,
    regex_mode: bool,
    case_sensitive: bool,
    compiled: re.Pattern[str] | None = None,
) -> int | None:
    if regex_mode:
        if compiled is None:
            return None
        match = compiled.search(line)
        return (match.start() + 1) if match else None
    if case_sensitive:
        index = line.find(query)
    else:
        index = line.lower().find(query.lower())
    return (index + 1) if index >= 0 else None


def find_files(args: dict[str, Any]) -> dict[str, Any]:
    pattern = str(args.get("pattern", "")).strip()
    if not pattern:
        return tool_error("pattern is required")

    resolved_root = resolve_root(args.get("root"))
    if isinstance(resolved_root, str):
        return tool_error(resolved_root)
    root = resolved_root

    regex_mode = parse_bool(args.get("regex"), False)
    case_sensitive = parse_bool(args.get("case_sensitive"), False)
    include_dirs = parse_bool(args.get("include_dirs"), False)
    include_hidden = parse_bool(args.get("include_hidden"), False)
    max_results = parse_positive_int(args.get("max_results"), 50, minimum=1, maximum=1000)

    compiled: re.Pattern[str] | None = None
    if regex_mode:
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            compiled = re.compile(pattern, flags)
        except re.error as exc:
            return tool_structured_error(
                f"invalid regex pattern: {exc}",
                "invalid_regex",
                {"pattern": pattern},
            )

    matches: list[str] = []
    warnings: list[str] = []
    limit_reached = False
    scanned_count = 0
    gitignored_skipped = 0
    symlink_skipped = 0
    matcher = _gitignore_matcher(root)

    if root.exists():
        for dirpath, dirnames, filenames in os.walk(root):
            current = Path(dirpath)
            kept_dirs: list[str] = []
            for dirname in sorted(dirnames):
                if should_skip_dir(dirname, include_hidden=include_hidden):
                    continue
                candidate_path = current / dirname
                rel_dir = safe_relative(candidate_path, root)
                if matcher is not None and matcher.is_ignored(rel_dir, True):
                    gitignored_skipped += 1
                    continue
                if not file_inside_root(candidate_path, root):
                    symlink_skipped += 1
                    continue
                kept_dirs.append(dirname)
            dirnames[:] = kept_dirs
            if include_dirs:
                for dirname in list(dirnames):
                    candidate = safe_relative(current / dirname, root)
                    scanned_count += 1
                    if regex_mode:
                        assert compiled is not None
                        matched = bool(compiled.search(candidate))
                    else:
                        haystack = candidate if case_sensitive else candidate.lower()
                        needle = pattern if case_sensitive else pattern.lower()
                        if any(char in pattern for char in "*?[]"):
                            candidate_for_glob = candidate if case_sensitive else candidate.lower()
                            needle_for_glob = pattern if case_sensitive else pattern.lower()
                            matched = fnmatch.fnmatchcase(candidate_for_glob, needle_for_glob)
                        else:
                            matched = needle in haystack
                    if matched:
                        matches.append(candidate)
                        if len(matches) >= max_results:
                            limit_reached = True
                            warnings.append(f"max results reached ({max_results})")
                            break
                if limit_reached:
                    break

            for filename in sorted(filenames):
                if filename.startswith(".") and not include_hidden:
                    continue
                path = current / filename
                candidate = safe_relative(path, root)
                if matcher is not None and matcher.is_ignored(candidate, False):
                    gitignored_skipped += 1
                    continue
                if not file_inside_root(path, root):
                    symlink_skipped += 1
                    continue
                scanned_count += 1
                if regex_mode:
                    assert compiled is not None
                    matched = bool(compiled.search(candidate))
                else:
                    haystack = candidate if case_sensitive else candidate.lower()
                    needle = pattern if case_sensitive else pattern.lower()
                    if any(char in pattern for char in "*?[]"):
                        candidate_for_glob = candidate if case_sensitive else candidate.lower()
                        needle_for_glob = pattern if case_sensitive else pattern.lower()
                        matched = fnmatch.fnmatchcase(candidate_for_glob, needle_for_glob)
                    else:
                        matched = needle in haystack
                if matched:
                    matches.append(candidate)
                    if len(matches) >= max_results:
                        limit_reached = True
                        warnings.append(f"max results reached ({max_results})")
                        break
            if limit_reached:
                break
    if gitignored_skipped and matcher is not None:
        warnings.append(f"gitignored entries skipped: {gitignored_skipped}")
    if symlink_skipped:
        warnings.append(f"skipped symlink escapes: {symlink_skipped}")

    matches.sort()
    structured = {
        "pattern": pattern,
        "root": safe_relative(root, workspace_root().resolve()),
        "matches": matches,
        "results_count": len(matches),
        "limit_reached": limit_reached,
        "warnings": warnings,
        "scanned_count": scanned_count,
        "est_tokens": max(1, estimate_tokens("\n".join(matches), resolve_profile(None))),
    }
    lines = [
        f"find_files pattern: {pattern}",
        f"Matches: {len(matches)}",
        f"Scanned entries: {scanned_count}",
    ]
    if warnings:
        lines.append("Warnings: " + "; ".join(warnings))
    return text_result("\n".join(lines), structured)


def grep_text(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query", "")).strip()
    if not query:
        return tool_error("query is required")

    resolved_root = resolve_root(args.get("root"))
    if isinstance(resolved_root, str):
        return tool_error(resolved_root)
    root = resolved_root

    include_globs = parse_str_list(args.get("include_globs"))
    exclude_globs = parse_str_list(args.get("exclude_globs"))
    case_sensitive = parse_bool(args.get("case_sensitive"), False)
    regex_mode = parse_bool(args.get("regex"), False)
    include_hidden = parse_bool(args.get("include_hidden"), False)
    max_files = parse_positive_int(args.get("max_files"), max_files_scanned(), minimum=1, maximum=100000)
    max_matches = parse_positive_int(args.get("max_matches"), 50, minimum=1, maximum=5000)
    context_lines = parse_positive_int(args.get("context_lines"), 0, minimum=0, maximum=5)
    max_file_size = parse_positive_int(args.get("max_file_bytes"), max_file_bytes(), minimum=1, maximum=20 * 1024 * 1024)

    compiled: re.Pattern[str] | None = None
    if regex_mode:
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            compiled = re.compile(query, flags)
        except re.error as exc:
            return tool_structured_error(
                f"invalid regex pattern: {exc}",
                "invalid_regex",
                {"query": query},
            )

    matches: list[dict[str, Any]] = []
    warnings: list[str] = []
    files_scanned = 0
    files_skipped = 0
    limit_reached = False
    binary_skipped = 0
    oversized_skipped = 0
    filtered_skipped = 0
    symlink_skipped = 0
    gitignored_skipped = 0
    matcher = _gitignore_matcher(root)

    if root.exists():
        for dirpath, dirnames, filenames in os.walk(root):
            current = Path(dirpath)
            kept_dirs: list[str] = []
            for dirname in sorted(dirnames):
                if should_skip_dir(dirname, include_hidden=include_hidden):
                    continue
                candidate_path = current / dirname
                rel_dir = safe_relative(candidate_path, root)
                if matcher is not None and matcher.is_ignored(rel_dir, True):
                    gitignored_skipped += 1
                    continue
                if not file_inside_root(candidate_path, root):
                    symlink_skipped += 1
                    continue
                kept_dirs.append(dirname)
            dirnames[:] = kept_dirs
            for filename in sorted(filenames):
                if filename.startswith(".") and not include_hidden:
                    continue
                path = current / filename
                rel = safe_relative(path, root)
                if matcher is not None and matcher.is_ignored(rel, False):
                    gitignored_skipped += 1
                    continue
                if include_globs and not path_matches_globs(rel, include_globs):
                    filtered_skipped += 1
                    continue
                if exclude_globs and path_matches_globs(rel, exclude_globs):
                    filtered_skipped += 1
                    continue
                if not file_inside_root(path, root):
                    files_skipped += 1
                    symlink_skipped += 1
                    continue
                if files_scanned >= max_files:
                    limit_reached = True
                    warnings.append(f"max files limit reached ({max_files})")
                    break
                try:
                    size = path.stat().st_size
                except OSError:
                    files_skipped += 1
                    continue
                if size > max_file_size:
                    files_skipped += 1
                    oversized_skipped += 1
                    continue
                if is_binary_file(path):
                    files_skipped += 1
                    binary_skipped += 1
                    continue

                try:
                    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    files_skipped += 1
                    continue
                files_scanned += 1
                for idx, line in enumerate(lines, start=1):
                    search_line = line[:20000] if regex_mode else line
                    column = line_match_position(
                        search_line,
                        query,
                        regex_mode=regex_mode,
                        case_sensitive=case_sensitive,
                        compiled=compiled,
                    )
                    if column is None:
                        continue
                    line_was_truncated = len(line) > 20000
                    before: list[str] = []
                    after: list[str] = []
                    if context_lines > 0:
                        before_start = max(0, idx - 1 - context_lines)
                        before = lines[before_start : idx - 1]
                        after_end = min(len(lines), idx + context_lines)
                        after = lines[idx:after_end]
                    matches.append(
                        {
                            "file": rel,
                            "line": idx,
                            "column": column,
                            "text": line[:2000],
                            "before": before,
                            "after": after,
                            "text_truncated": line_was_truncated,
                        }
                    )
                    if len(matches) >= max_matches:
                        limit_reached = True
                        warnings.append(f"max matches limit reached ({max_matches})")
                        break
                if limit_reached and len(matches) >= max_matches:
                    break
            if limit_reached:
                break

    if oversized_skipped:
        warnings.append(f"skipped oversized files: {oversized_skipped}")
    if binary_skipped:
        warnings.append(f"skipped binary files: {binary_skipped}")
    if filtered_skipped:
        warnings.append(f"filtered by include/exclude globs: {filtered_skipped}")
    if symlink_skipped:
        warnings.append(f"skipped symlink escapes: {symlink_skipped}")
    if gitignored_skipped and matcher is not None:
        warnings.append(f"gitignored entries skipped: {gitignored_skipped}")

    matches.sort(key=lambda item: (str(item["file"]), int(item["line"])))
    profile = resolve_profile(None)
    est_text = "\n".join(
        [
            f"{item['file']}:{item['line']}:{item['column']} {item['text']}"
            + ("\n" + "\n".join(item["before"] + item["after"]) if context_lines > 0 else "")
            for item in matches
        ]
    )
    structured = {
        "query": query,
        "root": safe_relative(root, workspace_root().resolve()),
        "matches": matches,
        "files_scanned": files_scanned,
        "files_skipped": files_skipped,
        "matches_count": len(matches),
        "limit_reached": limit_reached,
        "warnings": warnings,
        "est_tokens": estimate_tokens(est_text, profile),
    }
    lines = [
        f"grep_text query: {query}",
        f"Matches: {len(matches)}",
        f"Files scanned: {files_scanned}",
        f"Files skipped: {files_skipped}",
    ]
    if warnings:
        lines.append("Warnings: " + "; ".join(warnings))
    return text_result("\n".join(lines), structured)


def iter_workspace_files(root: Path, extensions: set[str] | None = None, *, include_hidden: bool = False) -> tuple[list[Path], dict[str, Any]]:
    files: list[Path] = []
    warnings: list[str] = []
    skipped_files = 0
    scanned_bytes = 0
    oversized_skipped = 0
    symlink_skipped = 0
    gitignored_skipped = 0
    max_files = max_files_scanned()
    max_total = max_total_bytes()
    max_single = max_file_bytes()
    matcher = _gitignore_matcher(root)
    if not root.exists():
        return files, {"warnings": warnings, "skipped_files": skipped_files, "scanned_bytes": scanned_bytes}
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if should_skip_dir(dirname, include_hidden=include_hidden):
                continue
            candidate_path = current / dirname
            rel_dir = safe_relative(candidate_path, root)
            if matcher is not None and matcher.is_ignored(rel_dir, True):
                gitignored_skipped += 1
                continue
            if not file_inside_root(candidate_path, root):
                skipped_files += 1
                symlink_skipped += 1
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in sorted(filenames):
            if filename.startswith(".") and not include_hidden:
                continue
            path = current / filename
            rel = safe_relative(path, root)
            if matcher is not None and matcher.is_ignored(rel, False):
                gitignored_skipped += 1
                continue
            if extensions is not None and path.suffix.lower() not in extensions:
                continue
            if not file_inside_root(path, root):
                skipped_files += 1
                symlink_skipped += 1
                continue
            if len(files) >= max_files:
                warnings.append(f"max files scanned reached ({max_files})")
                return files, {
                    "warnings": warnings,
                    "skipped_files": skipped_files,
                    "scanned_bytes": scanned_bytes,
                }
            try:
                size = path.stat().st_size
            except OSError:
                skipped_files += 1
                continue
            if size > max_single:
                skipped_files += 1
                oversized_skipped += 1
                continue
            if scanned_bytes + size > max_total:
                skipped_files += 1
                warnings.append(f"max total bytes reached ({max_total})")
                return files, {
                    "warnings": warnings,
                    "skipped_files": skipped_files,
                    "scanned_bytes": scanned_bytes,
                }
            scanned_bytes += size
            files.append(path)
    if oversized_skipped:
        warnings.append(f"skipped oversized files: {oversized_skipped}")
    if symlink_skipped:
        warnings.append(f"skipped symlink escapes: {symlink_skipped}")
    if gitignored_skipped and matcher is not None:
        warnings.append(f"gitignored entries skipped: {gitignored_skipped}")
    return files, {"warnings": warnings, "skipped_files": skipped_files, "scanned_bytes": scanned_bytes}


def economy_log_path() -> Path:
    return log_dir() / "economy.jsonl"


def economy_archive_path() -> Path:
    return log_dir() / "economy.archive.jsonl"


def economy_rotated_path() -> Path:
    return log_dir() / "economy.1.jsonl"


def thrift_exports_dir() -> Path:
    path = thrift_state_dir() / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def thrift_export_jsonl_path() -> Path:
    return thrift_exports_dir() / "economy.jsonl"


def thrift_export_summary_md_path() -> Path:
    return thrift_exports_dir() / "economy_summary.md"


def thrift_export_patterns_md_path() -> Path:
    return thrift_exports_dir() / "waste_patterns.md"


def thrift_mnemo_handoff_path() -> Path:
    return thrift_state_dir() / "mnemo_handoff.jsonl"


def _to_json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parse_json_text(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except Exception:
            return fallback
        return parsed
    return fallback


def _infer_target_from_args(args: dict[str, Any]) -> str:
    for key in ("target", "path", "query", "task", "pattern", "name", "symbol", "root"):
        value = args.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text[:240]
    if "files" in args and isinstance(args.get("files"), list):
        files = [str(item).strip() for item in args.get("files", []) if str(item).strip()]
        if files:
            return ", ".join(files[:3])[:240]
    if "text" in args and args.get("text") is not None:
        return str(args.get("text", "")).strip()[:120]
    return ""


def _infer_path_from_args(args: dict[str, Any]) -> str:
    value = args.get("path")
    if value is None:
        return ""
    text = str(value).strip()
    return text[:400] if text else ""


def _build_event_content_hash(event: dict[str, Any]) -> str:
    canonical = {
        "ts": str(event.get("ts", "")),
        "tool": str(event.get("tool", "")),
        "target": str(event.get("target", "")),
        "path": str(event.get("path", "")),
        "profile": str(event.get("profile", "")),
        "est_tokens": int(event.get("est_tokens", 0) or 0),
        "chars": int(event.get("chars", 0) or 0),
        "result_size": int(event.get("result_size", 0) or 0),
        "success": 1 if bool(event.get("success")) else 0,
        "error": str(event.get("error", "")),
        "args_json": str(event.get("args_json", "")),
    }
    return hashlib.sha1(_to_json_text(canonical).encode("utf-8")).hexdigest()


def _event_from_tool_call(
    tool: str,
    args: dict[str, Any],
    est_tokens: int,
    details: dict[str, Any] | None,
) -> dict[str, Any]:
    details_dict = details if isinstance(details, dict) else {}
    warnings = details_dict.get("warnings")
    if not isinstance(warnings, list):
        warnings = []
    success = not bool(details_dict.get("error"))
    error_text = str(details_dict.get("error", "")).strip()[:500]
    target = str(details_dict.get("target", "")).strip() or _infer_target_from_args(args)
    path_value = str(details_dict.get("path", "")).strip() or _infer_path_from_args(args)
    profile = str(details_dict.get("profile") or resolve_profile(args.get("profile"))).strip()
    chars = int(details_dict.get("chars", 0) or 0)
    result_size = int(details_dict.get("result_size", 0) or 0)
    cache_hit_raw = details_dict.get("cache_hit")
    cache_hit = 1 if bool(cache_hit_raw) else 0
    args_json = _to_json_text(log_args(args))
    details_json = _to_json_text(details_dict)
    event = {
        "ts": now_iso(),
        "run_id": str(args.get("run_id", "") or "").strip(),
        "session_id": str(
            args.get("session_id", "")
            or os.environ.get("THRIFT_SESSION_ID", "")
            or os.environ.get("AGENT_SUITE_SESSION_ID", "")
            or _AUTO_SESSION_ID
        ).strip(),
        "tool": str(tool).strip(),
        "target": target[:240],
        "path": path_value[:400],
        "args_json": args_json,
        "profile": profile[:40],
        "est_tokens": int(est_tokens or 0),
        "chars": chars,
        "result_size": result_size,
        "cache_hit": cache_hit,
        "success": 1 if success else 0,
        "error": error_text,
        "warnings_json": _to_json_text([str(item) for item in warnings]),
        "details_json": details_json,
    }
    event["content_hash"] = _build_event_content_hash(event)
    # High-frequency repeated calls can happen within a single second.
    # Keep ids unique independently of content_hash so repeated events are retained.
    event["id"] = "evt_" + uuid.uuid4().hex[:16]
    return event


def _legacy_row_to_event(row: dict[str, Any]) -> dict[str, Any]:
    details = row.get("details")
    details_dict = details if isinstance(details, dict) else {}
    args = row.get("args")
    args_dict = args if isinstance(args, dict) else {}
    warnings = details_dict.get("warnings")
    if not isinstance(warnings, list):
        warnings = []
    success = not bool(details_dict.get("error"))
    event = {
        "ts": str(row.get("ts", "") or now_iso()),
        "run_id": str(row.get("run_id", "") or ""),
        "session_id": str(row.get("session_id", "") or ""),
        "tool": str(row.get("tool", "") or "unknown"),
        "target": str(row.get("target", "") or _infer_target_from_args(args_dict)),
        "path": str(row.get("path", "") or _infer_path_from_args(args_dict)),
        "args_json": _to_json_text(log_args(args_dict)),
        "profile": str(row.get("profile", "") or details_dict.get("profile", "")),
        "est_tokens": int(row.get("est_tokens", 0) or 0),
        "chars": int(row.get("chars", 0) or details_dict.get("chars", 0) or 0),
        "result_size": int(row.get("result_size", 0) or details_dict.get("result_size", 0) or 0),
        "cache_hit": 1 if bool(row.get("cache_hit", details_dict.get("cache_hit", False))) else 0,
        "success": 1 if success else 0,
        "error": str(row.get("error", "") or details_dict.get("error", ""))[:500],
        "warnings_json": _to_json_text([str(item) for item in warnings]),
        "details_json": _to_json_text(details_dict if details_dict else {"legacy_row": row}),
    }
    event["content_hash"] = str(row.get("content_hash", "")).strip() or _build_event_content_hash(event)
    event_id = str(row.get("id", "")).strip()
    if event_id:
        event["id"] = event_id
    else:
        material = "{0}|{1}".format(event["content_hash"], event["ts"]).encode("utf-8")
        event["id"] = "evt_" + hashlib.sha1(material).hexdigest()[:16]
    return event


def _sqlite_connect() -> sqlite3.Connection:
    path = thrift_sqlite_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def _sqlite_session() -> Any:
    conn = _sqlite_connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _sqlite_set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def _sqlite_get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    value = row[0]
    return str(value) if value is not None else None


def _sqlite_ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS economy_events (
            id TEXT PRIMARY KEY,
            ts TEXT NOT NULL,
            run_id TEXT,
            session_id TEXT,
            tool TEXT NOT NULL,
            target TEXT,
            path TEXT,
            args_json TEXT,
            profile TEXT,
            est_tokens INTEGER,
            chars INTEGER,
            result_size INTEGER,
            cache_hit INTEGER,
            success INTEGER,
            error TEXT,
            warnings_json TEXT,
            details_json TEXT,
            content_hash TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS file_index (
            path TEXT PRIMARY KEY,
            root TEXT NOT NULL,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            tokens_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    for statement in (
        "CREATE INDEX IF NOT EXISTS idx_economy_events_ts ON economy_events(ts)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_run_id ON economy_events(run_id)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_session_id ON economy_events(session_id)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_tool ON economy_events(tool)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_target ON economy_events(target)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_path ON economy_events(path)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_est_tokens ON economy_events(est_tokens)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_success ON economy_events(success)",
        "CREATE INDEX IF NOT EXISTS idx_economy_events_content_hash ON economy_events(content_hash)",
        "CREATE INDEX IF NOT EXISTS idx_file_index_root ON file_index(root)",
    ):
        conn.execute(statement)
    _sqlite_set_meta(conn, "schema_version", SQLITE_SCHEMA_VERSION)
    if _sqlite_get_meta(conn, "created_at") is None:
        _sqlite_set_meta(conn, "created_at", now_iso())


def _sqlite_insert_event(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO economy_events(
            id, ts, run_id, session_id, tool, target, path, args_json, profile,
            est_tokens, chars, result_size, cache_hit, success, error, warnings_json,
            details_json, content_hash
        ) VALUES(
            :id, :ts, :run_id, :session_id, :tool, :target, :path, :args_json, :profile,
            :est_tokens, :chars, :result_size, :cache_hit, :success, :error, :warnings_json,
            :details_json, :content_hash
        )
        """,
        event,
    )


def _sqlite_ensure_schema_once(conn: sqlite3.Connection) -> None:
    key = str(thrift_sqlite_path().resolve())
    if key in _SQLITE_SCHEMA_READY:
        return
    _sqlite_ensure_schema(conn)
    _SQLITE_SCHEMA_READY.add(key)


def _sqlite_event_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM economy_events").fetchone()
    if row is None:
        return 0
    return int(row[0] or 0)


def _sqlite_import_legacy_jsonl_if_needed(conn: sqlite3.Connection) -> None:
    db_key = str(thrift_sqlite_path().resolve())
    if db_key in SQLITE_BOOTSTRAP_CACHE:
        return
    if _sqlite_event_count(conn) > 0:
        SQLITE_BOOTSTRAP_CACHE.add(db_key)
        return
    imported = 0
    for row in read_economy_rows_jsonl(include_archive=True):
        event = _legacy_row_to_event(row)
        _sqlite_insert_event(conn, event)
        imported += 1
    if imported:
        _sqlite_set_meta(conn, "last_import_at", now_iso())
    SQLITE_BOOTSTRAP_CACHE.add(db_key)


def truncate_arg(value: Any) -> Any:
    if isinstance(value, str) and len(value) > 200:
        return value[:200] + f"... [{len(value) - 200} more]"
    if isinstance(value, list):
        return [truncate_arg(item) for item in value]
    if isinstance(value, dict):
        return {str(key): truncate_arg(item) for key, item in value.items()}
    return value


def log_args(args: dict[str, Any]) -> dict[str, Any]:
    return {str(key): truncate_arg(value) for key, value in args.items()}


def _rotate_economy_log(path: Path) -> None:
    try:
        rotated = economy_rotated_path()
        if rotated.exists():
            if log_archive_enabled():
                archive = economy_archive_path()
                archive.parent.mkdir(parents=True, exist_ok=True)
                with rotated.open("r", encoding="utf-8") as src, archive.open("a", encoding="utf-8") as dst:
                    for line in src:
                        dst.write(line)
            rotated.unlink()
        os.replace(path, rotated)
    except Exception:
        pass


def append_economy_log(tool: str, args: dict[str, Any], est_tokens: int, details: dict[str, Any] | None = None) -> dict[str, Any] | None:
    event = _event_from_tool_call(tool, args, est_tokens, details)
    backend = thrift_store()
    if backend == "sqlite":
        persisted = False
        try:
            with _sqlite_session() as conn:
                _sqlite_ensure_schema_once(conn)
                _sqlite_import_legacy_jsonl_if_needed(conn)
                _sqlite_insert_event(conn, event)
                persisted = True
        except Exception:
            # Logging failures must not break tool responses.
            _SQLITE_SCHEMA_READY.discard(str(thrift_sqlite_path().resolve()))
            pass
        if not thrift_jsonl_mirror_enabled():
            return event if persisted else None
    if not log_calls_enabled():
        return None
    try:
        _append_economy_jsonl_row(event)
    except Exception:
        pass
    return event


def _append_economy_jsonl_row(event: dict[str, Any]) -> None:
    path = economy_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size >= ECONOMY_LOG_MAX_BYTES:
        _rotate_economy_log(path)
    row = {
        "id": event.get("id"),
        "ts": event.get("ts"),
        "run_id": event.get("run_id"),
        "session_id": event.get("session_id"),
        "tool": event.get("tool"),
        "target": event.get("target"),
        "path": event.get("path"),
        "args": _parse_json_text(event.get("args_json"), {}),
        "profile": event.get("profile"),
        "est_tokens": int(event.get("est_tokens", 0) or 0),
        "chars": int(event.get("chars", 0) or 0),
        "result_size": int(event.get("result_size", 0) or 0),
        "cache_hit": int(event.get("cache_hit", 0) or 0),
        "success": int(event.get("success", 0) or 0),
        "error": event.get("error", ""),
        "warnings": _parse_json_text(event.get("warnings_json"), []),
        "details": _parse_json_text(event.get("details_json"), {}),
        "content_hash": event.get("content_hash", ""),
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")


def read_economy_rows_jsonl(include_archive: bool = False) -> list[dict[str, Any]]:
    paths = [economy_rotated_path(), economy_log_path()]
    if include_archive:
        paths.insert(0, economy_archive_path())
    rows: list[dict[str, Any]] = []
    for path in paths:
        if not path.exists():
            continue
        try:
            with path.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
        except OSError:
            continue
    return rows


def _sqlite_event_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    details = _parse_json_text(row["details_json"], {})
    args = _parse_json_text(row["args_json"], {})
    warnings = _parse_json_text(row["warnings_json"], [])
    return {
        "id": str(row["id"] or ""),
        "ts": str(row["ts"] or ""),
        "run_id": str(row["run_id"] or ""),
        "session_id": str(row["session_id"] or ""),
        "tool": str(row["tool"] or ""),
        "target": str(row["target"] or ""),
        "path": str(row["path"] or ""),
        "args": args if isinstance(args, dict) else {},
        "profile": str(row["profile"] or ""),
        "est_tokens": int(row["est_tokens"] or 0),
        "chars": int(row["chars"] or 0),
        "result_size": int(row["result_size"] or 0),
        "cache_hit": int(row["cache_hit"] or 0),
        "success": int(row["success"] or 0),
        "error": str(row["error"] or ""),
        "warnings": warnings if isinstance(warnings, list) else [],
        "details": details if isinstance(details, dict) else {},
        "content_hash": str(row["content_hash"] or ""),
    }


def read_economy_rows(include_archive: bool = False) -> list[dict[str, Any]]:
    if thrift_store() == "sqlite":
        try:
            with _sqlite_session() as conn:
                _sqlite_ensure_schema_once(conn)
                _sqlite_import_legacy_jsonl_if_needed(conn)
                rows = conn.execute(
                    "SELECT * FROM economy_events ORDER BY ts ASC, id ASC"
                ).fetchall()
            return [_sqlite_event_row_to_dict(row) for row in rows]
        except Exception:
            return []
    return read_economy_rows_jsonl(include_archive=include_archive)


def read_economy_rows_sql(
    *,
    since_ts: str | None = None,
    tool: str | None = None,
    path_or_target: str | None = None,
    run_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    if thrift_store() != "sqlite":
        return []
    where: list[str] = []
    params: list[Any] = []
    if since_ts:
        # Stored ts uses fixed UTC ISO "YYYY-MM-DDTHH:MM:SSZ", so lexical compare is time-order correct.
        where.append("ts >= ?")
        params.append(since_ts)
    if tool:
        where.append("tool = ?")
        params.append(tool)
    if path_or_target:
        where.append("(path = ? OR target = ?)")
        params.extend([path_or_target, path_or_target])
    if run_id:
        where.append("run_id = ?")
        params.append(run_id)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    sql = "SELECT * FROM economy_events" + where_sql + " ORDER BY ts ASC, id ASC"
    if limit is not None:
        sql = (
            "SELECT * FROM (SELECT * FROM economy_events"
            + where_sql
            + " ORDER BY ts DESC, id DESC LIMIT ?) ORDER BY ts ASC, id ASC"
        )
        params = params + [limit]
    try:
        with _sqlite_session() as conn:
            _sqlite_ensure_schema_once(conn)
            _sqlite_import_legacy_jsonl_if_needed(conn)
            rows = conn.execute(sql, params).fetchall()
        return [_sqlite_event_row_to_dict(row) for row in rows]
    except Exception:
        return []


def record_file_window_history(target: str) -> None:
    _FILE_WINDOW_HISTORY.append(
        {
            "tool": "file_window",
            "target": target,
            "detail": "",
            "tokens": 0,
            "ts": now_iso(),
        }
    )
    if len(_FILE_WINDOW_HISTORY) > _FILE_WINDOW_HISTORY_LIMIT:
        del _FILE_WINDOW_HISTORY[: len(_FILE_WINDOW_HISTORY) - _FILE_WINDOW_HISTORY_LIMIT]


def salience_loop_decision_payload(decision: Any) -> dict[str, Any]:
    if hasattr(decision, "to_dict"):
        payload = decision.to_dict()
        if isinstance(payload, dict):
            return payload
    return {
        "repeated_count": int(getattr(decision, "repeated_count", 0)),
        "unique_targets": int(getattr(decision, "unique_targets", 0)),
        "repetition_score": float(getattr(decision, "repetition_score", 0.0)),
        "triggered": bool(getattr(decision, "triggered", False)),
        "reason": str(getattr(decision, "reason", "")),
    }


def build_file_window_salience_diagnostics(target: str, recent: int = 50) -> dict[str, Any]:
    salience, reason = load_optional_agent_salience()
    if salience is None:
        return {"available": False, "reason": "agent_salience_unavailable"}
    window = _FILE_WINDOW_HISTORY[-max(1, min(recent, _FILE_WINDOW_HISTORY_LIMIT)) :]
    events = [
        salience.ActionEvent(
            tool=str(item.get("tool", "")),
            target=str(item.get("target", "")),
            detail=str(item.get("detail", "")),
            tokens=int(item.get("tokens", 0)),
        )
        for item in window
    ]
    decision = salience.detect_repeated_target_loop(events, threshold=0.60, min_count=5)
    repetition = salience.repetition_score(events, tool="file_window", target=target)
    return {
        "available": True,
        "repetition_score": round(float(repetition), 3),
        "triggered": bool(getattr(decision, "triggered", False)),
        "reason": str(getattr(decision, "reason", "")),
        "decision": salience_loop_decision_payload(decision),
    }


def count_tokens(args: dict[str, Any]) -> dict[str, Any]:
    profile = resolve_profile(args.get("profile"))
    text = args.get("text")
    files = args.get("files")
    if text is None and files is None:
        return tool_error("text or files is required")

    total_tokens = 0
    total_chars = 0
    total_file_bytes = 0
    warnings: list[str] = []
    per_file: list[dict[str, Any]] = []
    if text is not None:
        text_value = str(text)
        total_chars += len(text_value)
        total_tokens += estimate_tokens(text_value, profile)
    directory_paths: list[str] = []
    if files is not None:
        if not isinstance(files, list):
            return tool_error("files must be an array of strings")
        for item in files:
            item_path = str(item)
            resolved = resolve_workspace_file(item_path)
            if isinstance(resolved, str):
                per_file.append({"path": item_path, "tokens": 0, "chars": 0, "error": resolved})
                continue
            _, path = resolved
            try:
                if path.is_dir():
                    message = (
                        f"Path '{item_path}' is a directory; count_tokens accepts file paths only. "
                        "Use workspace_info for directory totals."
                    )
                    warnings.append(message)
                    per_file.append(
                        {
                            "path": item_path,
                            "tokens": 0,
                            "chars": 0,
                            "error": message,
                            "error_code": "directory_not_supported",
                        }
                    )
                    directory_paths.append(item_path)
                    continue
                size = path.stat().st_size
                if size > max_file_bytes():
                    message = "file exceeds THRIFT_MAX_FILE_BYTES"
                    warnings.append(message)
                    per_file.append({"path": item_path, "tokens": 0, "chars": 0, "error": message})
                    continue
                if total_file_bytes + size > max_total_bytes():
                    message = "total byte limit reached"
                    warnings.append(message)
                    per_file.append({"path": item_path, "tokens": 0, "chars": 0, "error": message})
                    continue
                content = path.read_text(encoding="utf-8", errors="ignore")
                chars = len(content)
                tokens = estimate_tokens(content, profile)
                row = {"path": item_path, "tokens": tokens, "chars": chars}
                total_chars += chars
                total_tokens += tokens
                total_file_bytes += size
            except OSError as exc:
                row = {"path": item_path, "tokens": 0, "chars": 0, "error": str(exc)}
            per_file.append(row)

    if files is not None and per_file:
        all_are_directories = len(directory_paths) == len(per_file)
        if all_are_directories:
            first_path = directory_paths[0]
            message = (
                f"Path '{first_path}' is a directory; count_tokens accepts file paths only. "
                "Use workspace_info for directory totals."
            )
            return tool_structured_error(
                message,
                "directory_not_supported",
                {"paths": directory_paths, "per_file": per_file},
            )

    structured: dict[str, Any] = {"tokens": total_tokens, "chars": total_chars, "profile": profile}
    if files is not None:
        structured["per_file"] = per_file
    if warnings:
        structured["warnings"] = warnings
    lines = [f"Estimated tokens: {total_tokens}", f"Characters: {total_chars}", f"Profile: {profile}"]
    return text_result("\n".join(lines), structured)


def _read_rank_content_tokens(path: Path) -> set[str]:
    content_lines: list[str] = []
    with path.open("r", encoding="utf-8", errors="ignore") as handle:
        for index, line in enumerate(handle):
            if index >= 500:
                break
            content_lines.append(line)
    return tokenize("".join(content_lines))


def _rank_files_core(task_tokens: set[str], root: Path, profile: str, top_k: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    now = time.time()
    ranked: list[dict[str, Any]] = []
    total_indexed = 0
    files, scan_info = iter_workspace_files(root, RANK_EXTENSIONS)
    index_hits = 0
    index_misses = 0
    index_enabled = thrift_file_index_enabled() and thrift_store() == "sqlite"
    root_key = str(root.resolve())
    indexed_rows: dict[str, sqlite3.Row] = {}
    queued_upserts: list[tuple[str, str, float, int, str, str]] = []
    seen_paths: list[str] = []
    if index_enabled:
        try:
            with _sqlite_session() as conn:
                _sqlite_ensure_schema_once(conn)
                rows = conn.execute("SELECT * FROM file_index WHERE root = ?", (root_key,)).fetchall()
            indexed_rows = {str(row["path"]): row for row in rows}
        except Exception:
            index_enabled = False
            indexed_rows = {}
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        total_indexed += 1
        rel = safe_relative(path, root)
        seen_paths.append(rel)
        path_score = len(task_tokens & tokenize(rel))
        content_tokens: set[str] = set()
        if stat.st_size <= 500 * 1024:
            row = indexed_rows.get(rel) if index_enabled else None
            if row is not None and float(row["mtime"]) == float(stat.st_mtime) and int(row["size"]) == int(stat.st_size):
                try:
                    tokens = json.loads(str(row["tokens_json"]))
                    if isinstance(tokens, list):
                        content_tokens = set(str(item) for item in tokens)
                        index_hits += 1
                except Exception:
                    content_tokens = set()
            if not content_tokens:
                try:
                    content_tokens = _read_rank_content_tokens(path)
                    index_misses += 1 if index_enabled else 0
                    if index_enabled:
                        queued_upserts.append(
                            (
                                rel,
                                root_key,
                                float(stat.st_mtime),
                                int(stat.st_size),
                                _to_json_text(sorted(content_tokens)[:300]),
                                now_iso(),
                            )
                        )
                except OSError:
                    content_tokens = set()
        content_score = len(task_tokens & content_tokens)
        age_days = max(0.0, (now - stat.st_mtime) / 86400)
        mtime_score = 0.5 * math.exp(-age_days / 30)
        score = 2.0 * path_score + content_score + mtime_score
        if score < 0.5:
            continue
        ranked.append(
            {
                "path": rel,
                "score": round(score, 3),
                "est_tokens": estimate_bytes(stat.st_size, profile),
                "size_bytes": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "_mtime": stat.st_mtime,
            }
        )
    if index_enabled and queued_upserts:
        try:
            with _sqlite_session() as conn:
                _sqlite_ensure_schema_once(conn)
                conn.executemany(
                    """
                    INSERT INTO file_index(path, root, mtime, size, tokens_json, updated_at)
                    VALUES(?, ?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        root=excluded.root,
                        mtime=excluded.mtime,
                        size=excluded.size,
                        tokens_json=excluded.tokens_json,
                        updated_at=excluded.updated_at
                    """,
                    queued_upserts,
                )
                if not any("max files" in warning or "max total bytes" in warning for warning in scan_info.get("warnings", [])):
                    placeholders = ",".join("?" for _ in seen_paths) or "''"
                    conn.execute(
                        f"DELETE FROM file_index WHERE root = ? AND path NOT IN ({placeholders})",
                        [root_key] + seen_paths,
                    )
        except Exception:
            pass
    ranked.sort(key=lambda item: (float(item["score"]), float(item["_mtime"])), reverse=True)
    returned = ranked[:top_k]
    scan_info["total_indexed"] = total_indexed
    scan_info["index"] = {"hits": index_hits, "misses": index_misses, "enabled": index_enabled}
    return returned, scan_info


def rank_files(args: dict[str, Any]) -> dict[str, Any]:
    task = str(args.get("task", "")).strip()
    if not task:
        return tool_error("task is required")
    profile = resolve_profile(args.get("profile"))
    resolved_root = resolve_root(args.get("root"))
    if isinstance(resolved_root, str):
        return tool_error(resolved_root)
    root = resolved_root
    budget = args.get("budget_tokens")
    budget_tokens: int | None = None
    if budget is not None:
        try:
            budget_tokens = int(budget)
        except (TypeError, ValueError):
            return tool_error("budget_tokens must be an integer")
        budget_tokens = max(1, min(budget_tokens, 1_000_000))
    top_k = parse_positive_int(args.get("top_k"), 20, minimum=1, maximum=100)
    ranked, scan_info = _rank_files_core(tokenize(task), root, profile, top_k)
    cumulative = 0
    returned: list[dict[str, Any]] = []
    for item in ranked:
        cumulative += int(item["est_tokens"])
        row = {key: value for key, value in item.items() if key != "_mtime"}
        row["cumulative_tokens"] = cumulative
        if budget_tokens is not None:
            row["fits_budget"] = cumulative <= budget_tokens
        returned.append(row)
    structured: dict[str, Any] = {
        "ranked": returned,
        "total_indexed": scan_info.get("total_indexed", 0),
        "profile": profile,
        "warnings": scan_info.get("warnings", []),
        "skipped_files": scan_info.get("skipped_files", 0),
        "scanned_bytes": scan_info.get("scanned_bytes", 0),
        "index": scan_info.get("index", {"hits": 0, "misses": 0, "enabled": False}),
    }
    if budget_tokens is not None:
        structured["budget_tokens"] = budget_tokens
    lines = [f"Ranked files: {len(returned)}", f"Indexed files: {structured['total_indexed']}", f"Profile: {profile}"]
    for item in returned[:10]:
        lines.append(f"- {item['path']} ({item['score']}, {item['est_tokens']} tokens)")
    return text_result("\n".join(lines), structured)


def plan_context(args: dict[str, Any]) -> dict[str, Any]:
    task = str(args.get("task", "")).strip()
    if not task:
        return tool_error("task is required")
    if "budget_tokens" not in args:
        return tool_error("budget_tokens is required")
    try:
        budget_tokens = int(args.get("budget_tokens"))
    except (TypeError, ValueError):
        return tool_error("budget_tokens must be an integer")
    budget_tokens = max(100, min(budget_tokens, 1_000_000))
    top_k = parse_positive_int(args.get("top_k"), 20, minimum=1, maximum=100)
    profile = resolve_profile(args.get("profile"))
    resolved_root = resolve_root(args.get("root"))
    if isinstance(resolved_root, str):
        return tool_error(resolved_root)
    root = resolved_root
    ranked, _scan_info = _rank_files_core(tokenize(task), root, profile, top_k)
    plan: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    cumulative = 0
    remaining = budget_tokens
    for item in ranked:
        est_tokens = int(item["est_tokens"])
        read = {"mode": "full", "start_line": 1}
        charge = est_tokens
        if est_tokens > min(2000, remaining):
            charge = min(2000, est_tokens)
            read = {"mode": "window", "suggestion": "grep_text or file_window targeted at the task terms", "est_tokens": charge}
        if charge <= remaining:
            cumulative += charge
            remaining -= charge
            plan.append(
                {
                    "path": item["path"],
                    "score": item["score"],
                    "read": read,
                    "est_tokens": est_tokens,
                    "cumulative_tokens": cumulative,
                }
            )
        else:
            deferred.append({"path": item["path"], "score": item["score"], "est_tokens": est_tokens})
    recommendations: list[str] = []
    if deferred:
        recommendations.append("Some files were deferred. Narrow the task or raise budget_tokens.")
    if not plan:
        recommendations.append("No plan could fit the budget. Try workspace_info or broader task terms first.")
    structured = {
        "task": task,
        "budget_tokens": budget_tokens,
        "profile": profile,
        "plan": plan,
        "deferred": deferred,
        "total_planned_tokens": cumulative,
        "budget_remaining": remaining,
        "recommendations": recommendations,
    }
    lines = [f"{index}. {entry['path']} - {entry['read']['mode']} - {entry['est_tokens']} tokens" for index, entry in enumerate(plan, start=1)]
    lines.append(f"Total planned tokens: {cumulative}")
    lines.append(f"Budget remaining: {remaining}")
    return text_result("\n".join(lines), structured)


def _merge_keep_pattern_lines(
    original_lines: list[str],
    compressed_lines: list[str],
    keep_patterns: list[re.Pattern[str]],
) -> list[str]:
    if not keep_patterns:
        return compressed_lines
    kept_indices: set[int] = set()
    scan = 0
    for kept_line in compressed_lines:
        for index in range(scan, len(original_lines)):
            if original_lines[index] == kept_line:
                kept_indices.add(index)
                scan = index + 1
                break
    for index, line in enumerate(original_lines):
        if any(pattern.search(line) for pattern in keep_patterns):
            kept_indices.add(index)
    return [original_lines[index] for index in sorted(kept_indices)]


def _read_text_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []


def find_symbol_line(path: Path, symbol: str) -> tuple[int | None, str | None]:
    lines = _read_text_lines(path)
    if not lines:
        return None, None
    suffix = path.suffix.lower()
    templates = DEFINITION_TEMPLATES.get(suffix, [])
    for template in templates:
        pattern = re.compile(template.format(s=re.escape(symbol)))
        for line_no, line in enumerate(lines, start=1):
            if pattern.search(line):
                return line_no, "definition"
    pattern = re.compile(rf"\b{re.escape(symbol)}\b")
    for line_no, line in enumerate(lines, start=1):
        if pattern.search(line):
            return line_no, "word"
    return None, None


def _python_symbol_span(lines: list[str], line_no: int) -> tuple[int, int]:
    start = line_no
    def_line = lines[line_no - 1]
    def_indent = len(def_line) - len(def_line.lstrip())
    scan = line_no - 2
    while scan >= 0 and lines[scan].lstrip().startswith("@"):
        start = scan + 1
        scan -= 1
    end = line_no
    for index in range(line_no, len(lines)):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            end = index + 1
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= def_indent:
            break
        end = index + 1
    while end > line_no and not lines[end - 1].strip():
        end -= 1
    return start, max(start, end)


def _brace_symbol_span(lines: list[str], line_no: int) -> tuple[int, int]:
    start = line_no
    depth = 0
    seen_open = False
    end = line_no
    for index in range(line_no - 1, len(lines)):
        line = lines[index]
        for char in line:
            if char == "{":
                depth += 1
                seen_open = True
            elif char == "}":
                depth = max(0, depth - 1)
        end = index + 1
        if seen_open and depth == 0:
            return start, end
    return start, end


def _symbol_span(path: Path, lines: list[str], line_no: int) -> tuple[int, int]:
    if path.suffix.lower() == ".py":
        return _python_symbol_span(lines, line_no)
    return _brace_symbol_span(lines, line_no)


def record_file_window_call(path: Path, target: str) -> int:
    key = str(path.resolve())
    now = time.monotonic()
    previous_count, previous_ts = _FILE_WINDOW_COUNTS.get(key, (0, 0.0))
    if now - previous_ts > file_window_decay_seconds():
        previous_count = 0
    count = previous_count + 1
    _FILE_WINDOW_COUNTS[key] = (count, now)
    if len(_FILE_WINDOW_COUNTS) > _FILE_WINDOW_COUNT_LIMIT:
        oldest_key = min(_FILE_WINDOW_COUNTS.items(), key=lambda item: item[1][1])[0]
        _FILE_WINDOW_COUNTS.pop(oldest_key, None)
    record_file_window_history(target)
    return count


def file_window(args: dict[str, Any]) -> dict[str, Any]:
    raw_path = str(args.get("path", "")).strip()
    if not raw_path:
        return tool_error("path is required")
    resolved = resolve_workspace_file(raw_path)
    if isinstance(resolved, str):
        return tool_error(resolved)
    root, path = resolved
    try:
        if path.stat().st_size > max_file_bytes():
            return tool_error("file exceeds THRIFT_MAX_FILE_BYTES")
    except OSError as exc:
        return tool_error(str(exc))

    warnings: list[str] = []
    has_line = "line" in args and args.get("line") is not None
    has_symbol = "symbol" in args and args.get("symbol") is not None
    has_start_line = "start_line" in args and args.get("start_line") is not None
    has_end_line = "end_line" in args and args.get("end_line") is not None
    has_num_lines = "num_lines" in args and args.get("num_lines") is not None
    whole_symbol = parse_bool(args.get("whole_symbol"), False)

    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError as exc:
        return tool_error(str(exc))
    total = len(lines)

    explicit_range = has_start_line or has_end_line or has_num_lines
    symbol_match: str | None = None
    if explicit_range:
        if not has_start_line:
            return tool_error("start_line is required when using end_line or num_lines")
        requested_start = parse_positive_int(args.get("start_line"), 1, minimum=1, maximum=10_000_000)
        requested_end = parse_positive_int(args.get("end_line"), requested_start, minimum=1, maximum=10_000_000) if has_end_line else None
        start = parse_positive_int(args.get("start_line"), 1, minimum=1, maximum=10_000_000)
        if has_end_line:
            end = parse_positive_int(args.get("end_line"), start, minimum=1, maximum=10_000_000)
        else:
            num_lines = parse_positive_int(args.get("num_lines"), 40, minimum=1, maximum=400)
            end = start + num_lines - 1
            requested_end = end
        if end < start:
            return tool_error("end_line must be greater than or equal to start_line")
        if total == 0:
            start = end = target = 1
        else:
            start = max(1, min(start, total))
            end = max(start, min(end, total))
            target = start
            if requested_start != start or (requested_end is not None and requested_end != end):
                warnings.append(f"requested range exceeded file bounds; clamped to 1..{total}")
    else:
        if has_line:
            requested_target = parse_positive_int(args.get("line"), 1, minimum=1, maximum=10_000_000)
            target = parse_positive_int(args.get("line"), 1, minimum=1, maximum=10_000_000)
        elif has_symbol:
            target_found, symbol_match = find_symbol_line(path, str(args.get("symbol", "")))
            if target_found is None:
                return tool_error("symbol not found in file")
            target = target_found
            requested_target = target_found
        else:
            target = 1
            requested_target = 1
            warnings.append(DEFAULT_LINE_WARNING)
            if whole_symbol:
                warnings.append("whole_symbol ignored without symbol")

        radius = parse_positive_int(args.get("radius"), 20, minimum=1, maximum=200)
        if total == 0:
            target = 1
        else:
            target = max(1, min(target, total))
            if requested_target > total:
                warnings.append(f"requested range exceeded file bounds; clamped to 1..{total}")
        if has_symbol and whole_symbol and total > 0:
            start, end = _symbol_span(path, lines, target)
            if end - start + 1 > 400:
                end = start + 399
                warnings.append("whole_symbol span exceeded 400 lines; capped.")
        else:
            start = max(1, target - radius)
            end = min(total, target + radius)
    width = len(str(end))
    rendered = []
    for line_no in range(start, end + 1):
        rendered.append(f"{line_no:>{width}}:  {lines[line_no - 1]}")
    content = "\n".join(rendered)
    profile = resolve_profile(None)
    rel_path = safe_relative(path, root)
    call_count = record_file_window_call(path, rel_path)
    if call_count > _FILE_WINDOW_REPEAT_THRESHOLD:
        warnings.append(REPEATED_FILE_WINDOW_WARNING)
    structured = {
        "path": rel_path,
        "start_line": start,
        "end_line": end,
        "target_line": target,
        "total_lines": total,
        "content": content,
        "est_tokens": estimate_tokens(content, profile),
        "warnings": warnings,
    }
    if symbol_match:
        structured["symbol_match"] = symbol_match
    if call_count > _FILE_WINDOW_REPEAT_THRESHOLD:
        structured["economy_diagnostics"] = build_file_window_salience_diagnostics(rel_path)
    return text_result(content, structured)


def detect_strategy(text: str) -> str:
    if "Traceback (most recent call last)" in text or re.search(r"at .*\(.+:\d+:\d+\)", text) or re.search(r"^\s+at\s+\S+:\d+", text, re.MULTILINE):
        return "stack_trace"
    if re.search(r"^diff --git ", text, re.MULTILINE) or (
        re.search(r"^--- ", text, re.MULTILINE) and re.search(r"^\+\+\+ ", text, re.MULTILINE) and re.search(r"^@@ ", text, re.MULTILINE)
    ):
        return "diff"
    if TEST_FAIL_RE.search(text) or TEST_PASS_RE.search(text) or "def test_" in text or re.search(r"===.*(?:test session starts|failures|short test summary)", text, re.IGNORECASE):
        return "test_output"
    if re.search(r"\[(?:INFO|WARN|ERROR)\]", text) or re.search(r"^\[\d{4}-\d{2}-\d{2}", text, re.MULTILINE):
        return "build_log"
    return "generic"


def is_frame(line: str) -> bool:
    return bool(
        re.search(r'^\s*File ".+", line \d+, in ', line)
        or re.search(r"^\s*at .*\(.+:\d+:\d+\)", line)
        or re.search(r"^\s*at\s+\S+:\d+(?::\d+)?", line)
        or re.search(r"^\s*at\s+[\w.$]+\(.*:\d+\)", line)
    )


def compress_stack_trace(lines: list[str]) -> list[str]:
    frames = [line for line in lines if is_frame(line)]
    if len(frames) <= 6:
        return lines
    frame_index = 0
    out: list[str] = []
    inserted = False
    keep_first = 3
    keep_last_start = len(frames) - 3
    for line in lines:
        if not is_frame(line):
            out.append(line)
            continue
        if frame_index < keep_first or frame_index >= keep_last_start:
            out.append(line)
        elif not inserted:
            out.append(f"[{len(frames) - 6} frames elided]")
            inserted = True
        frame_index += 1
    return out


def compress_test_output(lines: list[str]) -> list[str]:
    out: list[str] = []
    keep_block = False
    detail_count = 0
    for line in lines:
        if TEST_FAIL_RE.search(line):
            out.append(line)
            keep_block = True
            detail_count = 0
        elif line.strip().startswith("OK"):
            keep_block = False
        elif TEST_PASS_RE.search(line):
            out.append(line)
            keep_block = False
        elif TEST_SUMMARY_RE.match(line):
            out.append(line)
        elif keep_block and (line.startswith(" ") or line.startswith("\t") or line.startswith("E ") or line.startswith("> ")) and detail_count < 30:
            out.append(line)
            detail_count += 1
    return out or lines[:20]


def compress_build_log(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        stripped = TIMESTAMP_PREFIX_RE.sub("", line)
        if "[INFO]" in stripped:
            continue
        if re.search(r"\d+%", stripped) or re.match(r"^\s*Compiling\s+\S+\s*$", stripped):
            continue
        if any(marker in stripped for marker in ("[WARN]", "[ERROR]", "[FATAL]")):
            out.append(stripped)
    return out or [TIMESTAMP_PREFIX_RE.sub("", line) for line in lines[:20]]


def _diff_file_path(header_line: str) -> str:
    parts = header_line.split()
    return parts[2][2:] if len(parts) >= 3 and parts[2].startswith("a/") else header_line


def compress_diff(lines: list[str], target_tokens: int, profile: str) -> tuple[list[str], list[dict[str, Any]]]:
    kept: list[tuple[int, str]] = []
    files: list[dict[str, Any]] = []
    current_path = "<unknown>"
    current_lines: list[tuple[int, str]] = []
    additions = 0
    deletions = 0

    def flush_current() -> None:
        nonlocal current_lines, additions, deletions, current_path
        if not current_lines:
            return
        content = [line for _index, line in current_lines]
        if estimate_tokens("\n".join(content), profile) <= target_tokens or not files:
            kept.extend(current_lines)
            files.append({"path": current_path, "additions": additions, "deletions": deletions, "kept": True})
        else:
            kept.append((current_lines[0][0], f"[diff for {current_path} elided: +{additions}/-{deletions} lines]"))
            files.append({"path": current_path, "additions": additions, "deletions": deletions, "kept": False})
        current_lines = []
        additions = 0
        deletions = 0

    for index, line in enumerate(lines):
        if line.startswith("diff --git "):
            flush_current()
            current_path = _diff_file_path(line)
        keep_line = (
            line.startswith("diff --git ")
            or line.startswith("index ")
            or line.startswith("--- ")
            or line.startswith("+++ ")
            or line.startswith("@@")
            or line.startswith("Binary files")
            or "rename " in line
            or "copy " in line
            or "mode " in line
            or line.startswith("+")
            or line.startswith("-")
        )
        if line.startswith("+") and not line.startswith("+++ "):
            additions += 1
        if line.startswith("-") and not line.startswith("--- "):
            deletions += 1
        if keep_line:
            current_lines.append((index, line))
            if index > 0 and lines[index - 1].startswith(" ") and (not current_lines or current_lines[-1][0] != index - 1):
                current_lines.append((index - 1, lines[index - 1]))
            if index + 1 < len(lines) and lines[index + 1].startswith(" "):
                current_lines.append((index + 1, lines[index + 1]))
    flush_current()
    ordered = [line for _idx, line in sorted({item for item in kept}, key=lambda item: item[0])]
    trimmed = final_trim(ordered, target_tokens, profile)
    return trimmed, files


def compress_generic(lines: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line == "":
            j = i
            while j < len(lines) and lines[j] == "":
                j += 1
            if j - i >= 3:
                out.append("[blank lines elided]")
            else:
                out.extend(lines[i:j])
            i = j
            continue
        j = i + 1
        while j < len(lines) and lines[j] == line:
            j += 1
        out.append(line)
        if j - i > 1:
            out.append(f"[repeated {j - i} times]")
        i = j
    return out


def final_trim(lines: list[str], target_tokens: int, profile: str) -> list[str]:
    if estimate_tokens("\n".join(lines), profile) <= target_tokens or len(lines) <= 2:
        return lines
    left: list[str] = []
    right: list[str] = []
    i = 0
    j = len(lines) - 1
    elided = False
    while i <= j:
        candidate = left + [lines[i], f"[... {max(0, j - i)} lines elided to fit budget ...]"] + right
        if estimate_tokens("\n".join(candidate), profile) > target_tokens:
            break
        left.append(lines[i])
        i += 1
        elided = True
        if i > j:
            break
        candidate = left + [f"[... {max(0, j - i)} lines elided to fit budget ...]", lines[j]] + right
        if estimate_tokens("\n".join(candidate), profile) > target_tokens:
            break
        right.insert(0, lines[j])
        j -= 1
        elided = True
    if i > j and max(0, j - i + 1) == 0:
        return left + right
    if not elided:
        remaining = max(1, len(lines))
        return [f"[... {remaining} lines elided to fit budget ...]"] if lines else []
    return left + [f"[... {max(0, j - i + 1)} lines elided to fit budget ...]"] + right


def compress_log(args: dict[str, Any]) -> dict[str, Any]:
    text = str(args.get("text", ""))
    if len(text) > 10 * 1024 * 1024:
        return tool_structured_error("text exceeds 10MB input cap", "input_too_large")
    target = parse_positive_int(args.get("target_tokens"), 2000, minimum=50, maximum=100000)
    strategy = str(args.get("strategy", "auto")).strip()
    if strategy == "auto":
        strategy = detect_strategy(text)
    if strategy not in {"stack_trace", "test_output", "build_log", "generic", "diff"}:
        return tool_error("strategy must be one of: auto, stack_trace, test_output, build_log, generic, diff")
    keep_patterns_raw = args.get("keep_patterns")
    keep_patterns: list[re.Pattern[str]] = []
    if keep_patterns_raw is not None:
        raw_patterns = parse_str_list(keep_patterns_raw)[:10]
        try:
            keep_patterns = [re.compile(pattern) for pattern in raw_patterns]
        except re.error as exc:
            return tool_structured_error("invalid keep_pattern", "invalid_regex", {"detail": str(exc)})
    lines = text.splitlines()
    if strategy == "stack_trace":
        compressed_lines = compress_stack_trace(lines)
    elif strategy == "test_output":
        compressed_lines = compress_test_output(lines)
    elif strategy == "build_log":
        compressed_lines = compress_build_log(lines)
    elif strategy == "diff":
        compressed_lines, diff_files = compress_diff(lines, target, resolve_profile(None))
    else:
        compressed_lines = compress_generic(lines)
    profile = resolve_profile(None)
    if keep_patterns:
        compressed_lines = _merge_keep_pattern_lines(lines, compressed_lines, keep_patterns)
    compressed_lines = final_trim(compressed_lines, target, profile)
    compressed = "\n".join(compressed_lines)
    original_tokens = estimate_tokens(text, profile)
    compressed_tokens = estimate_tokens(compressed, profile)
    ratio = round((len(compressed) / len(text)) if text else 0.0, 3)
    structured = {
        "compressed": compressed,
        "strategy_used": strategy,
        "original_chars": len(text),
        "original_est_tokens": original_tokens,
        "compressed_chars": len(compressed),
        "compressed_est_tokens": compressed_tokens,
        "ratio": ratio,
    }
    if strategy == "diff":
        structured["files"] = diff_files
    return text_result(compressed, structured)


def classify_task(args: dict[str, Any]) -> dict[str, Any]:
    text = str(args.get("text", "")).strip()
    if not text:
        return tool_error("text is required")
    tokens = simple_words(text)
    hits = {
        "low": tokens & LOW_KEYWORDS,
        "medium": tokens & MID_KEYWORDS,
        "high": tokens & HIGH_KEYWORDS,
    }
    max_hits = max(len(value) for value in hits.values())
    if max_hits == 0:
        bucket = "medium"
        reason = "no keyword hits"
    elif len(hits["high"]) == max_hits:
        bucket = "high"
        reason = f"matched high keyword '{sorted(hits['high'])[0]}'"
    elif len(hits["medium"]) == max_hits:
        bucket = "medium"
        reason = f"matched mid keyword '{sorted(hits['medium'])[0]}'"
    else:
        bucket = "low"
        reason = f"matched low keyword '{sorted(hits['low'])[0]}'"
    scale = bool(tokens & SCALE_HINTS)
    if len(text) > 500 and bucket != "high":
        bucket = "medium" if bucket == "low" else "high"
        reason += "; long task text"
    if scale and bucket != "high":
        bucket = "medium" if bucket == "low" else "high"
        reason += "; scale hint"
    if not scale:
        reason += "; no scale hints"
    tier = {"low": "cheap", "medium": "mid", "high": "frontier"}[bucket]
    structured = {"complexity": bucket, "suggested_tier": tier, "reasoning": reason}
    return text_result(f"Task complexity: {bucket}\nSuggested tier: {tier}\nReasoning: {reason}", structured)


def _report_window_start(raw: Any) -> datetime:
    now = datetime.now(timezone.utc)
    value = str(raw or "session").strip().lower()
    if value == "session":
        return now - timedelta(hours=session_hours())
    if value == "day":
        return now - timedelta(days=1)
    if value == "week":
        return now - timedelta(days=7)
    if value == "all":
        return datetime.fromtimestamp(0, timezone.utc)
    parsed = parse_time(value)
    if parsed is not None:
        return parsed
    return now - timedelta(hours=session_hours())


def _event_value(event: dict[str, Any], key: str) -> str:
    value = event.get(key)
    return str(value).strip() if value is not None else ""


def _events_filtered(args: dict[str, Any]) -> list[dict[str, Any]]:
    include_archive = parse_bool(args.get("include_archive"), False)
    start = _report_window_start(args.get("since"))
    tool_filter = str(args.get("tool", "")).strip()
    path_filter = str(args.get("path", "")).strip()
    run_id_filter = str(args.get("run_id", "")).strip()
    limit_raw = args.get("_sql_limit")
    limit = int(limit_raw) if isinstance(limit_raw, int) else None
    if thrift_store() == "sqlite":
        return read_economy_rows_sql(
            since_ts=start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            tool=tool_filter or None,
            path_or_target=path_filter or None,
            run_id=run_id_filter or None,
            limit=limit,
        )
    rows = []
    for row in read_economy_rows(include_archive):
        ts = parse_time(row.get("ts"))
        if ts is None or ts < start:
            continue
        if tool_filter and _event_value(row, "tool") != tool_filter:
            continue
        if path_filter:
            path_value = _event_value(row, "path") or _event_value(row, "target")
            if path_value != path_filter:
                continue
        if run_id_filter and _event_value(row, "run_id") != run_id_filter:
            continue
        rows.append(row)
    rows.sort(key=lambda item: (_event_value(item, "ts"), _event_value(item, "id")))
    return rows


def _top_counts(events: list[dict[str, Any]], key_fn: Any, *, top_n: int = 10) -> list[dict[str, Any]]:
    counts: dict[str, dict[str, int]] = {}
    for event in events:
        key = str(key_fn(event)).strip()
        if not key:
            continue
        item = counts.setdefault(key, {"calls": 0, "tokens": 0})
        item["calls"] += 1
        item["tokens"] += int(event.get("est_tokens", 0) or 0)
    ordered = sorted(counts.items(), key=lambda kv: (kv[1]["calls"], kv[1]["tokens"], kv[0]), reverse=True)
    return [
        {"target": key, "calls": value["calls"], "est_tokens": value["tokens"]}
        for key, value in ordered[:top_n]
    ]


def _detect_waste_patterns(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    patterns: list[dict[str, Any]] = []

    def add_pattern(
        pattern_type: str,
        severity: str,
        evidence: int,
        examples: list[dict[str, Any]],
        recommendation: str,
        *,
        memory_worthy: bool = False,
    ) -> None:
        suggested = ""
        if memory_worthy:
            suggested = (
                f"{pattern_type}: observed {evidence} repeated events. "
                f"Recommendation: {recommendation}"
            )
        patterns.append(
            {
                "pattern_type": pattern_type,
                "severity": severity,
                "evidence_count": evidence,
                "examples": examples[:5],
                "recommendation": recommendation,
                "memory_worthy": memory_worthy,
                "suggested_memory_text": suggested,
            }
        )

    def grouped(tool: str, field: str = "target") -> list[tuple[str, int]]:
        counts: Counter[str] = Counter()
        for event in events:
            if _event_value(event, "tool") != tool:
                continue
            key = _event_value(event, field) or _event_value(event, "target")
            if key:
                counts[key] += 1
        return sorted(counts.items(), key=lambda item: (item[1], item[0]), reverse=True)

    repeated_file_window = [(target, count) for target, count in grouped("file_window", "path") if count >= 3]
    if repeated_file_window:
        examples = [{"target": target, "count": count} for target, count in repeated_file_window[:5]]
        top_count = repeated_file_window[0][1]
        add_pattern(
            "repeated_file_window_target",
            "high" if top_count >= 6 else "medium",
            sum(count for _, count in repeated_file_window),
            examples,
            "Use find_files/grep_text/rank_files first, then one larger targeted file_window.",
            memory_worthy=top_count >= 6,
        )

    repeated_grep = [(target, count) for target, count in grouped("grep_text") if count >= 3]
    if repeated_grep:
        add_pattern(
            "repeated_grep_query",
            "medium",
            sum(count for _, count in repeated_grep),
            [{"query": target, "count": count} for target, count in repeated_grep[:5]],
            "Reuse previous grep results or narrow the query before repeating searches.",
        )

    repeated_rank = [(target, count) for target, count in grouped("rank_files") if count >= 3]
    if repeated_rank:
        add_pattern(
            "repeated_rank_task",
            "medium",
            sum(count for _, count in repeated_rank),
            [{"task": target, "count": count} for target, count in repeated_rank[:5]],
            "Avoid repeating rank_files with the same task until workspace state changes.",
        )

    dir_count_errors = [
        event
        for event in events
        if _event_value(event, "tool") == "count_tokens"
        and (
            "directory_not_supported" in _event_value(event, "error")
            or "directory; count_tokens accepts file paths only" in _event_value(event, "error")
        )
    ]
    if dir_count_errors:
        add_pattern(
            "count_tokens_directory_calls",
            "medium",
            len(dir_count_errors),
            [{"target": _event_value(event, "target"), "error": _event_value(event, "error")} for event in dir_count_errors[:5]],
            "Use workspace_info for directory totals; call count_tokens with file paths only.",
        )

    large_token_events = [
        event for event in events if int(event.get("est_tokens", 0) or 0) >= 5000
    ]
    if large_token_events:
        add_pattern(
            "large_token_events",
            "medium",
            len(large_token_events),
            [
                {
                    "tool": _event_value(event, "tool"),
                    "target": _event_value(event, "target"),
                    "est_tokens": int(event.get("est_tokens", 0) or 0),
                }
                for event in large_token_events[:5]
            ],
            "Review large token events and reduce window size or pre-filter files.",
        )

    no_prior_discovery = 0
    for index, event in enumerate(events):
        if _event_value(event, "tool") != "file_window":
            continue
        window = events[max(0, index - 5) : index]
        if not any(_event_value(item, "tool") in {"find_files", "grep_text", "rank_files"} for item in window):
            no_prior_discovery += 1
    if no_prior_discovery >= 3:
        add_pattern(
            "file_window_without_discovery",
            "medium",
            no_prior_discovery,
            [{"count": no_prior_discovery}],
            "Run find_files/grep_text/rank_files before repeated file_window reads.",
        )

    error_groups: Counter[tuple[str, str, str]] = Counter()
    for event in events:
        if int(event.get("success", 1)) != 0:
            continue
        key = (_event_value(event, "tool"), _event_value(event, "target"), _event_value(event, "error"))
        error_groups[key] += 1
    repeated_errors = [(key, count) for key, count in error_groups.items() if count >= 2]
    if repeated_errors:
        add_pattern(
            "repeated_errors_same_target",
            "high",
            sum(count for _, count in repeated_errors),
            [
                {"tool": key[0], "target": key[1], "error": key[2], "count": count}
                for key, count in repeated_errors[:5]
            ],
            "Stop repeating failing calls on the same target; adapt inputs or switch tools.",
            memory_worthy=True,
        )

    unique_tools = {str(event.get("tool", "")).strip() for event in events if str(event.get("tool", "")).strip()}
    if len(events) >= 8 and len(unique_tools) <= 2:
        add_pattern(
            "low_tool_variety",
            "low",
            len(events),
            [{"unique_tools": sorted(unique_tools), "total_events": len(events)}],
            "Broaden tool usage before repeating the same action pattern.",
        )

    return patterns


def _cost_summary_payload(events: list[dict[str, Any]]) -> dict[str, Any]:
    total_events = len(events)
    total_tokens = sum(int(event.get("est_tokens", 0) or 0) for event in events)
    total_chars = sum(int(event.get("chars", 0) or 0) for event in events)
    count_by_tool = Counter(_event_value(event, "tool") for event in events if _event_value(event, "tool"))
    tokens_by_tool: Counter[str] = Counter()
    for event in events:
        tool = _event_value(event, "tool")
        if not tool:
            continue
        tokens_by_tool[tool] += int(event.get("est_tokens", 0) or 0)
    top_targets_by_calls = _top_counts(events, lambda event: _event_value(event, "target") or _event_value(event, "path"))
    top_targets_by_tokens = sorted(
        [
            {
                "target": target,
                "est_tokens": values["tokens"],
                "calls": values["calls"],
            }
            for target, values in {
                item["target"]: {"calls": item["calls"], "tokens": item["est_tokens"]}
                for item in _top_counts(events, lambda event: _event_value(event, "target") or _event_value(event, "path"), top_n=50)
            }.items()
        ],
        key=lambda item: (int(item["est_tokens"]), int(item["calls"]), str(item["target"])),
        reverse=True,
    )[:10]
    repeated_file_window_targets = [
        {"target": target, "count": count}
        for target, count in sorted(
            Counter(_event_value(event, "path") or _event_value(event, "target") for event in events if _event_value(event, "tool") == "file_window").items(),
            key=lambda item: (item[1], item[0]),
            reverse=True,
        )
        if target and count >= 2
    ][:10]
    warning_count = sum(len(event.get("warnings", [])) for event in events if isinstance(event.get("warnings"), list))
    error_count = sum(1 for event in events if int(event.get("success", 1)) == 0)
    oldest = events[0] if events else None
    newest = events[-1] if events else None
    export_files = {
        "economy_jsonl": {
            "path": str(thrift_export_jsonl_path()),
            "exists": thrift_export_jsonl_path().exists(),
        },
        "economy_summary_md": {
            "path": str(thrift_export_summary_md_path()),
            "exists": thrift_export_summary_md_path().exists(),
        },
        "waste_patterns_md": {
            "path": str(thrift_export_patterns_md_path()),
            "exists": thrift_export_patterns_md_path().exists(),
        },
    }
    recommendations: list[str] = []
    if repeated_file_window_targets:
        recommendations.append(
            "Repeated file_window targets detected. Use find_files/grep_text/rank_files before additional window reads."
        )
    if error_count > 0:
        recommendations.append("Error events present. Avoid retry loops on unchanged targets.")
    if total_events == 0:
        recommendations.append("No economy events in selected window. Run normal tool workflow first.")
    return {
        "backend": thrift_store(),
        "sqlite_file": str(thrift_sqlite_path()),
        "total_events": total_events,
        "total_est_tokens": total_tokens,
        "total_chars": total_chars,
        "count_by_tool": dict(sorted(count_by_tool.items())),
        "tokens_by_tool": dict(sorted(tokens_by_tool.items())),
        "top_targets_by_calls": top_targets_by_calls,
        "top_targets_by_tokens": top_targets_by_tokens,
        "repeated_file_window_targets": repeated_file_window_targets,
        "error_count": error_count,
        "warning_count": warning_count,
        "oldest_event": {
            "id": _event_value(oldest or {}, "id"),
            "ts": _event_value(oldest or {}, "ts"),
            "tool": _event_value(oldest or {}, "tool"),
            "target": _event_value(oldest or {}, "target"),
        }
        if oldest
        else None,
        "newest_event": {
            "id": _event_value(newest or {}, "id"),
            "ts": _event_value(newest or {}, "ts"),
            "tool": _event_value(newest or {}, "tool"),
            "target": _event_value(newest or {}, "target"),
        }
        if newest
        else None,
        "export_files": export_files,
        "recommendations": recommendations,
    }


def _render_summary_markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# Thrift Economy Summary",
        "",
        f"- backend: {summary.get('backend')}",
        f"- total_events: {summary.get('total_events')}",
        f"- total_est_tokens: {summary.get('total_est_tokens')}",
        f"- total_chars: {summary.get('total_chars')}",
        f"- error_count: {summary.get('error_count')}",
        f"- warning_count: {summary.get('warning_count')}",
        "",
        "## Count By Tool",
    ]
    count_by_tool = summary.get("count_by_tool", {})
    if isinstance(count_by_tool, dict):
        for tool, count in sorted(count_by_tool.items(), key=lambda item: (int(item[1]), str(item[0])), reverse=True):
            lines.append(f"- {tool}: {count}")
    lines.append("")
    lines.append("## Recommendations")
    recommendations = summary.get("recommendations", [])
    if isinstance(recommendations, list) and recommendations:
        for item in recommendations:
            lines.append(f"- {item}")
    else:
        lines.append("- none")
    return "\n".join(lines).strip() + "\n"


def _render_patterns_markdown(patterns: list[dict[str, Any]]) -> str:
    lines = ["# Thrift Waste Patterns", ""]
    if not patterns:
        lines.extend(["No patterns detected.", ""])
        return "\n".join(lines)
    for pattern in patterns:
        lines.append(f"## {pattern.get('pattern_type', 'unknown')}")
        lines.append(f"- severity: {pattern.get('severity', 'low')}")
        lines.append(f"- evidence_count: {pattern.get('evidence_count', 0)}")
        lines.append(f"- recommendation: {pattern.get('recommendation', '')}")
        lines.append(f"- memory_worthy: {bool(pattern.get('memory_worthy'))}")
        examples = pattern.get("examples", [])
        if isinstance(examples, list) and examples:
            lines.append("- examples:")
            for example in examples[:5]:
                lines.append(f"  - {json.dumps(example, ensure_ascii=False, separators=(',', ':'))}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _export_economy_rows(
    events: list[dict[str, Any]],
    summary: dict[str, Any],
    patterns: list[dict[str, Any]],
    *,
    format_value: str,
    output_path: str | None = None,
) -> dict[str, Any]:
    accepted = {"jsonl", "summary_markdown", "patterns_markdown", "all"}
    if format_value not in accepted:
        raise ValueError("format must be one of: jsonl, summary_markdown, patterns_markdown, all")

    written: dict[str, str] = {}
    base_output = Path(output_path).expanduser() if output_path else None
    if base_output is not None and format_value == "all":
        base_output.mkdir(parents=True, exist_ok=True)

    if format_value in {"jsonl", "all"}:
        path = (
            (base_output / "economy.jsonl") if base_output is not None and format_value == "all" else
            (base_output if base_output is not None and format_value == "jsonl" else thrift_export_jsonl_path())
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
        written["jsonl"] = str(path)

    if format_value in {"summary_markdown", "all"}:
        path = (
            (base_output / "economy_summary.md") if base_output is not None and format_value == "all" else
            (base_output if base_output is not None and format_value == "summary_markdown" else thrift_export_summary_md_path())
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_render_summary_markdown(summary), encoding="utf-8")
        written["summary_markdown"] = str(path)

    if format_value in {"patterns_markdown", "all"}:
        path = (
            (base_output / "waste_patterns.md") if base_output is not None and format_value == "all" else
            (base_output if base_output is not None and format_value == "patterns_markdown" else thrift_export_patterns_md_path())
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_render_patterns_markdown(patterns), encoding="utf-8")
        written["patterns_markdown"] = str(path)

    if thrift_store() == "sqlite":
        try:
            with _sqlite_session() as conn:
                _sqlite_ensure_schema_once(conn)
                _sqlite_set_meta(conn, "last_export_at", now_iso())
        except Exception:
            pass
    return written


def _promote_patterns_to_handoff(patterns: list[dict[str, Any]]) -> dict[str, Any]:
    path = thrift_mnemo_handoff_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_hashes: set[str] = set()
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(row, dict):
                        text_hash = str(row.get("text_hash", "")).strip()
                        if text_hash:
                            existing_hashes.add(text_hash)
        except OSError:
            pass
    promoted_count = 0
    skipped_duplicates = 0
    with path.open("a", encoding="utf-8") as handle:
        for pattern in patterns:
            if not bool(pattern.get("memory_worthy")):
                continue
            text = str(pattern.get("suggested_memory_text", "")).strip()
            if not text:
                continue
            text_hash = hashlib.sha1(text.encode("utf-8")).hexdigest()
            if text_hash in existing_hashes:
                skipped_duplicates += 1
                continue
            handle.write(
                json.dumps(
                    {
                        "ts": now_iso(),
                        "source": "thrift",
                        "kind": "economy_pattern",
                        "pattern_type": str(pattern.get("pattern_type", "")),
                        "evidence_count": int(pattern.get("evidence_count", 0) or 0),
                        "text": text,
                        "text_hash": text_hash,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                + "\n"
            )
            existing_hashes.add(text_hash)
            promoted_count += 1
    return {
        "promoted_count": promoted_count,
        "skipped_duplicates": skipped_duplicates,
        "handoff_path": str(path),
    }


def prune_economy_events(dry_run: bool = True) -> dict[str, Any]:
    retention_raw = os.environ.get("THRIFT_RETENTION_DAYS", "").strip()
    max_events_raw = os.environ.get("THRIFT_MAX_EVENTS", "").strip()
    retention_days = int(retention_raw) if retention_raw.isdigit() else None
    max_events = int(max_events_raw) if max_events_raw.isdigit() else None
    if thrift_store() != "sqlite":
        return {"backend": thrift_store(), "dry_run": dry_run, "prunable_count": 0, "deleted_count": 0, "reason": "sqlite_only"}
    if retention_days is None and max_events is None:
        return {"backend": "sqlite", "dry_run": dry_run, "prunable_count": 0, "deleted_count": 0, "reason": "no_retention_config"}
    with _sqlite_session() as conn:
        _sqlite_ensure_schema_once(conn)
        _sqlite_import_legacy_jsonl_if_needed(conn)
        rows = conn.execute("SELECT id, ts FROM economy_events ORDER BY ts DESC, id DESC").fetchall()
        keep_ids: set[str] = set()
        if max_events is not None and max_events > 0:
            for row in rows[:max_events]:
                keep_ids.add(str(row["id"]))
        cutoff = None
        if retention_days is not None and retention_days > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        delete_ids: list[str] = []
        for row in rows:
            event_id = str(row["id"])
            ts = parse_time(row["ts"])
            too_old = cutoff is not None and (ts is None or ts < cutoff)
            over_cap = bool(max_events is not None and max_events > 0 and event_id not in keep_ids)
            if too_old or over_cap:
                delete_ids.append(event_id)
        deleted = 0
        if not dry_run and delete_ids:
            placeholders = ",".join("?" for _ in delete_ids)
            conn.execute(f"DELETE FROM economy_events WHERE id IN ({placeholders})", tuple(delete_ids))
            deleted = len(delete_ids)
    return {
        "backend": "sqlite",
        "dry_run": dry_run,
        "retention_days": retention_days,
        "max_events": max_events,
        "prunable_count": len(delete_ids),
        "deleted_count": deleted,
    }


def startup_maintenance() -> None:
    if thrift_store() != "sqlite":
        return
    retention_raw = os.environ.get("THRIFT_RETENTION_DAYS", "").strip()
    max_events_raw = os.environ.get("THRIFT_MAX_EVENTS", "").strip()
    if not retention_raw and not max_events_raw:
        return
    try:
        prune_economy_events(dry_run=False)
    except Exception:
        pass


def cost_report(args: dict[str, Any]) -> dict[str, Any]:
    mode = str(args.get("mode", "summary")).strip().lower() or "summary"
    if mode not in {"summary", "recent", "patterns", "export", "maintenance"}:
        return tool_error("mode must be one of: summary, recent, patterns, export, maintenance")
    recent_limit = parse_positive_int(args.get("recent"), 25, minimum=1, maximum=200)
    events = _events_filtered({**args, "_sql_limit": recent_limit} if mode == "recent" else args)
    summary = _cost_summary_payload(events)
    patterns = _detect_waste_patterns(events)

    if mode == "summary":
        start = _report_window_start(args.get("since"))
        now = datetime.now(timezone.utc)
        summary["total_calls"] = summary["total_events"]
        summary["window"] = str(args.get("since", "session") or "session")
        summary["from_ts"] = start.strftime("%Y-%m-%dT%H:%M:%SZ")
        summary["to_ts"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        summary["include_archive"] = parse_bool(args.get("include_archive"), False)
        group_by = str(args.get("group_by", "")).strip().lower()
        if group_by in {"tool", "day"}:
            groups: list[dict[str, Any]] = []
            grouped: dict[str, dict[str, int]] = {}
            for event in events:
                key = _event_value(event, "tool") if group_by == "tool" else _event_value(event, "ts")[:10]
                if not key:
                    key = "unknown"
                bucket = grouped.setdefault(key, {"calls": 0, "est_tokens": 0})
                bucket["calls"] += 1
                bucket["est_tokens"] += int(event.get("est_tokens", 0) or 0)
            for key, value in grouped.items():
                groups.append({group_by: key, "calls": value["calls"], "est_tokens": value["est_tokens"]})
            groups.sort(key=lambda item: (int(item["est_tokens"]), str(item.get(group_by, ""))), reverse=(group_by == "tool"))
            summary["groups"] = groups
        summary["mode"] = "summary"
        lines = [
            f"Cost summary ({len(events)} event(s))",
            f"Backend: {summary['backend']}",
            f"Estimated tokens: {summary['total_est_tokens']}",
            f"Errors: {summary['error_count']}, warnings: {summary['warning_count']}",
        ]
        for item in summary.get("recommendations", [])[:5]:
            lines.append(f"- {item}")
        return text_result("\n".join(lines), summary)

    if mode == "recent":
        selected = list(reversed(events[-recent_limit:]))
        payload_events = [
            {
                "id": _event_value(event, "id"),
                "ts": _event_value(event, "ts"),
                "tool": _event_value(event, "tool"),
                "target": _event_value(event, "target"),
                "path": _event_value(event, "path"),
                "est_tokens": int(event.get("est_tokens", 0) or 0),
                "success": int(event.get("success", 1) or 1),
                "warnings": event.get("warnings", []),
            }
            for event in selected
        ]
        return text_result(
            f"Recent economy events: {len(payload_events)} (limit {recent_limit})",
            {
                "backend": thrift_store(),
                "mode": "recent",
                "recent_limit": recent_limit,
                "events": payload_events,
            },
        )

    if mode == "patterns":
        promote = parse_bool(args.get("promote"), False)
        payload = {
            "backend": thrift_store(),
            "mode": "patterns",
            "patterns": patterns,
            "pattern_count": len(patterns),
            "suggested_memory_texts": [
                str(item.get("suggested_memory_text", ""))
                for item in patterns
                if str(item.get("suggested_memory_text", "")).strip()
            ],
            "promoted_count": 0,
            "skipped_duplicates": 0,
            "handoff_path": str(thrift_mnemo_handoff_path()),
        }
        if promote:
            try:
                payload.update(_promote_patterns_to_handoff(patterns))
            except Exception as exc:
                payload["promote_error"] = str(exc)
        warning_lines = [f"{item['pattern_type']} ({item['severity']}) x{item['evidence_count']}" for item in patterns[:8]]
        text = "No waste patterns detected." if not warning_lines else "Waste patterns:\n" + "\n".join(f"- {line}" for line in warning_lines)
        return text_result(text, payload)

    if mode == "export":
        format_value = str(args.get("format", "all")).strip().lower() or "all"
        output_path = None
        output_path_raw = str(args.get("output_path", "")).strip()
        if output_path_raw:
            resolved_output = resolve_output_path(output_path_raw)
            if isinstance(resolved_output, str):
                return tool_structured_error(resolved_output, "output_path_escapes_workspace")
            output_path = str(resolved_output)
        try:
            written = _export_economy_rows(events, summary, patterns, format_value=format_value, output_path=output_path)
        except ValueError as exc:
            return tool_error(str(exc))
        return text_result(
            f"Export complete ({format_value}).",
            {
                "backend": thrift_store(),
                "mode": "export",
                "format": format_value,
                "written": written,
                "total_events": len(events),
            },
        )

    action = str(args.get("action", "prune")).strip().lower() or "prune"
    if action != "prune":
        return tool_error("maintenance action must be: prune")
    dry_run = parse_bool(args.get("dry_run"), True)
    payload = prune_economy_events(dry_run=dry_run)
    payload["mode"] = "maintenance"
    return text_result(
        f"Maintenance prune {'dry-run' if dry_run else 'applied'}: {payload.get('prunable_count', 0)} candidate event(s).",
        payload,
    )


def _heuristic_loop_decision(events: list[dict[str, Any]]) -> dict[str, Any]:
    if not events:
        return {
            "triggered": False,
            "reason": "no events in selected window",
            "repetition_score": 0.0,
            "repeated_count": 0,
            "unique_targets": 0,
        }
    pairs = [(_event_value(event, "tool"), _event_value(event, "target") or _event_value(event, "path")) for event in events]
    counts = Counter(pair for pair in pairs if pair[0] and pair[1])
    repeated_count = max(counts.values()) if counts else 0
    unique_targets = len({target for _, target in counts.keys()})
    repetition_score = float(repeated_count) / float(max(1, len(events)))
    triggered = repeated_count >= 5 and repetition_score >= 0.6
    reason = "repeated target loop detected" if triggered else "no strong repeated-target loop detected"
    return {
        "triggered": triggered,
        "reason": reason,
        "repetition_score": round(repetition_score, 3),
        "repeated_count": repeated_count,
        "unique_targets": unique_targets,
    }


def economy_salience_check(args: dict[str, Any]) -> dict[str, Any]:
    recent = parse_positive_int(args.get("recent"), 50, minimum=1, maximum=2000)
    path_filter = None
    if "path" in args and args.get("path") is not None:
        raw_path = str(args.get("path", "")).strip()
        if raw_path:
            resolved = resolve_workspace_file(raw_path)
            if isinstance(resolved, str):
                return tool_error(resolved)
            root, resolved_path = resolved
            path_filter = safe_relative(resolved_path, root)

    if thrift_store() == "sqlite":
        events = read_economy_rows_sql(limit=recent)
    else:
        events = read_economy_rows(include_archive=parse_bool(args.get("include_archive"), False))
    if path_filter is not None:
        events = [
            event
            for event in events
            if (_event_value(event, "path") == path_filter or _event_value(event, "target") == path_filter)
        ]
    events = events[-recent:]
    if not events and _FILE_WINDOW_HISTORY:
        synthetic = []
        for item in _FILE_WINDOW_HISTORY[-recent:]:
            target = str(item.get("target", "")).strip()
            if path_filter is not None and target != path_filter:
                continue
            synthetic.append(
                {
                    "id": "",
                    "ts": str(item.get("ts", now_iso())),
                    "tool": str(item.get("tool", "")),
                    "target": target,
                    "path": target,
                    "est_tokens": int(item.get("tokens", 0) or 0),
                    "success": 1,
                    "error": "",
                    "warnings": [],
                }
            )
        events = synthetic
    salience, reason = load_optional_agent_salience()

    action_events = []
    if salience is not None:
        for event in events:
            action_events.append(
                salience.ActionEvent(
                    tool=_event_value(event, "tool"),
                    target=_event_value(event, "target") or _event_value(event, "path"),
                    detail=_event_value(event, "error"),
                    tokens=int(event.get("est_tokens", 0) or 0),
                )
            )
    heuristic = _heuristic_loop_decision(events)
    loop_decision = heuristic
    warnings: list[str] = []
    if salience is not None:
        try:
            decision = salience.detect_repeated_target_loop(action_events, threshold=0.60, min_count=3)
            loop_decision = salience_loop_decision_payload(decision)
        except Exception:
            loop_decision = heuristic
    if loop_decision.get("triggered"):
        warnings.append(str(loop_decision.get("reason", "repeated target loop detected")))
        recommendation = (
            "Repeated pattern detected; use rank_files/find_files/grep_text before repeated file_window calls."
        )
    else:
        recommendation = "No strong repeated-target loop detected in the selected window."

    counts = Counter(
        (_event_value(event, "tool"), _event_value(event, "target") or _event_value(event, "path"))
        for event in events
        if (_event_value(event, "tool") and (_event_value(event, "target") or _event_value(event, "path")))
    )
    repeated_targets = [
        {"tool": tool, "target": target, "count": count}
        for (tool, target), count in sorted(counts.items(), key=lambda item: (item[1], item[0][0], item[0][1]), reverse=True)
    ]

    suggested_memory_text = ""
    if loop_decision.get("triggered"):
        top = repeated_targets[0] if repeated_targets else {"tool": "", "target": "", "count": 0}
        suggested_memory_text = (
            f"Economy pattern: repeated {top.get('tool')} on '{top.get('target')}' "
            f"({top.get('count')} calls). Recommendation: {recommendation}"
        )

    structured: dict[str, Any] = {
        "backend": thrift_store(),
        "events_considered": len(events),
        "repeated_targets": repeated_targets,
        "loop_decision": loop_decision,
        "warnings": warnings,
        "recommendation": recommendation,
        "available": salience is not None,
        "salience_reason": None if salience is not None else reason,
        "suggested_memory_text": suggested_memory_text,
    }
    if path_filter is not None:
        structured["path"] = path_filter
    lines = [
        f"Economy salience diagnostics over {len(events)} event(s).",
        f"Loop triggered: {bool(loop_decision.get('triggered', False))}",
        recommendation,
    ]
    if warnings:
        lines.append("Warnings: " + "; ".join(warnings))
    if salience is None and reason:
        lines.append(f"Agent-salience unavailable: {reason}")
    return text_result("\n".join(lines), structured)


def language_for_ext(ext: str) -> str:
    for language, exts in LANGUAGE_MAP.items():
        if ext in exts:
            return language
    return "Other"


def workspace_info(args: dict[str, Any]) -> dict[str, Any]:
    resolved_root = resolve_root(args.get("root"))
    if isinstance(resolved_root, str):
        return tool_error(resolved_root)
    root = resolved_root
    key = str(root)
    ttl = workspace_ttl_seconds()
    cached = _WORKSPACE_CACHE.get(key)
    now = time.monotonic()
    if cached is not None and ttl > 0 and now - cached[0] < ttl:
        payload = dict(cached[1])
        payload["cache_hit"] = True
        return text_result(render_workspace_info(payload), payload)

    by_lang: dict[str, dict[str, int]] = {}
    top_dirs: dict[str, dict[str, int]] = {}
    total_files = 0
    total_bytes = 0
    files, scan_info = iter_workspace_files(root, None)
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        total_files += 1
        total_bytes += stat.st_size
        language = language_for_ext(path.suffix.lower())
        lang = by_lang.setdefault(language, {"files": 0, "bytes": 0})
        lang["files"] += 1
        lang["bytes"] += stat.st_size
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            parts = path.parts
        if parts:
            first = parts[0] if len(parts) > 1 else "."
            item = top_dirs.setdefault(first, {"files": 0, "bytes": 0})
            item["files"] += 1
            item["bytes"] += stat.st_size
    payload = {
        "root": str(root),
        "total_files": total_files,
        "total_bytes": total_bytes,
        "by_language": sorted(
            [{"language": key, **value} for key, value in by_lang.items()],
            key=lambda item: int(item["bytes"]),
            reverse=True,
        ),
        "top_dirs": sorted(
            [{"dir": key, **value} for key, value in top_dirs.items()],
            key=lambda item: int(item["bytes"]),
            reverse=True,
        )[:10],
        "cache_hit": False,
        "warnings": scan_info.get("warnings", []),
        "skipped_files": scan_info.get("skipped_files", 0),
        "scanned_bytes": scan_info.get("scanned_bytes", 0),
    }
    _WORKSPACE_CACHE[key] = (time.monotonic(), dict(payload))
    return text_result(render_workspace_info(payload), payload)


def render_workspace_info(payload: dict[str, Any]) -> str:
    lines = [
        f"Workspace: {payload['root']}",
        f"Files: {payload['total_files']}",
        f"Bytes: {payload['total_bytes']}",
    ]
    for item in payload.get("by_language", [])[:10]:
        lines.append(f"- {item['language']}: {item['files']} file(s), {item['bytes']} bytes")
    return "\n".join(lines)


def _result_text_size(result: dict[str, Any]) -> int:
    content = result.get("content")
    if not isinstance(content, list):
        return 0
    total = 0
    for item in content:
        if isinstance(item, dict):
            total += len(str(item.get("text", "")))
    return total


def tool_log_metadata(name: str, args: dict[str, Any], result: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    structured = result.get("structuredContent")
    structured_dict = structured if isinstance(structured, dict) else {}
    warnings = structured_dict.get("warnings")
    warnings_list = [str(item) for item in warnings] if isinstance(warnings, list) else []
    details: dict[str, Any] = {
        "target": _infer_target_from_args(args),
        "path": _infer_path_from_args(args),
        "profile": str(structured_dict.get("profile", "") or resolve_profile(args.get("profile"))),
        "chars": int(structured_dict.get("chars", 0) or 0),
        "result_size": _result_text_size(result),
        "cache_hit": bool(structured_dict.get("cache_hit", False)),
        "warnings": warnings_list,
    }
    if result.get("isError"):
        text = ""
        if result.get("content"):
            text = str(result["content"][0].get("text", ""))
        details["error"] = text[:500]
        return 0, details

    if name == "count_tokens":
        details["chars"] = int(structured_dict.get("chars", details["chars"]) or 0)
        return int(structured_dict.get("tokens", 0) or 0), details
    if name == "rank_files":
        ranked = structured_dict.get("ranked", [])
        budget = structured_dict.get("budget_tokens")
        if isinstance(ranked, list) and ranked and budget is not None:
            fitting = [item for item in ranked if isinstance(item, dict) and item.get("fits_budget")]
            tokens = int(fitting[-1].get("cumulative_tokens", 0)) if fitting else 0
        elif isinstance(ranked, list) and ranked:
            first = ranked[0] if isinstance(ranked[0], dict) else {}
            tokens = int(first.get("est_tokens", 0) or 0)
        else:
            tokens = 0
        return tokens, details
    if name == "plan_context":
        details["target"] = str(args.get("task", ""))[:240]
        return int(structured_dict.get("total_planned_tokens", 0) or 0), details
    if name == "file_window":
        details["path"] = str(structured_dict.get("path", details["path"]))
        details["target"] = details["path"]
        return int(structured_dict.get("est_tokens", 0) or 0), details
    if name == "compress_log":
        details["chars"] = int(structured_dict.get("compressed_chars", details["chars"]) or 0)
        return int(structured_dict.get("compressed_est_tokens", 0) or 0), details
    if name == "classify_task":
        return 10, details
    if name == "cost_report":
        details["target"] = str(structured_dict.get("mode", "") or "summary")
        return 0, details
    if name == "workspace_info":
        details["cache_hit"] = bool(structured_dict.get("cache_hit", False))
        return 0, details
    if name == "find_files":
        return int(structured_dict.get("est_tokens", 1) or 1), details
    if name == "grep_text":
        return int(structured_dict.get("est_tokens", 0) or 0), details
    if name == "economy_salience_check":
        return 0, details
    return 0, details


TOOLS = [
    {
        "name": "count_tokens",
        "title": "Estimate Token Cost",
        "description": (
            "Estimate token cost of text or files using a per-model heuristic. "
            "The files array accepts file paths only (not directories); use workspace_info for directory totals."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Workspace-relative or workspace-contained file paths. Directory paths are rejected.",
                },
                "profile": {"type": "string", "enum": list(PROFILES)},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "rank_files",
        "title": "Rank Files By Task Relevance",
        "description": "Rank workspace files by relevance to a task, with cumulative token cost.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string"},
                "budget_tokens": {"type": "integer", "minimum": 1, "maximum": 1000000},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "root": {"type": "string"},
                "profile": {"type": "string", "enum": list(PROFILES)},
            },
            "required": ["task"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "plan_context",
        "title": "Plan Context Reads",
        "description": "Build an ordered context-read plan for a task and token budget using existing ranking heuristics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Task or problem description to plan context for."},
                "budget_tokens": {"type": "integer", "description": "Required token budget for the planned reads."},
                "top_k": {"type": "integer", "description": "Optional maximum number of ranked files to consider."},
                "root": {"type": "string", "description": "Optional workspace-relative root override."},
                "profile": {"type": "string", "enum": list(PROFILES)},
            },
            "required": ["task", "budget_tokens"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "find_files",
        "title": "Find Files By Pattern",
        "description": "Find workspace files by path/name pattern with bounded, deterministic results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "root": {"type": "string"},
                "regex": {"type": "boolean", "default": False},
                "case_sensitive": {"type": "boolean", "default": False},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 50},
                "include_dirs": {"type": "boolean", "default": False},
                "include_hidden": {"type": "boolean", "description": "When true, include hidden files and dot-directories except .git."},
            },
            "required": ["pattern"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "grep_text",
        "title": "Search Text In Workspace",
        "description": (
            "Search text inside workspace files with bounded matches and optional context. "
            "Use grep_text and find_files before broad file_window reads."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "root": {"type": "string"},
                "include_globs": {"type": "array", "items": {"type": "string"}},
                "exclude_globs": {"type": "array", "items": {"type": "string"}},
                "case_sensitive": {"type": "boolean", "default": False},
                "regex": {"type": "boolean", "default": False},
                "max_files": {"type": "integer", "minimum": 1, "maximum": 100000},
                "max_matches": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 50},
                "context_lines": {"type": "integer", "minimum": 0, "maximum": 5, "default": 0},
                "max_file_bytes": {"type": "integer", "minimum": 1, "maximum": 20971520},
                "include_hidden": {"type": "boolean", "description": "When true, include hidden files and dot-directories except .git."},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "file_window",
        "title": "Read A Window Of A File",
        "description": (
            "Read a bounded slice of a file. Use either `line`+`radius`, `symbol`+`radius`, "
            "or explicit `start_line` with `end_line`/`num_lines`. Use `line: 1` or "
            "`start_line: 1` to read from the beginning. Prefer one or two targeted "
            "windows per file; do not reconstruct whole files through repeated windows."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace-relative or workspace-contained file path."},
                "line": {"type": "integer", "minimum": 1, "description": "Target line number. Use 1 for the start of a file."},
                "symbol": {"type": "string", "description": "Target symbol name when a line number is not known."},
                "start_line": {"type": "integer", "minimum": 1, "description": "First line of an explicit range."},
                "end_line": {"type": "integer", "minimum": 1, "description": "Last line of an explicit range."},
                "num_lines": {"type": "integer", "minimum": 1, "maximum": 400, "description": "Number of lines to read when start_line is provided without end_line."},
                "whole_symbol": {
                    "type": "boolean",
                    "description": "With symbol: return the full definition span instead of a radius window.",
                },
                "radius": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 20,
                    "description": "Lines to include before and after the target line or symbol.",
                },
            },
            "required": ["path"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "compress_log",
        "title": "Compress A Log Or Trace",
        "description": "Compress logs, stack traces, test output, or build output to a token budget.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "target_tokens": {"type": "integer", "minimum": 50, "maximum": 100000, "default": 2000},
                "strategy": {
                    "type": "string",
                    "enum": ["auto", "stack_trace", "test_output", "build_log", "generic", "diff"],
                    "default": "auto",
                },
                "keep_patterns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional regex patterns whose matching lines should be preserved if possible.",
                },
            },
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "classify_task",
        "title": "Classify Task Complexity",
        "description": "Classify a task description into a complexity bucket and suggest a model tier.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "cost_report",
        "title": "Cost Report",
        "description": (
            "Report economy telemetry. mode supports summary, recent, patterns, export, and maintenance. "
            "Accepted export formats: jsonl, summary_markdown, patterns_markdown, all."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "Accepted values: summary, recent, patterns, export, maintenance. Default: summary."},
                "recent": {"type": "integer", "description": "Recent mode: 1-200, default 25."},
                "tool": {"type": "string", "description": "Optional tool filter."},
                "path": {"type": "string", "description": "Optional path/target filter."},
                "run_id": {"type": "string", "description": "Optional run id filter."},
                "since": {"type": "string", "description": "Accepted values: session, day, week, all, or ISO timestamp. Default: session."},
                "group_by": {"type": "string", "description": "Compatibility grouping for summary mode: tool or day."},
                "format": {"type": "string", "description": "Export mode values: jsonl, summary_markdown, patterns_markdown, all."},
                "output_path": {"type": "string", "description": "Optional export path or directory for format=all."},
                "promote": {"type": "boolean", "description": "Patterns mode: append memory-worthy suggestions to state/thrift/mnemo_handoff.jsonl for manual Mnemo review."},
                "action": {"type": "string", "description": "Maintenance mode action: prune."},
                "dry_run": {"type": "boolean", "description": "Maintenance prune uses dry-run by default."},
                "include_archive": {"type": "boolean", "description": "JSONL backend only: include archive rows when true."},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "workspace_info",
        "title": "Workspace Info",
        "description": "Return language breakdown, top directories, and file counts for the workspace.",
        "inputSchema": {"type": "object", "properties": {"root": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "economy_salience_check",
        "title": "Economy Salience Check",
        "description": (
            "Optional salience diagnostics over recent tool activity to highlight repeated target loops. "
            "Diagnostics are additive warnings only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "recent": {"type": "integer", "description": "Optional. Range 1-2000, default 50."},
                "path": {"type": "string", "description": "Optional workspace path filter."},
                "include_archive": {"type": "boolean", "description": "JSONL backend only: include archive rows when true."},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
]


THRIFT_ACTIONS = tuple(str(tool.get("name", "")) for tool in TOOLS)

GATEWAY_TOOL = {
    "name": "thrift",
    "title": "Thrift Context-Economy Gateway",
    "description": (
        "Thrift context-economy gateway. Use action with params to call: "
        "workspace_info, find_files, grep_text, rank_files, plan_context, file_window, compress_log, "
        "count_tokens, classify_task, cost_report, or economy_salience_check. "
        "This gateway keeps all Thrift functionality available through one Copilot-visible MCP tool."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "description": "Required action name. Supported actions: " + ", ".join(THRIFT_ACTIONS) + ".",
            },
            "params": {
                "type": "object",
                "description": "Optional action parameters. Omit when not needed.",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True},
}


def exposed_tools(profile: str | None = None) -> list[dict[str, Any]]:
    """Return the public MCP surface. Thrift now exposes one gateway tool."""
    return [GATEWAY_TOOL]


def copilot_safe_tools(profile: str | None = None) -> list[dict[str, Any]]:
    base_tools = exposed_tools(profile)
    tools: list[dict[str, Any]] = []
    for tool in base_tools:
        entry = dict(tool)
        raw_schema = tool.get("inputSchema", {})
        entry["inputSchema"] = copilot_safe_input_schema(raw_schema if isinstance(raw_schema, dict) else {})
        tools.append(entry)
    return tools


HANDLERS = {
    "count_tokens": count_tokens,
    "rank_files": rank_files,
    "plan_context": plan_context,
    "find_files": find_files,
    "grep_text": grep_text,
    "file_window": file_window,
    "compress_log": compress_log,
    "classify_task": classify_task,
    "cost_report": cost_report,
    "workspace_info": workspace_info,
    "economy_salience_check": economy_salience_check,
}


def thrift_gateway(arguments: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    action = str(arguments.get("action", "") or "").strip()
    params = arguments.get("params") or {}
    if not isinstance(params, dict):
        result = tool_structured_error(
            "params must be an object when provided",
            "invalid_params",
            {"available_actions": list(THRIFT_ACTIONS)},
        )
        return action or "thrift", {}, result
    if action not in HANDLERS:
        result = tool_structured_error(
            f"Unknown thrift action: {action or '<missing>'}",
            "unknown_action",
            {"available_actions": list(THRIFT_ACTIONS)},
        )
        return action or "thrift", params, result
    try:
        result = HANDLERS[action](params)
    except Exception as exc:
        result = tool_error(f"{type(exc).__name__}: {exc}")
    return action, params, result


def send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def ok(request_id: Any, result: dict[str, Any]) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


def rpc_error(request_id: Any, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def handle_request(message: dict[str, Any]) -> None:
    global _SHOULD_EXIT

    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params") or {}

    if request_id is None:
        return

    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        ok(
            request_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "title": SERVER_TITLE, "version": SERVER_VERSION},
                "instructions": (
                    "Use the thrift gateway tool with action and params. Supported actions: "
                    "workspace_info, find_files, grep_text, rank_files, plan_context, file_window, compress_log, "
                    "count_tokens, classify_task, cost_report, and economy_salience_check. "
                    "Examples: thrift action=count_tokens params={files:[...]}; thrift action=file_window "
                    "params={path, line or symbol}. Use find_files/grep_text/rank_files or workspace_info before many reads; "
                    "avoid reconstructing whole files through repeated windows."
                ),
            },
        )
        return

    if method == "shutdown":
        ok(request_id, {})
        _SHOULD_EXIT = True
        return

    if method == "tools/list":
        ok(request_id, {"tools": copilot_safe_tools()})
        return

    if method == "tools/call":
        if not isinstance(params, dict):
            rpc_error(request_id, -32602, "Invalid tools/call params")
            return
        name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            rpc_error(request_id, -32602, "Tool arguments must be an object")
            return
        if name != "thrift":
            rpc_error(request_id, -32602, f"Unknown tool: {name}")
            return
        action, action_args, result = thrift_gateway(args)
        est_tokens, details = tool_log_metadata(action, action_args, result)
        append_economy_log(action, action_args, est_tokens, details)
        ok(request_id, result)
        return

    if method == "ping":
        ok(request_id, {})
        return

    rpc_error(request_id, -32601, f"Method not found: {method}")


def main() -> int:
    global _SHOULD_EXIT
    _SHOULD_EXIT = False
    startup_maintenance()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            rpc_error(None, -32700, f"Parse error: {exc}")
            continue
        if isinstance(message, list):
            for item in message:
                if isinstance(item, dict):
                    handle_request(item)
                if _SHOULD_EXIT:
                    break
        elif isinstance(message, dict):
            handle_request(message)
        else:
            rpc_error(None, -32600, "Invalid request")
        if _SHOULD_EXIT:
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
