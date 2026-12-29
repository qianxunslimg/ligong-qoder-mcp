import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from ligong import cli as cli_module
from ligong.cli import build_parser, main
from ligong.config import (
    _qoder_supports_no_session_persistence,
    match_path_rule,
    parse_semver,
    qoder_version_warning,
)
from ligong.server import (
    DEFAULT_MODEL_FALLBACK,
    DEFAULT_REASONING_EFFORT_FALLBACK,
    TaskRecord,
    _build_qoder_command,
    _ingest_stream_line,
    _parse_qoder_output,
    _prepare_task_record,
    _publish,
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

        s_run = parser.parse_args(["run", "--cwd", "/tmp/repo", "--summary", "修复登录超时", "fix bug"])
        self.assertEqual(s_run.summary, "修复登录超时")
        s_start = parser.parse_args(["start", "--cwd", "/tmp/repo", "--summary", "重构队列", "fix bug"])
        self.assertEqual(s_start.summary, "重构队列")
        n_run = parser.parse_args(["run", "--cwd", "/tmp/repo", "--name", "review-pr1", "fix bug"])
        self.assertEqual(n_run.name, "review-pr1")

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

        with mock.patch(
            "ligong.config._qoder_supports_no_session_persistence", return_value=True
        ):
            ro_cmd = _build_qoder_command("Audit", "/tmp/repo", read_only=True)
            self.assertIn("--no-session-persistence", ro_cmd)

        with mock.patch(
            "ligong.config._qoder_supports_no_session_persistence", return_value=False
        ):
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

    def test_qoder_supports_no_session_persistence_cache_invalidation(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            self.assertFalse(kwargs.get("text"))
            out = Path(cmd[0]).read_bytes()
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=b"")

        with tempfile.TemporaryDirectory() as d, mock.patch(
            "ligong.config.subprocess.run", side_effect=fake_run
        ):
            qbin = Path(d) / "qodercli"
            qbin.write_text("--no-session-persistence\n", encoding="utf-8")
            self.assertTrue(_qoder_supports_no_session_persistence(str(qbin)))

            qbin.write_text("--other-flag-now\n", encoding="utf-8")
            os.utime(qbin, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
            self.assertFalse(_qoder_supports_no_session_persistence(str(qbin)))

            target_a = Path(d) / "target-a"
            target_b = Path(d) / "target-b"
            target_a.write_text("--no-session-persistence\n", encoding="utf-8")
            target_b.write_text("--other-flag-now\n", encoding="utf-8")
            link = Path(d) / "qodercli-link"
            link.symlink_to(target_a)
            self.assertTrue(_qoder_supports_no_session_persistence(str(link)))
            link.unlink()
            link.symlink_to(target_b)
            self.assertFalse(_qoder_supports_no_session_persistence(str(link)))

        with tempfile.TemporaryDirectory() as d, mock.patch(
            "ligong.config.subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["qodercli", "--help"], 1, stdout=b"--no-session-persistence\n", stderr=b""
            ),
        ):
            qbin = Path(d) / "qodercli"
            qbin.write_text("ignored", encoding="utf-8")
            self.assertFalse(_qoder_supports_no_session_persistence(str(qbin)))

        with tempfile.TemporaryDirectory() as d, mock.patch(
            "ligong.config.subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["qodercli", "--help"],
                0,
                stdout=b"\xff\xfe --no-session-persistence\n",
                stderr=b"",
            ),
        ):
            qbin = Path(d) / "qodercli"
            qbin.write_text("ignored", encoding="utf-8")
            self.assertTrue(_qoder_supports_no_session_persistence(str(qbin)))

    def test_doctor_reports_qoder_version_warning(self) -> None:
        async def fake_probe(cmd: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
            prog = Path(cmd[0]).name
            if "--version" in cmd:
                if "qoder" in prog:
                    return 0, "qodercli 1.0.34", ""
                if "codex" in prog:
                    return 0, "codex-cli 0.1.0", ""
                return 0, "git version 2.43.0", ""
            return 0, "", ""

        fake_which = {
            "git": "/usr/bin/git",
            "bwrap": "/usr/bin/bwrap",
            "true": "/usr/bin/true",
        }.get

        buf = StringIO()
        with (
            mock.patch.dict(os.environ, {"PATH": ""}),
            mock.patch.object(cli_module.shutil, "which", side_effect=fake_which),
            mock.patch.object(cli_module, "_resolve_qoder_bin", return_value="qodercli"),
            mock.patch.object(cli_module, "resolve_codex_bin", return_value="codex"),
            mock.patch.object(
                cli_module, "_probe_cmd", mock.AsyncMock(side_effect=fake_probe)
            ),
            redirect_stdout(buf),
            self.assertRaises(SystemExit) as ctx,
        ):
            main(["doctor"])
        self.assertEqual(ctx.exception.code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["qodercli_version"], "qodercli 1.0.34")
        self.assertEqual(payload["backends"]["qoder"]["recommended_min_version"], "1.0.47")
        self.assertTrue(payload["warnings"])
        self.assertIn("1.0.34", payload["warnings"][0])
        self.assertEqual(payload["backends"]["qoder"]["warning"], payload["warnings"][0])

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

    def test_match_path_rule_longest_prefix_and_component(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            base = root / "work"
            nested = base / "proj"
            deeper = nested / "src"
            rules = [
                {"path": str(base), "action": "codex"},
                {"path": str(nested), "action": "qoder"},
                {"path": "Personal", "action": "codex"},
            ]
            self.assertEqual(match_path_rule(deeper, rules), {"path": str(nested), "action": "qoder"})
            self.assertEqual(match_path_rule(base, rules), {"path": str(base), "action": "codex"})
            self.assertIsNone(match_path_rule(root / "other", rules))
            self.assertEqual(
                match_path_rule(root / "Personal" / "app", rules)["action"], "codex"
            )
            self.assertEqual(match_path_rule(root / "personal", rules)["action"], "codex")

    def test_cli_rules_add_list_remove_and_preserves_state_keys(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            state_file = Path(d) / "state.json"
            state_file.write_text(
                json.dumps({"enabled": True, "profile": "eco", "default_model": "X"}),
                encoding="utf-8",
            )

            def invoke(argv: list[str]) -> dict:
                buf = StringIO()
                with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                    main(argv)
                self.assertEqual(cm.exception.code, 0)
                return json.loads(buf.getvalue())

            with mock.patch.dict(os.environ, {"LIGONG_STATE_FILE": str(state_file)}, clear=False):
                listed = invoke(["rules"])
                self.assertTrue(listed["ok"])
                self.assertEqual(listed["state_file"], str(state_file))
                self.assertEqual(listed["path_rules"], [])

                added = invoke(["rules", "add", "personal", "disable"])
                self.assertEqual(
                    added["path_rules"], [{"path": "personal", "action": "disable"}]
                )
                added2 = invoke(["rules", "add", "/work/app", "codex"])
                self.assertIn(
                    {"path": "/work/app", "action": "codex"}, added2["path_rules"]
                )
                updated = invoke(["rules", "add", "personal", "qoder"])
                self.assertEqual(
                    updated["path_rules"],
                    [
                        {"path": "personal", "action": "qoder"},
                        {"path": "/work/app", "action": "codex"},
                    ],
                )

                listed2 = invoke(["rules", "list"])
                self.assertEqual(len(listed2["path_rules"]), 2)

                removed = invoke(["rules", "remove", "personal"])
                self.assertEqual(
                    removed["path_rules"], [{"path": "/work/app", "action": "codex"}]
                )

            stored = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertTrue(stored["enabled"])
            self.assertEqual(stored["profile"], "eco")
            self.assertEqual(stored["default_model"], "X")
            self.assertEqual(stored["path_rules"], [{"path": "/work/app", "action": "codex"}])

    def test_prepare_task_record_respects_path_rules_and_explicit_backend_wins(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            codex_dir = root / "codex_proj"
            qoder_dir = root / "qoder_proj"
            codex_dir.mkdir()
            qoder_dir.mkdir()
            state_file = root / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "path_rules": [
                            {"path": str(codex_dir), "action": "codex"},
                            {"path": str(qoder_dir), "action": "qoder"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "LIGONG_STATE_FILE": str(state_file),
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "CODEX_BIN": "/nonexistent/codex",
                "QODERCLI_BIN": "/nonexistent/qodercli",
            }

            async def _prepare(cwd: Path, backend: str | None = None) -> TaskRecord:
                return await _prepare_task_record(
                    "p",
                    str(cwd),
                    use_worktree=False,
                    worktree_name=None,
                    model="TestModel",
                    backend=backend,
                )

            with mock.patch.dict(os.environ, env, clear=False):
                self.assertEqual(asyncio.run(_prepare(codex_dir)).backend, "codex")
                self.assertEqual(asyncio.run(_prepare(qoder_dir)).backend, "qoder")
                self.assertEqual(
                    asyncio.run(_prepare(codex_dir, backend="qoder")).backend, "qoder"
                )

    def test_publish_replaces_result_after_done_event(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            job_dir = root / "runs" / "q-order"
            job_dir.mkdir(parents=True)
            result_file = job_dir / "result.json"
            staged_file = job_dir / "result.json.staged"
            rec = TaskRecord(
                task_id="q-order",
                prompt="p",
                repo_dir=str(root),
                exec_cwd=str(root),
                job_dir=str(job_dir),
                result_file=str(result_file),
            )
            seen_done = []

            def _on_event(event: dict) -> None:
                if event.get("kind") == "done":
                    seen_done.append(
                        (event["status"], result_file.exists(), staged_file.exists())
                    )

            rec._on_event = _on_event
            with (
                mock.patch("ligong.server.record_task_stats"),
                mock.patch("ligong.tasks.read_antigravity_turn_tokens", return_value=None),
            ):
                _publish(rec, "completed")
            self.assertEqual(seen_done, [("completed", False, True)])
            self.assertTrue(result_file.is_file())
            self.assertFalse(staged_file.exists())
            data = json.loads(result_file.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "completed")
            meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["status"], "completed")

    def test_write_task_meta_persists_summary_and_prompt_preview(self) -> None:
        from ligong.tasks import _write_task_meta

        with tempfile.TemporaryDirectory() as d:
            job_dir = Path(d) / "q-meta"
            job_dir.mkdir(parents=True)
            rec = TaskRecord(
                task_id="q-meta",
                prompt="  Fix login timeout in src/auth.py  ",
                repo_dir=d,
                exec_cwd=d,
                job_dir=str(job_dir),
                summary="修复登录超时",
            )
            with mock.patch("ligong.tasks.trace_enabled", return_value=True):
                _write_task_meta(rec)
            meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["summary"], "修复登录超时")
            self.assertEqual(meta["prompt_preview"], "Fix login timeout in src/auth.py")

            with mock.patch("ligong.tasks.trace_enabled", return_value=False):
                _write_task_meta(rec)
            meta_off = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta_off["summary"], "修复登录超时")
            self.assertIsNone(meta_off["prompt_preview"])

    def test_publish_marks_failed_when_result_json_write_fails(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            job_dir = root / "runs" / "q-fail"
            job_dir.mkdir(parents=True)
            active = root / "runs" / ".active"
            active.mkdir()
            (active / "q-fail").touch()
            result_file = job_dir / "result.json"
            rec = TaskRecord(
                task_id="q-fail",
                prompt="p",
                repo_dir=str(root),
                exec_cwd=str(root),
                job_dir=str(job_dir),
                result_file=str(result_file),
            )
            events = []
            rec._on_event = events.append
            stats = []
            with (
                mock.patch("ligong.server.atomic_write_json", side_effect=OSError("disk full")),
                mock.patch(
                    "ligong.server.record_task_stats",
                    side_effect=lambda payload: stats.append(payload),
                ),
                mock.patch("ligong.tasks.read_antigravity_turn_tokens", return_value=None),
            ):
                _publish(rec, "completed")

            done_events = [e for e in events if e.get("kind") == "done"]
            self.assertEqual(len(done_events), 1)
            self.assertEqual(done_events[0]["status"], "failed")
            self.assertIn("disk full", done_events[0]["error"])
            self.assertEqual(rec.status, "failed")
            self.assertIn("Cannot persist task result", rec.error or "")
            self.assertIsNone(rec.result_file)
            self.assertNotIn("result_file", rec.to_full_dict())
            self.assertEqual(len(stats), 1)
            self.assertEqual(stats[0]["status"], "failed")
            meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["status"], "failed")
            self.assertIsNone(meta["result_file"])
            self.assertIn("Cannot persist task result", meta["error"])
            self.assertFalse(result_file.exists())
            self.assertFalse((job_dir / "result.json.staged").exists())
            self.assertFalse((active / "q-fail").exists())

    def test_managed_worktree_followup_resolves_path_rules_from_original_repo(self) -> None:
        from ligong import git_ops
        from ligong.git_ops import resolve_managed_repo_dir

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
            (repo / "base.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "add", "base.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
            repo_resolved = str(repo.resolve())

            state_file = root / "state.json"
            state_file.write_text(
                json.dumps({"path_rules": [{"path": repo_resolved, "action": "codex"}]}),
                encoding="utf-8",
            )
            env = {
                "LIGONG_STATE_FILE": str(state_file),
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "CODEX_BIN": "/nonexistent/codex",
                "QODERCLI_BIN": "/nonexistent/qodercli",
            }
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", root / "worktrees"),
            ):
                worktree_path, _branch = asyncio.run(
                    git_ops.create_worktree(
                        repo_resolved, "q-route01", worktree_name="routing", require_review=True
                    )
                )
                nested = Path(worktree_path) / "src"
                nested.mkdir()
                self.assertEqual(resolve_managed_repo_dir(worktree_path), repo_resolved)
                self.assertEqual(resolve_managed_repo_dir(str(nested)), repo_resolved)
                self.assertEqual(cli_module._resolve_rule_backend(None, worktree_path), "codex")
                record = asyncio.run(
                    _prepare_task_record(
                        "follow up",
                        worktree_path,
                        use_worktree=False,
                        worktree_name=None,
                        model="TestModel",
                    )
                )
                self.assertEqual(record.backend, "codex")

    def test_cli_run_auto_routes_backend_from_path_rule_and_explicit_flag_wins(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / "repo"
            repo.mkdir()
            state_file = root / "state.json"
            state_file.write_text(
                json.dumps({"path_rules": [{"path": str(repo), "action": "codex"}]}),
                encoding="utf-8",
            )

            class _FakeRecord:
                task_id = "q-test"
                status = "completed"

                def to_full_dict(self) -> dict:
                    return {"ok": True, "status": "completed"}

            parser = build_parser()

            def run_and_capture(argv: list[str]) -> dict:
                args = parser.parse_args(argv)
                buf = StringIO()
                with (
                    mock.patch.dict(
                        os.environ, {"LIGONG_STATE_FILE": str(state_file)}, clear=False
                    ),
                    mock.patch.object(cli_module, "check_recursion_guard", return_value=None),
                    mock.patch.object(
                        cli_module,
                        "_prepare_task_record",
                        mock.AsyncMock(return_value=_FakeRecord()),
                    ) as prepare,
                    mock.patch.object(cli_module, "_execute_task", mock.AsyncMock()),
                    redirect_stdout(buf),
                ):
                    rc = asyncio.run(cli_module._cmd_run(args))
                self.assertEqual(rc, 0)
                return prepare.await_args.kwargs

            routed = run_and_capture(["run", "--cwd", str(repo), "fix bug"])
            self.assertEqual(routed["backend"], "codex")

            overridden = run_and_capture(
                ["run", "--cwd", str(repo), "-b", "qoder", "fix bug"]
            )
            self.assertEqual(overridden["backend"], "qoder")

    def test_disable_path_rule_hard_blocks_prepare_and_start(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            disabled_dir = root / "learnspace" / "proj"
            disabled_dir.mkdir(parents=True)
            runs_dir = root / "runs"
            state_file = root / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "path_rules": [
                            {"path": str(root / "learnspace"), "action": "disable"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "LIGONG_STATE_FILE": str(state_file),
                "LIGONG_RUNS_DIR": str(runs_dir),
                "QODERCLI_BIN": "/nonexistent/qodercli",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(
                        _prepare_task_record(
                            "do work",
                            str(disabled_dir),
                            use_worktree=False,
                            worktree_name=None,
                            model="Auto",
                            backend="qoder",
                        )
                    )
                self.assertIn("disabled", str(ctx.exception).lower())

                parser = build_parser()
                args = parser.parse_args(
                    ["start", "--cwd", str(disabled_dir), "--no-worktree", "do work"]
                )
                buf = StringIO()
                with (
                    mock.patch.object(cli_module, "check_recursion_guard", return_value=None),
                    redirect_stdout(buf),
                ):
                    rc = asyncio.run(cli_module._cmd_start(args))
                self.assertEqual(rc, 2)
                payload = json.loads(buf.getvalue())
                self.assertFalse(payload["ok"])
                self.assertIn("disabled", payload["error"].lower())
                self.assertFalse(runs_dir.exists())


if __name__ == "__main__":
    unittest.main()
