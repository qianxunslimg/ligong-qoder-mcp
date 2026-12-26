import os
import unittest
from unittest import mock

from ligong.cli import build_parser
from ligong.config import parse_semver, qoder_version_warning
from ligong.server import (
    DEFAULT_MODEL_FALLBACK,
    DEFAULT_REASONING_EFFORT_FALLBACK,
    TaskRecord,
    _build_qoder_command,
    _ingest_stream_line,
    _parse_qoder_output,
    _resolve_model,
    _resolve_reasoning_effort,
    _sanitize_slug,
    mcp,
)


class TestQoderMcpServer(unittest.TestCase):
    def test_sanitize_slug(self) -> None:
        self.assertEqual(_sanitize_slug("feat/login page!"), "feat-login-page")
        self.assertTrue(len(_sanitize_slug("   ")) > 0)

    def test_resolve_model(self) -> None:
        with mock.patch.dict(os.environ, {"QODER_DEFAULT_MODEL": "DeepSeek-V4-Pro"}):
            self.assertEqual(_resolve_model(None), "DeepSeek-V4-Pro")
            self.assertEqual(_resolve_model(""), "DeepSeek-V4-Pro")
            self.assertEqual(_resolve_model("MiniMax-M4"), "MiniMax-M4")
        with mock.patch.dict(os.environ, {"QODER_DEFAULT_MODEL": ""}):
            self.assertIsNone(_resolve_model(None))
        with mock.patch.dict(
            os.environ, {"LIGONG_STATE_FILE": "/nonexistent/ligong-state.json"}, clear=False
        ):
            os.environ.pop("QODER_DEFAULT_MODEL", None)
            self.assertEqual(_resolve_model(None), DEFAULT_MODEL_FALLBACK)

    def test_resolve_reasoning_effort(self) -> None:
        with mock.patch.dict(os.environ, {"QODER_DEFAULT_REASONING_EFFORT": "medium"}):
            self.assertEqual(_resolve_reasoning_effort(None), "medium")
            self.assertEqual(_resolve_reasoning_effort("low"), "low")
        with mock.patch.dict(os.environ, {"QODER_DEFAULT_REASONING_EFFORT": ""}):
            self.assertIsNone(_resolve_reasoning_effort(None))
        with mock.patch.dict(
            os.environ, {"LIGONG_STATE_FILE": "/nonexistent/ligong-state.json"}, clear=False
        ):
            os.environ.pop("QODER_DEFAULT_REASONING_EFFORT", None)
            self.assertEqual(_resolve_reasoning_effort(None), DEFAULT_REASONING_EFFORT_FALLBACK)

    def test_cli_parser_run_batch_doctor(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["run", "--cwd", "/tmp/repo", "fix bug"])
        self.assertEqual(args.command, "run")
        self.assertEqual(args.cwd, "/tmp/repo")
        self.assertEqual(args.prompt, ["fix bug"])
        self.assertFalse(args.no_worktree)
        self.assertFalse(args.allow_external_mcp)

        b_default = parser.parse_args(["batch", "--cwd", "/tmp/repo", "--tasks-file", "/tmp/t.json"])
        self.assertEqual(b_default.concurrency, 0)

        b_args = parser.parse_args(["batch", "--cwd", "/tmp/repo", "--tasks-file", "/tmp/t.json", "--concurrency", "3"])
        self.assertEqual(b_args.command, "batch")
        self.assertEqual(b_args.concurrency, 3)

        d_args = parser.parse_args(["doctor"])
        self.assertEqual(d_args.command, "doctor")

    def test_build_qoder_command_basic(self) -> None:
        cmd = _build_qoder_command(
            "Add unit tests",
            "/tmp/repo",
            model="Qwen4-Max",
            reasoning_effort="high",
            permission_mode="bypass_permissions",
            resume_session_id="sess-123",
        )
        self.assertIn("-p", cmd)
        self.assertIn("-o", cmd)
        self.assertIn("stream-json", cmd)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertIn("--disallowed-tools", cmd)
        self.assertIn("Agent,Skill", cmd)
        self.assertNotIn("--no-session-persistence", cmd)
        self.assertIn("-m", cmd)
        self.assertIn("Qwen4-Max", cmd)
        self.assertIn("--reasoning-effort", cmd)
        self.assertIn("high", cmd)
        self.assertIn("-r", cmd)
        self.assertIn("sess-123", cmd)
        self.assertEqual(cmd[-2:], ["--", "Add unit tests"])

        with mock.patch("ligong.config._qoder_supports_no_session_persistence", return_value=True):
            ro_cmd = _build_qoder_command("Audit", "/tmp/repo", read_only=True)
            self.assertIn("--no-session-persistence", ro_cmd)

        with mock.patch("ligong.config._qoder_supports_no_session_persistence", return_value=False):
            ro_cmd_legacy = _build_qoder_command("Audit", "/tmp/repo", read_only=True)
            self.assertNotIn("--no-session-persistence", ro_cmd_legacy)

        auto_cmd = _build_qoder_command(
            "Quick fix",
            "/tmp/repo",
            model="Auto",
            reasoning_effort="auto",
        )
        self.assertIn("Auto", auto_cmd)
        self.assertNotIn("--reasoning-effort", auto_cmd)

    def test_qoder_version_warning(self) -> None:
        self.assertEqual(parse_semver("1.0.34"), (1, 0, 34))
        self.assertEqual(parse_semver("qodercli 1.0.47-beta"), (1, 0, 47))
        self.assertIsNone(parse_semver(None))
        warn = qoder_version_warning("1.0.34")
        self.assertIsNotNone(warn)
        assert warn is not None
        self.assertIn("1.0.34", warn)
        self.assertIn("1.0.47", warn)
        self.assertIsNone(qoder_version_warning("1.0.47"))
        self.assertIsNone(qoder_version_warning("1.1.0"))
        self.assertIsNone(qoder_version_warning(None))

    def test_build_qoder_command_invalid_permission_mode(self) -> None:
        with self.assertRaises(ValueError):
            _build_qoder_command("hi", "/tmp/repo", permission_mode="invalid")

    def test_stream_json_ingestion_and_timeout_fields(self) -> None:
        rec = TaskRecord(task_id="q-test", prompt="p", repo_dir="/tmp", exec_cwd="/tmp")
        _ingest_stream_line(rec, '{"type":"system","subtype":"init","session_id":"sid-99"}')
        self.assertEqual(rec.session_id, "sid-99")
        self.assertEqual(rec.last_activity, "initialized")

        _ingest_stream_line(
            rec,
            '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read","input":{"file_path":"a.py"}}]}}',
        )
        self.assertEqual(rec.turns_completed, 1)
        self.assertIn("Read(a.py)", rec.last_activity)

        _ingest_stream_line(
            rec,
            '{"type":"assistant","message":{"content":[{"type":"text","text":"Draft findings"}]}}',
        )
        self.assertEqual(rec.turns_completed, 2)
        self.assertEqual(rec.last_assistant_text, "Draft findings")

        rec.status = "timeout"
        full = rec.to_full_dict()
        self.assertEqual(full["partial_text"], "Draft findings")
        self.assertIn("-r sid-99", full["resume_hint"])

        _ingest_stream_line(
            rec,
            '{"type":"result","subtype":"success","num_turns":3,"result":"FINAL OK","session_id":"sid-99"}',
        )
        self.assertEqual(rec.turns_completed, 3)
        self.assertEqual(rec.result, "FINAL OK")

    def test_parse_qoder_output_json_and_ndjson(self) -> None:
        parsed, sid = _parse_qoder_output('{"session_id": "s1", "result": "ok"}')
        self.assertEqual(sid, "s1")
        self.assertEqual(parsed["result"], "ok")

        ndjson = '{"type":"start","session_id":"s2"}\n{"type":"done","result":"finished"}\n'
        parsed2, sid2 = _parse_qoder_output(ndjson)
        self.assertEqual(sid2, "s2")
        self.assertEqual(parsed2["result"], "finished")

        raw, sid3 = _parse_qoder_output("plain text output")
        self.assertEqual(raw, "plain text output")
        self.assertIsNone(sid3)

    def test_mcp_tools_registered(self) -> None:
        tool_names = {t.name for t in mcp._tool_manager.list_tools()}
        expected = {
            "list_qoder_models",
            "dispatch_to_qoder",
            "run_qoder_batch",
            "wait_qoder_task",
            "start_qoder_task",
            "get_qoder_task",
            "list_qoder_tasks",
            "cancel_qoder_task",
            "cleanup_qoder_worktree",
            "review_qoder_worktree",
            "merge_qoder_worktree",
        }
        self.assertTrue(expected.issubset(tool_names))

    def test_cli_parser_setup_and_stats_brain(self) -> None:
        parser = build_parser()
        s_args = parser.parse_args(["setup", "codex", "--with-mcp"])
        self.assertEqual(s_args.command, "setup")
        self.assertEqual(s_args.brain, "codex")
        self.assertTrue(s_args.with_mcp)
        self.assertFalse(s_args.dry_run)

        d_args = parser.parse_args(["setup", "claude", "--dry-run"])
        self.assertEqual(d_args.brain, "claude")
        self.assertTrue(d_args.dry_run)

        st_args = parser.parse_args(["stats", "--brain", "codex"])
        self.assertEqual(st_args.command, "stats")
        self.assertEqual(st_args.brain, "codex")

        st_all = parser.parse_args(["stats"])
        self.assertEqual(st_all.brain, "all")

        st_none = parser.parse_args(["stats", "--no-brain"])
        self.assertTrue(st_none.no_brain)

        on_args = parser.parse_args(["on"])
        self.assertEqual(on_args.command, "on")
        off_args = parser.parse_args(["off", "--dry-run"])
        self.assertEqual(off_args.command, "off")
        self.assertTrue(off_args.dry_run)
        mode_args = parser.parse_args(["mode", "toggle"])
        self.assertEqual(mode_args.command, "mode")
        self.assertEqual(mode_args.target, "toggle")
        self.assertEqual(st_none.brain, "all")


if __name__ == "__main__":
    unittest.main()
