import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from importlib import import_module
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import salience_loader
import server


ENV_KEYS = [
    "THRIFT_STORE",
    "THRIFT_STATE_DIR",
    "THRIFT_SQLITE_FILE",
    "THRIFT_JSONL_MIRROR",
    "THRIFT_LOG_DIR",
    "THRIFT_LOG_CALLS",
    "THRIFT_LOG_ARCHIVE",
    "THRIFT_WORKSPACE_ROOT",
    "THRIFT_ALLOW_EXTERNAL_ROOTS",
    "THRIFT_DEFAULT_PROFILE",
    "THRIFT_SESSION_HOURS",
    "THRIFT_WORKSPACE_TTL_SECONDS",
    "THRIFT_MAX_FILES_SCANNED",
    "THRIFT_MAX_TOTAL_BYTES",
    "THRIFT_MAX_FILE_BYTES",
    "THRIFT_RETENTION_DAYS",
    "THRIFT_MAX_EVENTS",
    "THRIFT_MCP_PROFILE",
    "AGENT_SALIENCE_HOME",
]


class ThriftTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_env = {key: os.environ.get(key) for key in ENV_KEYS}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "repo"
        self.log_dir = self.root / "logs"
        self.workspace.mkdir()
        self.log_dir.mkdir()
        self.sqlite_file = self.log_dir / "thrift.sqlite"
        os.environ["THRIFT_STORE"] = "sqlite"
        os.environ["THRIFT_STATE_DIR"] = str(self.log_dir)
        os.environ["THRIFT_SQLITE_FILE"] = str(self.sqlite_file)
        os.environ.pop("THRIFT_JSONL_MIRROR", None)
        os.environ["THRIFT_WORKSPACE_ROOT"] = str(self.workspace)
        os.environ["THRIFT_LOG_DIR"] = str(self.log_dir)
        os.environ["THRIFT_LOG_CALLS"] = "1"
        os.environ.pop("THRIFT_LOG_ARCHIVE", None)
        os.environ.pop("THRIFT_DEFAULT_PROFILE", None)
        os.environ.pop("THRIFT_SESSION_HOURS", None)
        os.environ.pop("THRIFT_WORKSPACE_TTL_SECONDS", None)
        os.environ.pop("THRIFT_ALLOW_EXTERNAL_ROOTS", None)
        os.environ.pop("THRIFT_MAX_FILES_SCANNED", None)
        os.environ.pop("THRIFT_MAX_TOTAL_BYTES", None)
        os.environ.pop("THRIFT_MAX_FILE_BYTES", None)
        os.environ.pop("THRIFT_RETENTION_DAYS", None)
        os.environ.pop("THRIFT_MAX_EVENTS", None)
        os.environ.pop("THRIFT_MCP_PROFILE", None)
        os.environ.pop("AGENT_SALIENCE_HOME", None)
        server._WORKSPACE_CACHE.clear()
        server._FILE_WINDOW_COUNTS.clear()
        server._FILE_WINDOW_HISTORY.clear()
        if hasattr(server, "SQLITE_BOOTSTRAP_CACHE"):
            server.SQLITE_BOOTSTRAP_CACHE.clear()

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        server._WORKSPACE_CACHE.clear()
        server._FILE_WINDOW_COUNTS.clear()
        server._FILE_WINDOW_HISTORY.clear()
        if hasattr(server, "SQLITE_BOOTSTRAP_CACHE"):
            server.SQLITE_BOOTSTRAP_CACHE.clear()
        self.tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        path = self.workspace / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_log_rows(self, path: Path, rows: list[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, separators=(",", ":")) + "\n")

    def read_rows(self, path: Path) -> list[dict]:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class SalienceLoaderTests(ThriftTestCase):
    def make_fake_salience_home(self) -> Path:
        home = self.root / "salience_home"
        package_dir = home / "src" / "agent_salience"
        package_dir.mkdir(parents=True, exist_ok=True)
        (package_dir / "__init__.py").write_text(
            "__version__ = '0.0.test'\nTEST_MARKER = 'fake-loader'\n",
            encoding="utf-8",
        )
        return home

    def test_salience_loader_unavailable_returns_reason(self) -> None:
        os.environ.pop("AGENT_SALIENCE_HOME", None)
        with mock.patch("salience_loader.importlib.import_module", side_effect=ModuleNotFoundError("missing")):
            module, reason = salience_loader.load_optional_agent_salience()
        self.assertIsNone(module)
        self.assertIsNotNone(reason)
        assert reason is not None
        self.assertIn("AGENT_SALIENCE_HOME", reason)

    def test_salience_loader_imports_via_agent_salience_home(self) -> None:
        home = self.make_fake_salience_home()
        os.environ["AGENT_SALIENCE_HOME"] = str(home)
        sys.modules.pop("agent_salience", None)

        calls = {"count": 0}
        real_import = import_module

        def side_effect(name: str, package: str | None = None):
            if name == "agent_salience" and calls["count"] == 0:
                calls["count"] += 1
                raise ModuleNotFoundError("forced miss")
            return real_import(name, package=package)

        with mock.patch("salience_loader.importlib.import_module", side_effect=side_effect):
            module, reason = salience_loader.load_optional_agent_salience()
        self.assertIsNone(reason)
        self.assertIsNotNone(module)
        assert module is not None
        self.assertEqual(getattr(module, "TEST_MARKER", ""), "fake-loader")
        sys.modules.pop("agent_salience", None)

    def test_salience_loader_repeated_calls_do_not_duplicate_sys_path(self) -> None:
        home = self.make_fake_salience_home()
        os.environ["AGENT_SALIENCE_HOME"] = str(home)
        sys.modules.pop("agent_salience", None)
        target_path = str((home / "src").resolve())
        before = sys.path.count(target_path)

        calls = {"count": 0}
        real_import = import_module

        def side_effect(name: str, package: str | None = None):
            if name == "agent_salience" and calls["count"] == 0:
                calls["count"] += 1
                raise ModuleNotFoundError("forced miss")
            return real_import(name, package=package)

        with mock.patch("salience_loader.importlib.import_module", side_effect=side_effect):
            first, _ = salience_loader.load_optional_agent_salience()
            second, _ = salience_loader.load_optional_agent_salience()
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        after = sys.path.count(target_path)
        self.assertEqual(after, before + (0 if before else 1))
        sys.modules.pop("agent_salience", None)


class CountTokensTests(ThriftTestCase):
    def test_count_text_default_profile(self) -> None:
        result = server.count_tokens({"text": "hello world"})
        self.assertEqual(result["structuredContent"]["profile"], "balanced")
        self.assertGreater(result["structuredContent"]["tokens"], 0)

    def test_count_profile_env_default(self) -> None:
        os.environ["THRIFT_DEFAULT_PROFILE"] = "code"
        result = server.count_tokens({"text": "abcdef"})
        self.assertEqual(result["structuredContent"]["profile"], "code")

    def test_count_files_includes_missing_errors(self) -> None:
        path = self.write("a.py", "print('x')\n")
        result = server.count_tokens({"files": [str(path), str(self.workspace / "missing.py")]})
        rows = result["structuredContent"]["per_file"]
        self.assertEqual(len(rows), 2)
        self.assertIn("error", rows[1])

    def test_count_files_reads_relative_inside_workspace(self) -> None:
        self.write("a.py", "print('x')\n")
        result = server.count_tokens({"files": ["a.py"]})
        row = result["structuredContent"]["per_file"][0]
        self.assertNotIn("error", row)
        self.assertGreater(row["tokens"], 0)

    def test_count_files_reads_absolute_inside_workspace(self) -> None:
        path = self.write("a.py", "print('x')\n")
        result = server.count_tokens({"files": [str(path)]})
        row = result["structuredContent"]["per_file"][0]
        self.assertNotIn("error", row)
        self.assertGreater(row["tokens"], 0)

    def test_count_files_rejects_parent_escape(self) -> None:
        outside = self.root / "outside.txt"
        outside.write_text("secret\n", encoding="utf-8")
        result = server.count_tokens({"files": ["../outside.txt"]})
        row = result["structuredContent"]["per_file"][0]
        self.assertIn("path escapes workspace root", row["error"])

    def test_count_files_rejects_absolute_outside_workspace(self) -> None:
        outside = self.root / "outside.txt"
        outside.write_text("secret\n", encoding="utf-8")
        result = server.count_tokens({"files": [str(outside)]})
        row = result["structuredContent"]["per_file"][0]
        self.assertIn("path escapes workspace root", row["error"])

    def test_count_files_rejects_symlink_escape_when_supported(self) -> None:
        outside = self.root / "outside.txt"
        outside.write_text("secret\n", encoding="utf-8")
        link = self.workspace / "outside_link.txt"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        result = server.count_tokens({"files": ["outside_link.txt"]})
        row = result["structuredContent"]["per_file"][0]
        self.assertIn("path escapes workspace root", row["error"])

    def test_count_requires_text_or_files(self) -> None:
        self.assertTrue(server.count_tokens({})["isError"])

    def test_count_code_profile_more_tokens_than_gpt(self) -> None:
        text = "x" * 120
        code = server.count_tokens({"text": text, "profile": "code"})["structuredContent"]["tokens"]
        gpt = server.count_tokens({"text": text, "profile": "gpt"})["structuredContent"]["tokens"]
        self.assertGreater(code, gpt)

    def test_count_files_skips_large_file_with_warning(self) -> None:
        os.environ["THRIFT_MAX_FILE_BYTES"] = "10"
        self.write("large.txt", "x" * 20)
        result = server.count_tokens({"files": ["large.txt"]})
        row = result["structuredContent"]["per_file"][0]
        self.assertIn("THRIFT_MAX_FILE_BYTES", row["error"])
        self.assertTrue(result["structuredContent"]["warnings"])

    def test_count_files_max_total_bytes_limit(self) -> None:
        os.environ["THRIFT_MAX_TOTAL_BYTES"] = "15"
        self.write("a.txt", "a" * 10)
        self.write("b.txt", "b" * 10)
        result = server.count_tokens({"files": ["a.txt", "b.txt"]})
        rows = result["structuredContent"]["per_file"]
        self.assertNotIn("error", rows[0])
        self.assertIn("total byte limit", rows[1]["error"])

    def test_count_tokens_directory_only_returns_directory_not_supported(self) -> None:
        result = server.count_tokens({"files": ["."]})
        self.assertTrue(result["isError"])
        structured = result["structuredContent"]
        self.assertEqual(structured["error"], "directory_not_supported")
        self.assertIn("workspace_info", structured["message"])
        self.assertIn("directory", structured["message"])
        self.assertNotIn("PermissionError", result["content"][0]["text"])

    def test_count_tokens_mixed_file_and_directory_returns_warning_and_per_file_error(self) -> None:
        self.write("a.txt", "hello world\n")
        result = server.count_tokens({"files": ["a.txt", "."]})
        self.assertFalse(result["isError"])
        structured = result["structuredContent"]
        self.assertGreater(structured["tokens"], 0)
        rows = structured["per_file"]
        file_row = next(row for row in rows if row["path"] == "a.txt")
        dir_row = next(row for row in rows if row["path"] == ".")
        self.assertNotIn("error", file_row)
        self.assertEqual(dir_row.get("error_code"), "directory_not_supported")
        self.assertIn("workspace_info", dir_row["error"])
        self.assertTrue(any("workspace_info" in warning for warning in structured.get("warnings", [])))


class RankFilesTests(ThriftTestCase):
    def test_rank_files_scores_path_and_content(self) -> None:
        self.write("src/auth.py", "def authenticate(user):\n    return user\n")
        self.write("docs/readme.md", "authentication notes\n")
        result = server.rank_files({"task": "auth authenticate", "budget_tokens": 1000})
        ranked = result["structuredContent"]["ranked"]
        self.assertEqual(ranked[0]["path"], "src/auth.py")
        self.assertTrue(ranked[0]["fits_budget"])

    def test_rank_files_top_k_caps_results(self) -> None:
        for index in range(5):
            self.write(f"src/auth_{index}.py", "auth marker\n")
        result = server.rank_files({"task": "auth", "top_k": 2})
        self.assertEqual(len(result["structuredContent"]["ranked"]), 2)

    def test_rank_files_skips_dirs_dotfiles_and_extensions(self) -> None:
        self.write("node_modules/auth.py", "auth\n")
        self.write(".hidden.py", "auth\n")
        self.write("src/auth.bin", "auth\n")
        result = server.rank_files({"task": "auth"})
        self.assertEqual(result["structuredContent"]["total_indexed"], 0)

    def test_rank_files_large_file_skips_content_but_path_can_match(self) -> None:
        self.write("src/auth_large.py", "x" * (501 * 1024))
        result = server.rank_files({"task": "auth_large"})
        self.assertEqual(result["structuredContent"]["ranked"][0]["path"], "src/auth_large.py")

    def test_rank_files_profile_changes_estimate(self) -> None:
        self.write("src/auth.py", "auth\n" * 100)
        code = server.rank_files({"task": "auth", "profile": "code"})["structuredContent"]["ranked"][0]["est_tokens"]
        gpt = server.rank_files({"task": "auth", "profile": "gpt"})["structuredContent"]["ranked"][0]["est_tokens"]
        self.assertGreater(code, gpt)

    def test_rank_files_max_files_limit_visible(self) -> None:
        os.environ["THRIFT_MAX_FILES_SCANNED"] = "1"
        self.write("a.py", "auth\n")
        self.write("b.py", "auth\n")
        result = server.rank_files({"task": "auth", "top_k": 10})
        structured = result["structuredContent"]
        self.assertEqual(structured["total_indexed"], 1)
        self.assertTrue(any("max files" in warning for warning in structured["warnings"]))

    def test_rank_files_max_total_bytes_limit_visible(self) -> None:
        os.environ["THRIFT_MAX_TOTAL_BYTES"] = "15"
        self.write("a.py", "auth\n")
        self.write("b.py", "auth marker data\n")
        result = server.rank_files({"task": "auth", "top_k": 10})
        structured = result["structuredContent"]
        self.assertTrue(any("max total bytes" in warning for warning in structured["warnings"]))
        self.assertGreaterEqual(structured["skipped_files"], 1)


class RootSafetyTests(ThriftTestCase):
    def test_rank_files_default_workspace_root(self) -> None:
        self.write("auth.py", "auth\n")
        result = server.rank_files({"task": "auth"})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["ranked"][0]["path"], "auth.py")

    def test_rank_files_relative_subdirectory_inside_workspace(self) -> None:
        self.write("src/auth.py", "auth\n")
        result = server.rank_files({"task": "auth", "root": "src"})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["ranked"][0]["path"], "auth.py")

    def test_workspace_info_absolute_subdirectory_inside_workspace(self) -> None:
        subdir = self.workspace / "src"
        self.write("src/auth.py", "auth\n")
        result = server.workspace_info({"root": str(subdir)})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["total_files"], 1)

    def test_root_outside_workspace_rejected_by_default(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "auth.py").write_text("auth\n", encoding="utf-8")
        result = server.rank_files({"task": "auth", "root": str(outside)})
        self.assertTrue(result["isError"])
        self.assertIn("root escapes workspace root", result["content"][0]["text"])

    def test_root_outside_workspace_allowed_with_override(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "auth.py").write_text("auth\n", encoding="utf-8")
        os.environ["THRIFT_ALLOW_EXTERNAL_ROOTS"] = "yes"
        result = server.rank_files({"task": "auth", "root": str(outside)})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["ranked"][0]["path"], "auth.py")


class DirectSearchTests(ThriftTestCase):
    def test_grep_text_literal_search_finds_match(self) -> None:
        self.write("src/a.py", "def auth_user():\n    return True\n")
        result = server.grep_text({"query": "auth_user"})
        self.assertFalse(result["isError"])
        structured = result["structuredContent"]
        self.assertEqual(structured["matches_count"], 1)
        self.assertEqual(structured["matches"][0]["file"], "src/a.py")

    def test_grep_text_case_insensitive_and_sensitive(self) -> None:
        self.write("README.md", "Alpha line\nalpha line\n")
        insensitive = server.grep_text({"query": "ALPHA"})
        sensitive = server.grep_text({"query": "ALPHA", "case_sensitive": True})
        self.assertEqual(insensitive["structuredContent"]["matches_count"], 2)
        self.assertEqual(sensitive["structuredContent"]["matches_count"], 0)

    def test_grep_text_regex_search(self) -> None:
        self.write("logs.txt", "error 404\nerror 500\nok\n")
        result = server.grep_text({"query": r"error\s+\d+", "regex": True})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["matches_count"], 2)

    def test_grep_text_invalid_regex_returns_structured_error(self) -> None:
        result = server.grep_text({"query": "[abc", "regex": True})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["error"], "invalid_regex")

    def test_grep_text_context_lines_returns_before_after(self) -> None:
        self.write("notes.txt", "one\ntwo\nmatch line\nfour\nfive\n")
        result = server.grep_text({"query": "match line", "context_lines": 1})
        match = result["structuredContent"]["matches"][0]
        self.assertEqual(match["before"], ["two"])
        self.assertEqual(match["after"], ["four"])

    def test_grep_text_max_matches_limit_reports_warning(self) -> None:
        self.write("many.txt", "x\nx\nx\nx\n")
        result = server.grep_text({"query": "x", "max_matches": 2})
        structured = result["structuredContent"]
        self.assertEqual(structured["matches_count"], 2)
        self.assertTrue(structured["limit_reached"])
        self.assertTrue(any("max matches" in warning for warning in structured["warnings"]))

    def test_grep_text_oversized_file_skipped_with_warning(self) -> None:
        self.write("big.txt", "needle " * 20)
        result = server.grep_text({"query": "needle", "max_file_bytes": 10})
        self.assertEqual(result["structuredContent"]["matches_count"], 0)
        self.assertTrue(any("oversized" in warning for warning in result["structuredContent"]["warnings"]))

    def test_grep_text_binary_file_skipped(self) -> None:
        binary = self.workspace / "data.bin"
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"\x00\x01needle\x00")
        result = server.grep_text({"query": "needle"})
        self.assertEqual(result["structuredContent"]["matches_count"], 0)
        self.assertTrue(any("binary" in warning for warning in result["structuredContent"]["warnings"]))

    def test_grep_text_outside_workspace_root_rejected(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        result = server.grep_text({"query": "x", "root": str(outside)})
        self.assertTrue(result["isError"])
        self.assertIn("root escapes workspace root", result["content"][0]["text"])

    def test_grep_text_skips_generated_vendor_dirs(self) -> None:
        self.write("node_modules/lib.txt", "needle\n")
        self.write("src/lib.txt", "needle\n")
        result = server.grep_text({"query": "needle"})
        matches = result["structuredContent"]["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["file"], "src/lib.txt")

    def test_find_files_substring_search(self) -> None:
        self.write("src/server.py", "x\n")
        self.write("docs/notes.md", "x\n")
        result = server.find_files({"pattern": "server"})
        self.assertFalse(result["isError"])
        self.assertIn("src/server.py", result["structuredContent"]["matches"])

    def test_find_files_regex_search(self) -> None:
        self.write("src/auth_service.py", "x\n")
        self.write("src/cache_service.py", "x\n")
        result = server.find_files({"pattern": r".*auth_.*\.py$", "regex": True})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["matches"], ["src/auth_service.py"])

    def test_find_files_invalid_regex_returns_structured_error(self) -> None:
        result = server.find_files({"pattern": "[bad", "regex": True})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["error"], "invalid_regex")

    def test_find_files_max_results_limit(self) -> None:
        self.write("src/a_server.py", "x\n")
        self.write("src/b_server.py", "x\n")
        result = server.find_files({"pattern": "server", "max_results": 1})
        self.assertEqual(result["structuredContent"]["results_count"], 1)
        self.assertTrue(result["structuredContent"]["limit_reached"])

    def test_find_files_outside_workspace_root_rejected(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        result = server.find_files({"pattern": "x", "root": str(outside)})
        self.assertTrue(result["isError"])
        self.assertIn("root escapes workspace root", result["content"][0]["text"])

    def test_find_files_include_dirs(self) -> None:
        self.write("src/module/file.py", "x\n")
        result = server.find_files({"pattern": "module", "include_dirs": True})
        self.assertIn("src/module", result["structuredContent"]["matches"])


class FileWindowTests(ThriftTestCase):
    def local_agent_salience_home(self) -> Path:
        return Path(__file__).resolve().parent.parent / "agent-salience"

    def test_file_window_path_only_defaults_to_line_one_with_warning(self) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        result = server.file_window({"path": "README.md"})
        structured = result["structuredContent"]
        self.assertFalse(result["isError"])
        self.assertEqual(structured["target_line"], 1)
        self.assertEqual(structured["start_line"], 1)
        self.assertIn(server.DEFAULT_LINE_WARNING, structured["warnings"])

    def test_file_window_path_and_radius_only_defaults_to_line_one_with_warning(self) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        result = server.file_window({"path": "README.md", "radius": 10})
        structured = result["structuredContent"]
        self.assertFalse(result["isError"])
        self.assertEqual(structured["target_line"], 1)
        self.assertEqual(structured["start_line"], 1)
        self.assertIn(server.DEFAULT_LINE_WARNING, structured["warnings"])

    def test_file_window_by_line(self) -> None:
        self.write("a.py", "\n".join(f"line {i}" for i in range(1, 11)))
        result = server.file_window({"path": "a.py", "line": 5, "radius": 2})
        self.assertEqual(result["structuredContent"]["start_line"], 3)
        self.assertIn("5:  line 5", result["structuredContent"]["content"])

    def test_file_window_line_call_no_default_warning(self) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        result = server.file_window({"path": "README.md", "line": 1, "radius": 5})
        structured = result["structuredContent"]
        self.assertFalse(result["isError"])
        self.assertEqual(structured["target_line"], 1)
        self.assertNotIn(server.DEFAULT_LINE_WARNING, structured["warnings"])

    def test_file_window_by_symbol(self) -> None:
        self.write("a.py", "one\nneedle_here = 1\nthree\n")
        result = server.file_window({"path": "a.py", "symbol": "needle_here", "radius": 1})
        self.assertEqual(result["structuredContent"]["target_line"], 2)
        self.assertNotIn(server.DEFAULT_LINE_WARNING, result["structuredContent"]["warnings"])

    def test_file_window_line_preferred_over_symbol(self) -> None:
        self.write("a.py", "needle\nother\n")
        result = server.file_window({"path": "a.py", "line": 2, "symbol": "needle", "radius": 1})
        self.assertEqual(result["structuredContent"]["target_line"], 2)

    def test_file_window_symbol_not_found_errors(self) -> None:
        self.write("a.py", "content\n")
        self.assertTrue(server.file_window({"path": "a.py", "symbol": "missing"})["isError"])

    def test_file_window_rejects_path_escape(self) -> None:
        outside = self.root / "outside.py"
        outside.write_text("x\n", encoding="utf-8")
        self.assertTrue(server.file_window({"path": str(outside), "line": 1})["isError"])

    def test_file_window_path_only_rejects_path_escape(self) -> None:
        outside = self.root / "outside.py"
        outside.write_text("x\n", encoding="utf-8")
        result = server.file_window({"path": str(outside)})
        self.assertTrue(result["isError"])
        self.assertNotIn("structuredContent", result)

    def test_file_window_rejects_oversized_file(self) -> None:
        os.environ["THRIFT_MAX_FILE_BYTES"] = "10"
        self.write("large.py", "x" * 20)
        result = server.file_window({"path": "large.py", "line": 1})
        self.assertTrue(result["isError"])
        self.assertIn("THRIFT_MAX_FILE_BYTES", result["content"][0]["text"])

    def test_file_window_repeated_calls_warn(self) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        result = {}
        for _ in range(server._FILE_WINDOW_REPEAT_THRESHOLD + 1):
            result = server.file_window({"path": "README.md", "line": 1, "radius": 1})
        warnings = result["structuredContent"]["warnings"]
        self.assertIn(server.REPEATED_FILE_WINDOW_WARNING, warnings)
        self.assertNotIn(server.DEFAULT_LINE_WARNING, warnings)

    def test_file_window_one_off_has_no_economy_diagnostics(self) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        result = server.file_window({"path": "README.md", "line": 1, "radius": 1})
        self.assertNotIn("economy_diagnostics", result["structuredContent"])

    def test_file_window_repeated_warning_without_salience_still_works(self) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        with mock.patch("server.load_optional_agent_salience", return_value=(None, "forced missing")):
            result = {}
            for _ in range(server._FILE_WINDOW_REPEAT_THRESHOLD + 1):
                result = server.file_window({"path": "README.md", "line": 1, "radius": 1})
        structured = result["structuredContent"]
        self.assertIn(server.REPEATED_FILE_WINDOW_WARNING, structured["warnings"])
        diagnostics = structured.get("economy_diagnostics")
        self.assertIsNotNone(diagnostics)
        assert diagnostics is not None
        self.assertFalse(diagnostics["available"])
        self.assertEqual(diagnostics["reason"], "agent_salience_unavailable")

    def test_file_window_repeated_warning_with_salience_diagnostics(self) -> None:
        home = self.local_agent_salience_home()
        if not (home / "src" / "agent_salience" / "__init__.py").exists():
            self.skipTest("local agent-salience sibling not available")
        os.environ["AGENT_SALIENCE_HOME"] = str(home)
        self.write("README.md", "one\ntwo\nthree\n")
        result = {}
        for _ in range(server._FILE_WINDOW_REPEAT_THRESHOLD + 1):
            result = server.file_window({"path": "README.md", "line": 1, "radius": 1})
        diagnostics = result["structuredContent"].get("economy_diagnostics")
        self.assertIsNotNone(diagnostics)
        assert diagnostics is not None
        self.assertTrue(diagnostics["available"])
        self.assertIn("decision", diagnostics)

    def test_file_window_schema_documents_line_or_symbol(self) -> None:
        tool = next(item for item in server.TOOLS if item["name"] == "file_window")
        schema = tool["inputSchema"]
        if "anyOf" in schema:
            required_sets = [set(item.get("required", [])) for item in schema["anyOf"]]
            self.assertIn({"path", "line"}, required_sets)
            self.assertIn({"path", "symbol"}, required_sets)
        else:
            description = tool["description"].lower()
            self.assertIn("line", description)
            self.assertIn("symbol", description)
            self.assertIn("either", description)


class CompressLogTests(ThriftTestCase):
    def test_compress_stack_trace_elides_middle_frames(self) -> None:
        frames = "\n".join(f'  File "a.py", line {i}, in f{i}' for i in range(10))
        text = "Traceback (most recent call last)\n" + frames
        result = server.compress_log({"text": text, "strategy": "auto"})
        self.assertEqual(result["structuredContent"]["strategy_used"], "stack_trace")
        self.assertIn("frames elided", result["structuredContent"]["compressed"])

    def test_compress_test_output_keeps_failures(self) -> None:
        text = "test_a PASS\nOK\nFAIL test_b\n    details\n    more\n"
        result = server.compress_log({"text": text, "strategy": "test_output"})
        compressed = result["structuredContent"]["compressed"]
        self.assertIn("FAIL test_b", compressed)
        self.assertNotIn("OK", compressed)

    def test_compress_build_log_keeps_warnings_and_errors(self) -> None:
        text = "[INFO] building\n[WARN] risky\n50%\n[ERROR] failed\n"
        result = server.compress_log({"text": text, "strategy": "build_log"})
        compressed = result["structuredContent"]["compressed"]
        self.assertIn("[WARN]", compressed)
        self.assertIn("[ERROR]", compressed)
        self.assertNotIn("[INFO]", compressed)

    def test_compress_generic_collapses_duplicates_and_blanks(self) -> None:
        text = "same\nsame\n\n\n\nend\n"
        result = server.compress_log({"text": text, "strategy": "generic"})
        compressed = result["structuredContent"]["compressed"]
        self.assertIn("repeated 2 times", compressed)
        self.assertIn("blank lines elided", compressed)

    def test_compress_final_trim_to_budget(self) -> None:
        text = "\n".join(f"line {i} {'x' * 80}" for i in range(100))
        result = server.compress_log({"text": text, "target_tokens": 50, "strategy": "generic"})
        self.assertLessEqual(result["structuredContent"]["compressed_est_tokens"], 60)
        self.assertIn("elided to fit budget", result["structuredContent"]["compressed"])

    def test_compress_reports_ratio(self) -> None:
        result = server.compress_log({"text": "same\nsame\n", "strategy": "generic"})
        self.assertIn("ratio", result["structuredContent"])


class ClassifyTaskTests(ThriftTestCase):
    def test_classify_low(self) -> None:
        self.assertEqual(server.classify_task({"text": "rename a variable"})["structuredContent"]["complexity"], "low")

    def test_classify_medium(self) -> None:
        self.assertEqual(server.classify_task({"text": "refactor helper functions"})["structuredContent"]["complexity"], "medium")

    def test_classify_high(self) -> None:
        self.assertEqual(server.classify_task({"text": "design a security architecture"})["structuredContent"]["complexity"], "high")

    def test_classify_scale_bumps(self) -> None:
        result = server.classify_task({"text": "rename variables across the codebase"})
        self.assertEqual(result["structuredContent"]["complexity"], "medium")

    def test_classify_default_medium(self) -> None:
        self.assertEqual(server.classify_task({"text": "adjust the thing"})["structuredContent"]["complexity"], "medium")


class CostReportTests(ThriftTestCase):
    def setUp(self) -> None:
        super().setUp()
        os.environ["THRIFT_STORE"] = "jsonl"

    def log_row(self, path: Path, ts: str, tool: str, tokens: int) -> None:
        rows = self.read_rows(path) if path.exists() else []
        rows.append({"ts": ts, "tool": tool, "args": {}, "est_tokens": tokens, "details": {}})
        self.write_log_rows(path, rows)

    def test_cost_report_groups_by_tool(self) -> None:
        now = server.now_iso()
        self.log_row(server.economy_log_path(), now, "count_tokens", 10)
        self.log_row(server.economy_log_path(), now, "count_tokens", 5)
        result = server.cost_report({"since": "all", "group_by": "tool"})
        self.assertEqual(result["structuredContent"]["groups"][0]["tool"], "count_tokens")
        self.assertEqual(result["structuredContent"]["total_est_tokens"], 15)

    def test_cost_report_groups_by_day(self) -> None:
        self.log_row(server.economy_log_path(), "2026-05-10T00:00:00Z", "a", 1)
        self.log_row(server.economy_log_path(), "2026-05-11T00:00:00Z", "b", 1)
        result = server.cost_report({"since": "all", "group_by": "day"})
        self.assertEqual([row["day"] for row in result["structuredContent"]["groups"]], ["2026-05-10", "2026-05-11"])

    def test_cost_report_since_filters_old_rows(self) -> None:
        self.log_row(server.economy_log_path(), "2000-01-01T00:00:00Z", "old", 100)
        self.log_row(server.economy_log_path(), server.now_iso(), "new", 5)
        result = server.cost_report({"since": "day"})
        self.assertEqual(result["structuredContent"]["total_est_tokens"], 5)

    def test_cost_report_excludes_archive_by_default(self) -> None:
        self.log_row(server.economy_archive_path(), server.now_iso(), "archived", 50)
        result = server.cost_report({"since": "all"})
        self.assertEqual(result["structuredContent"]["total_calls"], 0)

    def test_cost_report_includes_archive_when_requested(self) -> None:
        self.log_row(server.economy_archive_path(), server.now_iso(), "archived", 50)
        result = server.cost_report({"since": "all", "include_archive": True})
        self.assertEqual(result["structuredContent"]["total_est_tokens"], 50)


class EconomySalienceTests(ThriftTestCase):
    def local_agent_salience_home(self) -> Path:
        return Path(__file__).resolve().parent.parent / "agent-salience"

    def seed_repeated_file_window(self, calls: int = 6) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        for _ in range(calls):
            server.file_window({"path": "README.md", "line": 1, "radius": 1})

    def test_economy_salience_check_unavailable_response(self) -> None:
        with mock.patch("server.load_optional_agent_salience", return_value=(None, "forced missing")):
            result = server.economy_salience_check({})
        self.assertFalse(result["isError"])
        self.assertFalse(result["structuredContent"]["available"])
        self.assertEqual(result["structuredContent"]["salience_reason"], "forced missing")

    def test_economy_salience_check_detects_repeated_pattern_when_available(self) -> None:
        home = self.local_agent_salience_home()
        if not (home / "src" / "agent_salience" / "__init__.py").exists():
            self.skipTest("local agent-salience sibling not available")
        os.environ["AGENT_SALIENCE_HOME"] = str(home)
        self.seed_repeated_file_window(calls=8)
        result = server.economy_salience_check({"recent": 50})
        self.assertFalse(result["isError"], result)
        structured = result["structuredContent"]
        self.assertTrue(structured["available"])
        self.assertTrue(structured["loop_decision"]["triggered"])
        self.assertGreaterEqual(structured["events_considered"], 8)

    def test_economy_salience_check_path_outside_workspace_rejected(self) -> None:
        outside = self.root / "outside.txt"
        outside.write_text("x\n", encoding="utf-8")
        result = server.economy_salience_check({"path": str(outside)})
        self.assertTrue(result["isError"])
        self.assertIn("path escapes workspace root", result["content"][0]["text"])


class WorkspaceInfoTests(ThriftTestCase):
    def test_workspace_info_language_breakdown(self) -> None:
        self.write("src/a.py", "print('x')\n")
        self.write("web/a.ts", "const x = 1\n")
        result = server.workspace_info({})
        langs = {row["language"] for row in result["structuredContent"]["by_language"]}
        self.assertTrue({"Python", "TypeScript"} <= langs)

    def test_workspace_info_top_dirs(self) -> None:
        self.write("src/a.py", "x" * 100)
        self.write("docs/a.md", "x")
        result = server.workspace_info({})
        self.assertEqual(result["structuredContent"]["top_dirs"][0]["dir"], "src")

    def test_workspace_info_cache_hit(self) -> None:
        self.write("src/a.py", "x")
        first = server.workspace_info({})
        second = server.workspace_info({})
        self.assertFalse(first["structuredContent"]["cache_hit"])
        self.assertTrue(second["structuredContent"]["cache_hit"])

    def test_workspace_info_skips_dot_and_skip_dirs(self) -> None:
        self.write("node_modules/a.py", "x")
        self.write(".hidden/a.py", "x")
        result = server.workspace_info({})
        self.assertEqual(result["structuredContent"]["total_files"], 0)

    def test_workspace_info_max_files_limit_visible(self) -> None:
        os.environ["THRIFT_MAX_FILES_SCANNED"] = "1"
        self.write("a.py", "x")
        self.write("b.py", "x")
        result = server.workspace_info({})
        structured = result["structuredContent"]
        self.assertEqual(structured["total_files"], 1)
        self.assertTrue(any("max files" in warning for warning in structured["warnings"]))

    def test_workspace_info_max_total_bytes_limit_visible(self) -> None:
        os.environ["THRIFT_MAX_TOTAL_BYTES"] = "15"
        self.write("a.py", "x" * 10)
        self.write("b.py", "x" * 10)
        result = server.workspace_info({})
        structured = result["structuredContent"]
        self.assertTrue(any("max total bytes" in warning for warning in structured["warnings"]))
        self.assertGreaterEqual(structured["skipped_files"], 1)


class SchemaCompatibilityTests(ThriftTestCase):
    def _safe_keys(self) -> set[str]:
        return set(str(key) for key in server.SUPPORTED_SCHEMA_KEYS)

    def _forbidden_keys(self) -> set[str]:
        return set(str(key) for key in server.FORBIDDEN_SCHEMA_KEYS)

    def _walk_schema_keys(self, value, *, parent_key=None):
        if isinstance(value, dict):
            for key, item in value.items():
                if parent_key != "properties":
                    yield key
                yield from self._walk_schema_keys(item, parent_key=key)
        elif isinstance(value, list):
            for item in value:
                yield from self._walk_schema_keys(item, parent_key=parent_key)

    def _assert_no_type_arrays(self, value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "type":
                    self.assertNotIsInstance(item, list, msg=f"type array found in schema: {item!r}")
                self._assert_no_type_arrays(item)
        elif isinstance(value, list):
            for item in value:
                self._assert_no_type_arrays(item)

    def test_tools_list_schema_has_no_forbidden_keywords(self):
        tools = server.copilot_safe_tools()
        forbidden = self._forbidden_keys()
        for tool in tools:
            schema = tool.get("inputSchema", {})
            keys = set(self._walk_schema_keys(schema))
            self.assertFalse(keys & forbidden, msg=f"{tool['name']} has forbidden keys: {sorted(keys & forbidden)}")

    def test_tools_list_schema_uses_only_supported_keys(self):
        tools = server.copilot_safe_tools()
        safe = self._safe_keys()
        for tool in tools:
            schema = tool.get("inputSchema", {})
            keys = set(self._walk_schema_keys(schema))
            extras = {key for key in keys if key not in safe}
            self.assertFalse(extras, msg=f"{tool['name']} has unsupported schema keys: {sorted(extras)}")

    def test_tools_list_schema_has_no_type_arrays(self):
        for tool in server.copilot_safe_tools():
            self._assert_no_type_arrays(tool.get("inputSchema", {}))


class GatewayExposureTests(ThriftTestCase):
    def test_public_surface_exposes_only_gateway_tool(self):
        names = [tool["name"] for tool in server.exposed_tools()]
        self.assertEqual(names, ["thrift"])

    def test_profile_env_does_not_change_gateway_surface(self):
        os.environ["THRIFT_MCP_PROFILE"] = "full"
        self.assertEqual([tool["name"] for tool in server.exposed_tools()], ["thrift"])
        os.environ["THRIFT_MCP_PROFILE"] = "core"
        self.assertEqual([tool["name"] for tool in server.exposed_tools()], ["thrift"])

    def test_gateway_dispatches_count_tokens(self):
        action, params, result = server.thrift_gateway({"action": "count_tokens", "params": {"text": "hello world"}})
        self.assertEqual(action, "count_tokens")
        self.assertEqual(params["text"], "hello world")
        self.assertFalse(result["isError"])
        self.assertGreater(result["structuredContent"]["tokens"], 0)

    def test_unknown_gateway_action_returns_available_actions(self):
        _action, _params, result = server.thrift_gateway({"action": "missing_action", "params": {}})
        self.assertTrue(result["isError"])
        structured = result["structuredContent"]
        self.assertEqual(structured["error"], "unknown_action")
        self.assertIn("count_tokens", structured["details"]["available_actions"])


class PlumbingTests(ThriftTestCase):
    def setUp(self) -> None:
        super().setUp()
        os.environ["THRIFT_STORE"] = "jsonl"

    def rpc(self, proc: subprocess.Popen[str], request: dict) -> dict:
        assert proc.stdin is not None
        assert proc.stdout is not None
        proc.stdin.write(json.dumps(request, separators=(",", ":")) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    def test_initialize_returns_gateway_tool(self) -> None:
        env = dict(os.environ)
        proc = subprocess.Popen(
            [sys.executable, str(Path(server.__file__).resolve())],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            init = self.rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            tools = self.rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "shutdown"})
        finally:
            proc.wait(timeout=5)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
        self.assertEqual(init["result"]["serverInfo"]["name"], "thrift")
        tool_list = tools["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tool_list], ["thrift"])
        forbidden = set(server.FORBIDDEN_SCHEMA_KEYS)
        safe = set(server.SUPPORTED_SCHEMA_KEYS)
        for tool in tool_list:
            stack = [(tool.get("inputSchema", {}), None)]
            while stack:
                current, parent_key = stack.pop()
                if isinstance(current, dict):
                    for key, value in current.items():
                        if key == "type":
                            self.assertNotIsInstance(value, list, msg=f"type array found for {tool['name']}")
                        if parent_key != "properties":
                            self.assertNotIn(key, forbidden, msg=f"forbidden key {key} in {tool['name']}")
                            self.assertIn(key, safe, msg=f"unsupported key {key} in {tool['name']}")
                        stack.append((value, key))
                elif isinstance(current, list):
                    stack.extend((item, parent_key) for item in current)

    def test_unknown_method_returns_minus_32601(self) -> None:
        env = dict(os.environ)
        proc = subprocess.Popen(
            [sys.executable, str(Path(server.__file__).resolve())],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            response = self.rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "missing"})
            self.rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "shutdown"})
        finally:
            proc.wait(timeout=5)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
        self.assertEqual(response["error"]["code"], -32601)

    def test_economy_log_disabled_via_env_var(self) -> None:
        os.environ["THRIFT_LOG_CALLS"] = "0"
        server.append_economy_log("count_tokens", {}, 1)
        self.assertFalse(server.economy_log_path().exists())

    def test_economy_log_rotates_at_cap(self) -> None:
        old_cap = server.ECONOMY_LOG_MAX_BYTES
        server.ECONOMY_LOG_MAX_BYTES = 256
        try:
            server.economy_log_path().write_text("x" * 300, encoding="utf-8")
            server.append_economy_log("count_tokens", {}, 1)
            self.assertTrue(server.economy_rotated_path().exists())
            self.assertTrue(server.economy_log_path().exists())
        finally:
            server.ECONOMY_LOG_MAX_BYTES = old_cap

    def test_log_swallows_exceptions_silently(self) -> None:
        old_func = server.economy_log_path
        try:
            server.economy_log_path = lambda: self.log_dir  # type: ignore[assignment]
            server.append_economy_log("count_tokens", {}, 1)
        finally:
            server.economy_log_path = old_func  # type: ignore[assignment]

    def test_rotation_appends_to_archive_when_enabled(self) -> None:
        old_cap = server.ECONOMY_LOG_MAX_BYTES
        server.ECONOMY_LOG_MAX_BYTES = 256
        try:
            self.write_log_rows(server.economy_rotated_path(), [{"ts": server.now_iso(), "tool": "old", "est_tokens": 1}])
            server.economy_log_path().write_text("x" * 300, encoding="utf-8")
            server.append_economy_log("count_tokens", {}, 1)
            rows = self.read_rows(server.economy_archive_path())
            self.assertEqual(rows[0]["tool"], "old")
        finally:
            server.ECONOMY_LOG_MAX_BYTES = old_cap

    def test_rotation_skips_archive_when_disabled(self) -> None:
        old_cap = server.ECONOMY_LOG_MAX_BYTES
        server.ECONOMY_LOG_MAX_BYTES = 256
        os.environ["THRIFT_LOG_ARCHIVE"] = "0"
        try:
            self.write_log_rows(server.economy_rotated_path(), [{"ts": server.now_iso(), "tool": "old", "est_tokens": 1}])
            server.economy_log_path().write_text("x" * 300, encoding="utf-8")
            server.append_economy_log("count_tokens", {}, 1)
            self.assertFalse(server.economy_archive_path().exists())
        finally:
            server.ECONOMY_LOG_MAX_BYTES = old_cap


class SqliteTelemetryTests(ThriftTestCase):
    def log_tool_call(self, name: str, args: dict) -> dict:
        handler = server.HANDLERS[name]
        result = handler(args)
        est_tokens, details = server.tool_log_metadata(name, args, result)
        server.append_economy_log(name, args, est_tokens, details)
        return result

    def test_sqlite_file_created_and_tables_exist(self) -> None:
        self.log_tool_call("count_tokens", {"text": "hello sqlite"})
        self.assertTrue(self.sqlite_file.exists())
        conn = sqlite3.connect(str(self.sqlite_file))
        try:
            names = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        finally:
            conn.close()
        self.assertIn("economy_events", names)
        self.assertIn("meta", names)

    def test_legacy_jsonl_import_into_sqlite(self) -> None:
        self.write_log_rows(
            server.economy_log_path(),
            [{"ts": server.now_iso(), "tool": "count_tokens", "args": {}, "est_tokens": 7, "details": {}}],
        )
        rows = server.read_economy_rows()
        self.assertGreaterEqual(len(rows), 1)
        self.assertTrue(any(row.get("tool") == "count_tokens" for row in rows))

    def test_sqlite_mode_does_not_write_jsonl_by_default(self) -> None:
        if server.economy_log_path().exists():
            server.economy_log_path().unlink()
        self.log_tool_call("count_tokens", {"text": "no jsonl default"})
        self.assertFalse(server.economy_log_path().exists())

    def test_sqlite_mode_jsonl_mirror_writes_when_enabled(self) -> None:
        os.environ["THRIFT_JSONL_MIRROR"] = "1"
        self.log_tool_call("count_tokens", {"text": "mirror on"})
        self.assertTrue(server.economy_log_path().exists())

    def test_cost_report_summary_reads_sqlite(self) -> None:
        self.log_tool_call("count_tokens", {"text": "summary sqlite"})
        result = server.cost_report({"mode": "summary", "since": "all"})
        self.assertFalse(result["isError"], result)
        structured = result["structuredContent"]
        self.assertEqual(structured["backend"], "sqlite")
        self.assertGreaterEqual(structured["total_events"], 1)
        self.assertIn("count_by_tool", structured)

    def test_cost_report_recent_is_bounded(self) -> None:
        for idx in range(30):
            self.log_tool_call("count_tokens", {"text": f"recent event {idx}"})
        result = server.cost_report({"mode": "recent", "recent": 10, "since": "all"})
        self.assertFalse(result["isError"], result)
        events = result["structuredContent"]["events"]
        self.assertEqual(len(events), 10)

    def test_cost_report_patterns_detects_repeated_file_window(self) -> None:
        self.write("src/a.py", "\n".join(f"line {i}" for i in range(1, 20)))
        for _ in range(6):
            self.log_tool_call("file_window", {"path": "src/a.py", "line": 1, "radius": 1})
        result = server.cost_report({"mode": "patterns", "since": "all"})
        self.assertFalse(result["isError"], result)
        patterns = result["structuredContent"]["patterns"]
        kinds = {pattern["pattern_type"] for pattern in patterns}
        self.assertIn("repeated_file_window_target", kinds)

    def test_cost_report_export_writes_expected_files(self) -> None:
        self.log_tool_call("count_tokens", {"text": "export me"})
        result = server.cost_report({"mode": "export", "format": "all", "since": "all"})
        self.assertFalse(result["isError"], result)
        written = result["structuredContent"]["written"]
        self.assertIn("jsonl", written)
        self.assertIn("summary_markdown", written)
        self.assertIn("patterns_markdown", written)
        self.assertTrue(Path(written["jsonl"]).exists())
        self.assertTrue(Path(written["summary_markdown"]).exists())
        self.assertTrue(Path(written["patterns_markdown"]).exists())

    def test_economy_salience_check_reads_sqlite_history_without_salience(self) -> None:
        self.write("README.md", "one\ntwo\nthree\n")
        for _ in range(6):
            self.log_tool_call("file_window", {"path": "README.md", "line": 1, "radius": 1})
        with mock.patch("server.load_optional_agent_salience", return_value=(None, "forced missing")):
            result = server.economy_salience_check({"recent": 20})
        self.assertFalse(result["isError"], result)
        structured = result["structuredContent"]
        self.assertFalse(structured["available"])
        self.assertGreaterEqual(structured["events_considered"], 1)

    def test_count_tokens_directory_error_is_logged(self) -> None:
        result = self.log_tool_call("count_tokens", {"files": ["."]})
        self.assertTrue(result["isError"])
        report = server.cost_report({"mode": "summary", "since": "all", "tool": "count_tokens"})
        self.assertGreaterEqual(int(report["structuredContent"]["error_count"]), 1)

    def test_prune_dry_run_requires_retention_config(self) -> None:
        payload = server.prune_economy_events(dry_run=True)
        self.assertEqual(payload["reason"], "no_retention_config")
        self.assertEqual(payload["deleted_count"], 0)

    def test_prune_dry_run_with_retention_config_reports_candidates(self) -> None:
        self.log_tool_call("count_tokens", {"text": "old event marker"})
        os.environ["THRIFT_RETENTION_DAYS"] = "0"
        payload = server.prune_economy_events(dry_run=True)
        self.assertIn("prunable_count", payload)
        self.assertEqual(payload["deleted_count"], 0)



class FileWindowRangeTests(unittest.TestCase):
    def test_file_window_explicit_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_root = os.environ.get("THRIFT_WORKSPACE_ROOT")
            os.environ["THRIFT_WORKSPACE_ROOT"] = str(root)
            try:
                sample = root / "sample.txt"
                sample.write_text("\n".join(f"line {i}" for i in range(1, 11)), encoding="utf-8")
                result = server.file_window({"path": "sample.txt", "start_line": 3, "end_line": 5})
                structured = result.get("structuredContent", {})
                self.assertFalse(result.get("isError"))
                self.assertEqual(structured.get("start_line"), 3)
                self.assertEqual(structured.get("end_line"), 5)
                self.assertIn("3:  line 3", structured.get("content", ""))
                self.assertIn("5:  line 5", structured.get("content", ""))
                self.assertNotIn("1:  line 1", structured.get("content", ""))
            finally:
                if old_root is None:
                    os.environ.pop("THRIFT_WORKSPACE_ROOT", None)
                else:
                    os.environ["THRIFT_WORKSPACE_ROOT"] = old_root

if __name__ == "__main__":
    unittest.main()
