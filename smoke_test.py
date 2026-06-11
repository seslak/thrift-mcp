#!/usr/bin/env python3
"""End-to-end smoke test for the thrift MCP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SERVER = ROOT / "server.py"


def rpc(proc: subprocess.Popen[str], request: dict) -> dict:
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(json.dumps(request, separators=(",", ":")) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("server closed stdout")
    return json.loads(line)


def call_tool(proc: subprocess.Popen[str], request_id: int, action: str, arguments: dict) -> dict:
    return rpc(
        proc,
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": "thrift", "arguments": {"action": action, "params": arguments}},
        },
    )


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        workspace = root / "repo"
        log_dir = root / "thrift"
        workspace.mkdir()
        log_dir.mkdir()
        (workspace / "auth.py").write_text(
            "def authenticate(user):\n    return bool(user)\n",
            encoding="utf-8",
        )
        (workspace / "README.md").write_text("auth middleware notes\n", encoding="utf-8")
        env = dict(os.environ)
        env["THRIFT_STORE"] = "sqlite"
        env["THRIFT_STATE_DIR"] = str(log_dir)
        env["THRIFT_SQLITE_FILE"] = str(log_dir / "thrift.sqlite")
        env["THRIFT_LOG_DIR"] = str(log_dir)
        env["THRIFT_WORKSPACE_ROOT"] = str(workspace)
        proc = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            init = rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            tools = rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            counted = call_tool(proc, 3, "count_tokens", {"text": "hello world"})
            found = call_tool(proc, 4, "find_files", {"pattern": "auth"})
            grepped = call_tool(proc, 5, "grep_text", {"query": "authenticate"})
            ranked = call_tool(proc, 6, "rank_files", {"task": "auth middleware", "budget_tokens": 1000})
            planned = call_tool(proc, 7, "plan_context", {"task": "auth middleware", "budget_tokens": 1000})
            window = call_tool(proc, 8, "file_window", {"path": "auth.py", "symbol": "authenticate", "radius": 1})
            compressed = call_tool(
                proc,
                9,
                "compress_log",
                {"text": "FAIL test_auth\n    assertion details\nPASS test_other\n", "strategy": "auto"},
            )
            diffed = call_tool(
                proc,
                10,
                "compress_log",
                {"text": "diff --git a/auth.py b/auth.py\n@@ -1 +1 @@\n-return False\n+return bool(user)\n", "strategy": "diff"},
            )
            classified = call_tool(proc, 11, "classify_task", {"text": "rename a variable"})
            workspace_info = call_tool(proc, 12, "workspace_info", {})
            report = call_tool(proc, 13, "cost_report", {"since": "all"})
            shutdown = rpc(proc, {"jsonrpc": "2.0", "id": 14, "method": "shutdown"})
        finally:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=5)

    assert init["result"]["serverInfo"]["name"] == "thrift"
    assert [tool["name"] for tool in tools["result"]["tools"]] == ["thrift"]
    assert counted["result"]["structuredContent"]["tokens"] > 0
    assert found["result"]["structuredContent"]["results_count"] >= 1
    assert grepped["result"]["structuredContent"]["matches_count"] >= 1
    assert ranked["result"]["structuredContent"]["ranked"]
    assert planned["result"]["structuredContent"]["plan"]
    assert window["result"]["structuredContent"]["target_line"] == 1
    assert compressed["result"]["structuredContent"]["compressed_est_tokens"] > 0
    assert diffed["result"]["structuredContent"]["strategy_used"] == "diff"
    assert classified["result"]["structuredContent"]["complexity"] == "low"
    assert report["result"]["structuredContent"]["total_calls"] >= 10
    assert workspace_info["result"]["structuredContent"]["total_files"] >= 2
    assert shutdown["result"] == {}
    print("OK: thrift MCP server smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
