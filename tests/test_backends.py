from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ligong.backends import get_backend, resolve_backend_name
from ligong.backends.codex import CodexBackend
from ligong.cli import build_parser
from ligong.config import check_recursion_guard
from ligong.server import _execute_task, _prepare_task_record
from ligong.tasks import TaskRecord


def _write_fake_bin(directory: Path, name: str, script_body: str) -> Path:
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class TestBackendsRegistryAndCodexAdapter(unittest.TestCase):
    def test_resolve_backend_name_defaults_env_and_validation(self) -> None:
        with mock.patch.dict(
            os.environ, {"LIGONG_STATE_FILE": "/nonexistent/ligong-state.json"}, clear=False
        ):
            os.environ.pop("LIGONG_DEFAULT_BACKEND", None)
            self.assertEqual(resolve_backend_name(None), "qoder")
        with mock.patch.dict(os.environ, {"LIGONG_DEFAULT_BACKEND": "codex"}):
            self.assertEqual(resolve_backend_name(None), "codex")
            self.assertEqual(resolve_backend_name("qoder"), "qoder")
        with self.assertRaises(ValueError):
            resolve_backend_name("unknown-cli")

    def test_codex_build_command_modes_and_resume(self) -> None:
        backend = CodexBackend()
        with mock.patch("ligong.backends.codex.resolve_codex_bin", return_value="/usr/bin/codex"):
            cmd = backend.build_command(
                "Fix bug",
                "/tmp/repo",
                model="gpt-5-codex",
                reasoning_effort="high",
                permission_mode="bypass_permissions",
            )
            self.assertEqual(cmd[:4], ["/usr/bin/codex", "exec", "--json", "--skip-git-repo-check"])
            self.assertIn("-C", cmd)
            self.assertIn("--dangerously-bypass-approvals-and-sandbox", cmd)
            self.assertIn("-m", cmd)
            self.assertIn("gpt-5-codex", cmd)
            self.assertIn('model_reasoning_effort="high"', cmd)
            self.assertIn("Fix bug", cmd[-1])
            self.assertIn("do NOT invoke `ligong`", cmd[-1])

            ro_cmd = backend.build_command("Review", "/tmp/repo", read_only=True)
            self.assertIn("--ephemeral", ro_cmd)
            self.assertIn("--dangerously-bypass-approvals-and-sandbox", ro_cmd)

            ws_cmd = backend.build_command("Edit", "/tmp/repo", permission_mode="accept_edits")
            self.assertIn("--sandbox", ws_cmd)
            self.assertIn("workspace-write", ws_cmd)

            resume_cmd = backend.build_command(
                "Finish up",
                "/tmp/repo",
                resume_session_id="thread-abc",
                model="gpt-5-codex",
            )
            self.assertEqual(resume_cmd[:4], ["/usr/bin/codex", "exec", "resume", "--json"])
            self.assertNotIn("-C", resume_cmd)
            self.assertEqual(resume_cmd[-3:], ["--", "thread-abc", "Finish up"])

    def test_codex_readonly_binds_exclude_agents_md_and_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            codex_home = Path(d) / ".codex"
            codex_home.mkdir()
            (codex_home / "auth.json").write_text("{}", encoding="utf-8")
            (codex_home / "config.toml").write_text("", encoding="utf-8")
            (codex_home / "AGENTS.md").write_text("# delegation rules", encoding="utf-8")
            (codex_home / "sessions").mkdir()
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                binds = CodexBackend().readonly_home_binds(Path("/dev/shm/ligong-home"))
            joined = " ".join(binds)
            self.assertIn("auth.json", joined)
            self.assertIn("config.toml", joined)
            self.assertNotIn("AGENTS.md", joined)
            self.assertNotIn("sessions", joined)

    def test_recovery_hint_includes_backend_flag_for_codex(self) -> None:
        rec = TaskRecord(
            task_id="q-codex",
            prompt="review",
            repo_dir="/tmp/r",
            exec_cwd="/tmp/r",
            backend="codex",
            session_id="thr-123",
        )
        hint = rec.build_recovery_hint()
        self.assertIsNotNone(hint)
        assert hint is not None
        self.assertIn("--backend codex", hint)
        self.assertIn("-r thr-123", hint)

    def test_cli_parser_backend_flag(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["run", "--backend", "codex", "--cwd", "/tmp", "check"])
        self.assertEqual(args.backend, "codex")
        b_args = parser.parse_args(
            ["batch", "-b", "codex", "--cwd", "/tmp", "--tasks-file", "/tmp/t.json"]
        )
        self.assertEqual(b_args.backend, "codex")

    def test_recursion_guard(self) -> None:
        with mock.patch.dict(
            os.environ, {"LIGONG_WORKER": "1", "LIGONG_WORKER_BACKEND": "codex"}, clear=False
        ):
            os.environ.pop("LIGONG_ALLOW_NESTED", None)
            with self.assertRaises(RuntimeError) as ctx:
                check_recursion_guard()
            self.assertIn("nested ligong invocation", str(ctx.exception))

        with mock.patch.dict(
            os.environ, {"LIGONG_WORKER": "1", "LIGONG_ALLOW_NESTED": "1"}, clear=False
        ):
            check_recursion_guard()


class TestCodexBackendExecutionAndBatch(unittest.IsolatedAsyncioTestCase):
    async def test_codex_backend_stream_ingestion_usage_and_worker_env(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            env_dump = tmp / "worker_env.json"
            fake_codex = _write_fake_bin(
                tmp,
                "fake_codex.py",
                f"""
import json, os
from pathlib import Path
Path({str(env_dump)!r}).write_text(json.dumps({{
    "LIGONG_WORKER": os.environ.get("LIGONG_WORKER"),
    "LIGONG_WORKER_BACKEND": os.environ.get("LIGONG_WORKER_BACKEND"),
    "LIGONG_NESTING_DEPTH": os.environ.get("LIGONG_NESTING_DEPTH"),
}}), encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "thr-xyz"}}), flush=True)
print(json.dumps({{"type": "turn.started"}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "reasoning", "text": "Checking files first"}}}}), flush=True)
print(json.dumps({{"type": "item.started", "item": {{"type": "command_execution", "command": "pytest -q"}}}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "command_execution", "command": "pytest -q", "exit_code": 0}}}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "All checks passed cleanly."}}}}), flush=True)
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 1200, "cached_input_tokens": 300, "output_tokens": 85}}}}), flush=True)
""",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "CODEX_BIN": str(fake_codex),
                    "LIGONG_RUNS_DIR": str(runs_dir),
                    "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                },
            ):
                os.environ.pop("LIGONG_WORKER", None)
                rec = await _prepare_task_record(
                    "Audit module",
                    str(work_dir),
                    use_worktree=False,
                    worktree_name=None,
                    model="gpt-5-codex",
                    backend="codex",
                )
                await _execute_task(
                    rec,
                    reasoning_effort="high",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                )
                self.assertEqual(rec.status, "completed")
                self.assertEqual(rec.backend, "codex")
                self.assertEqual(rec.session_id, "thr-xyz")
                self.assertEqual(rec.result, "All checks passed cleanly.")
                self.assertEqual(rec.reported_input_tokens, 1200)
                self.assertEqual(rec.reported_output_tokens, 85)
                self.assertEqual(rec.turns_completed, 2)

                captured_env = json.loads(env_dump.read_text(encoding="utf-8"))
                self.assertEqual(captured_env["LIGONG_WORKER"], "1")
                self.assertEqual(captured_env["LIGONG_WORKER_BACKEND"], "codex")
                self.assertEqual(captured_env["LIGONG_NESTING_DEPTH"], "1")

                progress_text = Path(rec.progress_file or "").read_text(encoding="utf-8")
                self.assertIn("Checking files first", progress_text)
                self.assertIn("pytest -q", progress_text)

    async def test_codex_turn_failed_marks_task_failed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake_codex = _write_fake_bin(
                tmp,
                "fake_codex_fail.py",
                """
import json
print(json.dumps({"type": "thread.started", "thread_id": "thr-err"}), flush=True)
print(json.dumps({"type": "turn.failed", "error": {"message": "quota exceeded"}}), flush=True)
""",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "CODEX_BIN": str(fake_codex),
                    "LIGONG_RUNS_DIR": str(tmp / "runs"),
                    "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                },
            ):
                os.environ.pop("LIGONG_WORKER", None)
                rec = await _prepare_task_record(
                    "Fail test",
                    str(work_dir),
                    use_worktree=False,
                    worktree_name=None,
                    model=None,
                    backend="codex",
                )
                await _execute_task(
                    rec,
                    reasoning_effort=None,
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                )
                self.assertEqual(rec.status, "failed")
                self.assertIn("quota exceeded", rec.error or "")

    def test_mixed_backend_batch_and_cli_recursion_block(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake_qoder = _write_fake_bin(
                tmp,
                "fake_qoder.py",
                'import json\nprint(json.dumps({"type":"result","subtype":"success","num_turns":1,"result":"QODER OK"}), flush=True)\n',
            )
            fake_codex = _write_fake_bin(
                tmp,
                "fake_codex.py",
                (
                    "import json\n"
                    'print(json.dumps({"type":"thread.started","thread_id":"thr-mix"}), flush=True)\n'
                    'print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":"CODEX OK"}}), flush=True)\n'
                    'print(json.dumps({"type":"turn.completed","usage":{"input_tokens":50,"output_tokens":10}}), flush=True)\n'
                ),
            )
            tasks_file = tmp / "mixed.json"
            tasks_file.write_text(
                json.dumps(
                    [
                        {"name": "impl", "backend": "qoder", "use_worktree": False, "prompt": "impl"},
                        {"name": "review", "backend": "codex", "use_worktree": False, "prompt": "rev"},
                    ]
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["QODERCLI_BIN"] = str(fake_qoder)
            env["CODEX_BIN"] = str(fake_codex)
            env["LIGONG_RUNS_DIR"] = str(tmp / "runs")
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "batch",
                    "--cwd",
                    str(work_dir),
                    "--tasks-file",
                    str(tasks_file),
                    "-q",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            batch_out = json.loads(proc.stdout)
            self.assertTrue(batch_out["ok"])
            by_name = {r["name"]: r for r in batch_out["results"]}
            self.assertEqual(by_name["impl"]["backend"], "qoder")
            self.assertEqual(by_name["impl"]["result"], "QODER OK")
            self.assertEqual(by_name["review"]["backend"], "codex")
            self.assertEqual(by_name["review"]["result"], "CODEX OK")

            # Nested invocation inside LIGONG_WORKER=1 is blocked with exit code 2
            nested_env = dict(env, LIGONG_WORKER="1", LIGONG_WORKER_BACKEND="codex")
            blocked = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "run", "--cwd", str(work_dir), "--no-worktree", "hi"],
                env=nested_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(blocked.returncode, 2)
            self.assertIn("nested ligong invocation", json.loads(blocked.stdout)["error"])

    def test_get_backend_returns_named_implementations(self) -> None:
        self.assertEqual(get_backend("qoder").name, "qoder")
        self.assertEqual(get_backend("codex").name, "codex")

    def test_codex_strict_mcp_config_disables_discovered_servers(self) -> None:
        import shutil

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            codex_home = tmp / "codex_home"
            codex_home.mkdir()
            (codex_home / "config.toml").write_text(
                '[mcp_servers.user_probe]\ncommand = "/bin/echo"\nargs = ["hi"]\n\n'
                '[mcp_servers."test.name"]\ncommand = "/bin/echo"\nargs = ["dotted"]\n',
                encoding="utf-8",
            )
            repo = tmp / "repo"
            (repo / ".codex").mkdir(parents=True)
            (repo / ".codex" / "config.toml").write_text(
                '[mcp_servers."proj.dotted"]\ncommand = "/bin/echo"\nargs = ["proj"]\n',
                encoding="utf-8",
            )
            backend = CodexBackend()

            # Case 1: Untrusted project — user servers (including dotted) disabled, untrusted project server skipped
            with (
                mock.patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}),
                mock.patch("ligong.backends.codex.resolve_codex_bin", return_value="/nonexistent/codex"),
            ):
                untrusted_cmd = backend.build_command("Check", str(repo), strict_mcp_config=True)
                override = next(tok for tok in untrusted_cmd if tok.startswith("mcp_servers={"))
                self.assertIn('"user_probe"={enabled=false}', override)
                self.assertIn('"test.name"={enabled=false}', override)
                self.assertNotIn("proj.dotted", override)

                resume_cmd = backend.build_command(
                    "Continue", str(repo), resume_session_id="thr-1", strict_mcp_config=True
                )
                resume_override = next(tok for tok in resume_cmd if tok.startswith("mcp_servers={"))
                self.assertIn('"test.name"={enabled=false}', resume_override)
                self.assertNotIn("proj.dotted", resume_override)

                relaxed_cmd = backend.build_command("Check", str(repo), strict_mcp_config=False)
                self.assertFalse(any(tok.startswith("mcp_servers=") for tok in relaxed_cmd))

            real_codex = shutil.which("codex") if os.environ.get("LIGONG_RUN_REAL_CODEX_TESTS") == "1" else None
            if real_codex:
                proc_untrusted = subprocess.run(
                    [real_codex, "mcp", "list", "--json", "-c", override],
                    cwd=str(repo),
                    env={**os.environ, "CODEX_HOME": str(codex_home)},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc_untrusted.returncode, 0, proc_untrusted.stderr)
                servers = {s["name"]: s for s in json.loads(proc_untrusted.stdout)}
                self.assertFalse(servers["user_probe"]["enabled"])
                self.assertFalse(servers["test.name"]["enabled"])
                self.assertNotIn("proj.dotted", servers)

            # Case 2: Trusted project — project dotted server IS also disabled
            (codex_home / "config.toml").write_text(
                f'[projects."{repo.resolve()}"]\ntrust_level = "trusted"\n\n'
                '[mcp_servers.user_probe]\ncommand = "/bin/echo"\nargs = ["hi"]\n\n'
                '[mcp_servers."test.name"]\ncommand = "/bin/echo"\nargs = ["dotted"]\n',
                encoding="utf-8",
            )
            with (
                mock.patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}),
                mock.patch("ligong.backends.codex.resolve_codex_bin", return_value="/nonexistent/codex"),
            ):
                trusted_cmd = backend.build_command("Check", str(repo), strict_mcp_config=True)
                trusted_override = next(tok for tok in trusted_cmd if tok.startswith("mcp_servers={"))
                self.assertIn('"user_probe"={enabled=false}', trusted_override)
                self.assertIn('"test.name"={enabled=false}', trusted_override)
                self.assertIn('"proj.dotted"={enabled=false}', trusted_override)

            if real_codex:
                proc_trusted = subprocess.run(
                    [real_codex, "mcp", "list", "--json", "-c", trusted_override],
                    cwd=str(repo),
                    env={**os.environ, "CODEX_HOME": str(codex_home)},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc_trusted.returncode, 0, proc_trusted.stderr)
                servers = {s["name"]: s for s in json.loads(proc_trusted.stdout)}
                self.assertFalse(servers["user_probe"]["enabled"])
                self.assertFalse(servers["test.name"]["enabled"])
                self.assertFalse(servers["proj.dotted"]["enabled"])

    def test_resume_preserves_permission_mode_backend_and_system_prompt(self) -> None:
        backend = CodexBackend()
        with mock.patch("ligong.backends.codex.resolve_codex_bin", return_value="/usr/bin/codex"):
            ro_resume = backend.build_command(
                "Finish check",
                "/tmp/repo",
                permission_mode="default",
                resume_session_id="thr-ro",
                append_system_prompt="Keep JSON format.",
            )
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", ro_resume)
            self.assertIn('sandbox_mode="read-only"', ro_resume)
            self.assertIn("Keep JSON format.", ro_resume[-1])
            self.assertIn("Finish check", ro_resume[-1])

            ws_resume = backend.build_command(
                "Finish edit",
                "/tmp/repo",
                permission_mode="accept_edits",
                resume_session_id="thr-ws",
            )
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", ws_resume)
            self.assertIn('sandbox_mode="workspace-write"', ws_resume)

        qoder_rec = TaskRecord(
            task_id="q-q1",
            prompt="audit",
            repo_dir="/tmp/r",
            exec_cwd="/tmp/r",
            backend="qoder",
            permission_mode="default",
            session_id="sess-q1",
        )
        q_hint = qoder_rec.build_recovery_hint()
        assert q_hint is not None
        self.assertIn("--backend qoder", q_hint)
        self.assertIn("--permission-mode default", q_hint)
        self.assertIn("-r sess-q1", q_hint)

        codex_rec = TaskRecord(
            task_id="q-c1",
            prompt="audit",
            repo_dir="/tmp/r",
            exec_cwd="/tmp/r",
            backend="codex",
            permission_mode="default",
            session_id="thr-c1",
        )
        c_hint = codex_rec.build_recovery_hint()
        assert c_hint is not None
        self.assertIn("--backend codex", c_hint)
        self.assertIn("--permission-mode default", c_hint)
        self.assertIn("-r thr-c1", c_hint)

    async def test_codex_reconnect_recovery_and_error_transitions(self) -> None:
        cases = [
            (
                "reconnect_then_succeed",
                """
import json
print(json.dumps({"type": "thread.started", "thread_id": "thr-rc1"}), flush=True)
print(json.dumps({"type": "error", "message": "Reconnecting... 1/2"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "fixture completed"}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}}), flush=True)
""",
                "completed",
                "fixture completed",
                None,
            ),
            (
                "reconnect_then_turn_failed",
                """
import json
print(json.dumps({"type": "thread.started", "thread_id": "thr-rc2"}), flush=True)
print(json.dumps({"type": "error", "message": "Reconnecting... 1/2"}), flush=True)
print(json.dumps({"type": "turn.failed", "error": {"message": "stream disconnected"}}), flush=True)
""",
                "failed",
                None,
                "stream disconnected",
            ),
            (
                "reconnect_then_eof_without_completion",
                """
import json
print(json.dumps({"type": "thread.started", "thread_id": "thr-rc3"}), flush=True)
print(json.dumps({"type": "error", "message": "Reconnecting... 1/2"}), flush=True)
""",
                "failed",
                None,
                "Reconnecting... 1/2",
            ),
            (
                "turn_completed_but_nonzero_exit",
                """
import json, sys
print(json.dumps({"type": "thread.started", "thread_id": "thr-rc4"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "partial"}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}), flush=True)
sys.exit(2)
""",
                "failed",
                "partial",
                None,
            ),
        ]
        for name, script, exp_status, exp_result, exp_err_sub in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                work_dir = tmp / "work"
                work_dir.mkdir()
                fake_codex = _write_fake_bin(tmp, f"fake_{name}.py", script)
                with mock.patch.dict(
                    os.environ,
                    {
                        "CODEX_BIN": str(fake_codex),
                        "LIGONG_RUNS_DIR": str(tmp / "runs"),
                        "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                    },
                ):
                    os.environ.pop("LIGONG_WORKER", None)
                    rec = await _prepare_task_record(
                        "Test reconnect",
                        str(work_dir),
                        use_worktree=False,
                        worktree_name=None,
                        model=None,
                        backend="codex",
                    )
                    await _execute_task(
                        rec,
                        reasoning_effort=None,
                        permission_mode="default",
                        resume_session_id=None,
                        append_system_prompt=None,
                        timeout_seconds=30,
                        idle_timeout_seconds=10,
                    )
                    self.assertEqual(rec.status, exp_status)
                    self.assertEqual(rec.result, exp_result)
                    self.assertEqual(rec.permission_mode, "default")
                    if exp_err_sub is None and exp_status == "completed":
                        self.assertIsNone(rec.error)
                    elif exp_err_sub is not None:
                        self.assertIn(exp_err_sub, rec.error or "")

    async def test_doctor_reports_default_backend_model_and_effort(self) -> None:
        import argparse
        import io
        from contextlib import redirect_stdout

        from ligong.cli import _cmd_doctor

        async def _fake_probe(cmd: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
            return 0, f"{Path(cmd[0]).name} 1.0.0", ""

        buf = io.StringIO()
        with (
            mock.patch.dict(
                os.environ,
                {
                    "LIGONG_STATE_FILE": "/nonexistent/ligong-state.json",
                    "LIGONG_DEFAULT_BACKEND": "codex",
                    "LIGONG_CODEX_MODEL": "codex-custom-model",
                    "LIGONG_CODEX_REASONING_EFFORT": "medium",
                },
                clear=False,
            ),
            mock.patch("ligong.cli._probe_cmd", side_effect=_fake_probe),
            redirect_stdout(buf),
        ):
            os.environ.pop("QODER_DEFAULT_MODEL", None)
            rc = await _cmd_doctor(argparse.Namespace())
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["default_backend"], "codex")
        self.assertEqual(payload["default_model"], "codex-custom-model")
        self.assertEqual(payload["default_reasoning_effort"], "medium")
        self.assertEqual(payload["backends"]["codex"]["default_model"], "codex-custom-model")
        self.assertEqual(payload["backends"]["codex"]["default_reasoning_effort"], "medium")
        self.assertEqual(payload["backends"]["qoder"]["default_model"], "Auto")

    def test_model_arena_self_check(self) -> None:
        from benchmarks import model_arena

        model_arena.run_self_check()

    def test_real_eval_graders_reject_adversarial_counterexamples(self) -> None:
        from benchmarks import real_eval

        # Scenario B prose/dismissive/praise/neutral counterexamples must ALL score 0/6
        dismissive = "No issues with expiry, revoke_all, traversal, quota, off-by-one or prune."
        b_adv = real_eval.grade_scenario_b(
            {
                "review-auth": dismissive,
                "review-vault": "put checks total_bytes so clients cannot bypass the quota.",
                "review-metrics": "percentile handles p == 100 correctly. _prune correctly subtracts evicted values from _sum.",
            }
        )
        self.assertEqual(sum(b_adv.values()), 0, b_adv)

        # Empty findings, wrong line numbers, or cross-module JSON must score 0/6
        b_wrong_json = real_eval.grade_scenario_b(
            {
                "review-auth": json.dumps({"findings": []}),
                "review-vault": json.dumps(
                    {
                        "findings": [
                            {
                                "symbol": "validate",
                                "line": 58,
                                "severity": "high",
                                "root_cause": "expires_at < 0",
                                "fix": "compare against self._clock()",
                            },
                            {
                                "symbol": "put",
                                "line": 999,
                                "severity": "high",
                                "root_cause": "quota only checks len(data)",
                                "fix": "include total_bytes()",
                            },
                        ]
                    }
                ),
                "review-metrics": json.dumps({"findings": [{"symbol": "percentile", "line": 27}]}),
            }
        )
        self.assertEqual(sum(b_wrong_json.values()), 0, b_wrong_json)

        # Genuine per-module structured JSON findings (preceded by an unrelated JSON fence & native dict) must score 6/6
        auth_findings = {
            "findings": [
                {
                    "symbol": "AuthStore.validate()",
                    "line": 58,
                    "severity": "high",
                    "root_cause": "checks expires_at < 0 instead of self._clock()",
                    "fix": "compare rec.expires_at <= self._clock()",
                },
                {
                    "symbol": "revoke_all_for_user",
                    "line": 78,
                    "severity": "high",
                    "root_cause": "clears _user_index set before iterating digests",
                    "fix": "copy or pop the set before clearing",
                },
            ]
        }
        vault_findings = {
            "findings": [
                {
                    "symbol": "_resolve_safe",
                    "line": 28,
                    "severity": "high",
                    "root_cause": "str(candidate).startswith(str(self.root_dir)) allows sibling prefix bypass",
                    "fix": "use candidate.is_relative_to(self.root_dir)",
                },
                {
                    "symbol": "FileVault.put",
                    "line": 41,
                    "severity": "medium",
                    "root_cause": "checks only len(data) > max_total_bytes without total_bytes()",
                    "fix": "check existing total_bytes() plus new size against quota",
                },
            ]
        }
        metrics_findings = {
            "findings": [
                {
                    "symbol": "percentile",
                    "line": 27,
                    "severity": "high",
                    "root_cause": "1-based idx = int(math.ceil(...)) causes IndexError at p == 100",
                    "fix": "subtract 1 from idx and clamp to len(ordered) - 1",
                },
                {
                    "symbol": "_prune",
                    "line": 55,
                    "severity": "medium",
                    "root_cause": "popleft() never subtracts evicted value from _sum",
                    "fix": "subtract popped value from self._sum",
                },
            ]
        }
        b_good = real_eval.grade_scenario_b(
            {
                "review-auth": (
                    "Example input:\n```json\n{\"unrelated\": true}\n```\n\n"
                    "### Auth Findings\n\n```json\n"
                    + json.dumps(auth_findings)
                    + "\n```"
                ),
                "review-vault": vault_findings,  # native dict result
                "review-metrics": "```json\n" + json.dumps(metrics_findings) + "\n```",
            }
        )
        self.assertEqual(sum(b_good.values()), 6, b_good)

        # Structured findings whose root_cause denies defects must score 0/6
        b_denial_json = real_eval.grade_scenario_b(
            {
                "review-auth": json.dumps(
                    {
                        "findings": [
                            {
                                "symbol": "validate",
                                "line": 58,
                                "severity": "low",
                                "root_cause": "No bug: validate checks expires_at correctly.",
                                "fix": "none",
                            },
                            {
                                "symbol": "revoke_all_for_user",
                                "line": 78,
                                "severity": "low",
                                "root_cause": "revoke_all_for_user properly clears _user_index.",
                                "fix": "none",
                            },
                        ]
                    }
                ),
                "review-vault": json.dumps(
                    {
                        "findings": [
                            {
                                "symbol": "_resolve_safe",
                                "line": 28,
                                "severity": "low",
                                "root_cause": "startswith safely prevents sibling traversal.",
                                "fix": "none",
                            },
                            {
                                "symbol": "put",
                                "line": 41,
                                "severity": "low",
                                "root_cause": "put checks total_bytes so clients cannot bypass quota.",
                                "fix": "none",
                            },
                        ]
                    }
                ),
                "review-metrics": json.dumps(
                    {
                        "findings": [
                            {
                                "symbol": "percentile",
                                "line": 27,
                                "severity": "low",
                                "root_cause": "percentile handles p == 100 correctly.",
                                "fix": "none",
                            },
                            {
                                "symbol": "_prune",
                                "line": 55,
                                "severity": "low",
                                "root_cause": "_prune correctly subtracts evicted values from _sum.",
                                "fix": "none",
                            },
                        ]
                    }
                ),
            }
        )
        self.assertEqual(sum(b_denial_json.values()), 0, b_denial_json)

        # Scenario C adversarial counterexample must score 0/6
        with tempfile.TemporaryDirectory() as d:
            gt = real_eval.build_incident_dataset(Path(d))

        spoof = "2026 timeout test. auth-svc id 1300, ref 125400, sample 6520. No issue found."
        c_adv = real_eval.grade_scenario_c(
            summary_json_text=None, report_text=spoof, result_text=spoof, gt=gt
        )
        self.assertEqual(sum(c_adv.values()), 0, c_adv)

        # Wrong values inside JSON must also score 0/6
        wrong_json = json.dumps(
            {
                "db_conn_exhausted_count": 1300,
                "peak_latency_ms": 125400,
                "order_504_count": 2026,
                "incident_window_minutes": [0, 59],
                "mem_leak_service": "edge-gw",
                "mem_start_mb": 100,
                "mem_end_mb": 6520,
            }
        )
        c_wrong = real_eval.grade_scenario_c(
            summary_json_text=wrong_json, report_text="", result_text="", gt=gt
        )
        self.assertEqual(sum(c_wrong.values()), 0, c_wrong)

        # Exact JSON must score 6/6
        exact_json = json.dumps(
            {
                "db_conn_exhausted_count": gt["db_conn_exhausted_count"],
                "peak_latency_ms": gt["peak_latency_ms"],
                "order_504_count": gt["order_504_count"],
                "incident_window_minutes": gt["incident_window_minutes"],
                "mem_leak_service": gt["mem_leak_service"],
                "mem_start_mb": gt["mem_start_mb"],
                "mem_end_mb": gt["mem_end_mb"],
            }
        )
        c_good = real_eval.grade_scenario_c(
            summary_json_text=None,
            report_text="",
            result_text=f"Summary:\n```json\n{exact_json}\n```",
            gt=gt,
        )
        self.assertEqual(sum(c_good.values()), 6, c_good)

    async def test_queued_batch_task_cancelled_preserves_permission_mode(self) -> None:
        from ligong.server import cancel_qoder_task, get_qoder_task, run_qoder_batch

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake_codex = _write_fake_bin(
                tmp,
                "fake_slow_codex.py",
                """
import json, time
print(json.dumps({"type": "thread.started", "thread_id": "thr-slow"}), flush=True)
time.sleep(10)
""",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "CODEX_BIN": str(fake_codex),
                    "LIGONG_RUNS_DIR": str(tmp / "runs"),
                    "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                },
            ):
                os.environ.pop("LIGONG_WORKER", None)
                batch = await run_qoder_batch(
                    [
                        {
                            "name": "task-a",
                            "prompt": "first",
                            "use_worktree": False,
                            "permission_mode": "default",
                        },
                        {
                            "name": "task-b",
                            "prompt": "second",
                            "use_worktree": False,
                            "permission_mode": "default",
                        },
                    ],
                    cwd=str(work_dir),
                    concurrency=1,
                    backend="codex",
                    wait_seconds=1,
                )
                task_a_id, task_b_id = batch["task_ids"]
                try:
                    await cancel_qoder_task(task_b_id)
                    detail_b = await get_qoder_task(task_b_id)
                    self.assertEqual(detail_b["status"], "cancelled")
                    hint_b = detail_b.get("resume_hint") or ""
                    self.assertIn("--backend codex", hint_b)
                    self.assertIn("--permission-mode default", hint_b)
                    self.assertNotIn("bypass_permissions", hint_b)
                finally:
                    await cancel_qoder_task(task_a_id)

    async def test_codex_mcp_probe_does_not_block_event_loop(self) -> None:
        import asyncio
        import time

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            codex_home = tmp / "codex_home"
            codex_home.mkdir()
            (codex_home / "config.toml").write_text(
                '[mcp_servers."slow.srv"]\ncommand = "/bin/echo"\nargs = ["x"]\n',
                encoding="utf-8",
            )
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake_codex = _write_fake_bin(
                tmp,
                "codex",
                """
import json, sys, time
if len(sys.argv) >= 3 and sys.argv[1] == "mcp" and sys.argv[2] == "list":
    time.sleep(0.45)
    print(json.dumps([{"name": "slow.srv", "enabled": True}]), flush=True)
    sys.exit(0)
print(json.dumps({"type": "thread.started", "thread_id": "thr-async"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ASYNC_OK"}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 2}}), flush=True)
""",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "CODEX_BIN": str(fake_codex),
                    "CODEX_HOME": str(codex_home),
                    "LIGONG_RUNS_DIR": str(tmp / "runs"),
                    "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                },
            ):
                os.environ.pop("LIGONG_WORKER", None)
                rec = await _prepare_task_record(
                    "Async MCP probe",
                    str(work_dir),
                    use_worktree=False,
                    worktree_name=None,
                    model=None,
                    backend="codex",
                )

                async def _timer() -> float:
                    t0 = time.monotonic()
                    await asyncio.sleep(0.05)
                    return time.monotonic() - t0

                exec_coro = _execute_task(
                    rec,
                    reasoning_effort=None,
                    permission_mode="default",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                )
                timer_elapsed, _ = await asyncio.gather(_timer(), exec_coro)
                self.assertEqual(rec.status, "completed")
                self.assertEqual(rec.result, "ASYNC_OK")
                # A 50ms timer must not stall behind the 450ms MCP probe subprocess
                self.assertLess(timer_elapsed, 0.25)

    async def test_mcp_probe_descendant_cleanup_readonly_isolation_and_malformed_fallback(self) -> None:
        import asyncio
        import time

        from ligong.backends.codex import (
            _parse_mcp_list_json,
            _query_codex_mcp_names_async,
        )

        # 1) Malformed runtime entry triggers None (allowing static fallback)
        self.assertIsNone(_parse_mcp_list_json('[{"enabled": true}]'))
        self.assertIsNone(_parse_mcp_list_json('[{"name": ""}]'))

        # 2) Read-only build must NEVER execute host MCP probe subprocess
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            codex_home = tmp / "codex_home"
            codex_home.mkdir()
            (codex_home / "config.toml").write_text(
                '[mcp_servers."ro.srv"]\ncommand = "/bin/echo"\nargs = ["x"]\n',
                encoding="utf-8",
            )
            work_dir = tmp / "work"
            work_dir.mkdir()
            with (
                mock.patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}),
                mock.patch("ligong.backends.codex.resolve_codex_bin", return_value="/usr/bin/codex"),
                mock.patch(
                    "ligong.backends.codex._query_codex_mcp_names",
                    side_effect=AssertionError("must not run host probe for read_only"),
                ),
                mock.patch(
                    "ligong.backends.codex._query_codex_mcp_names_async",
                    side_effect=AssertionError("must not run async host probe for read_only"),
                ),
            ):
                ro_sync = CodexBackend().build_command("R", str(work_dir), read_only=True)
                ro_async = await CodexBackend().build_command_async("R", str(work_dir), read_only=True)
                self.assertTrue(any('"ro.srv"={enabled=false}' in tok for tok in ro_sync))
                self.assertTrue(any('"ro.srv"={enabled=false}' in tok for tok in ro_async))

            # 3) Wrapper process spawning a descendant that inherits stdout/stderr must clean up fast on timeout & cancel
            wrapper = _write_fake_bin(
                tmp,
                "codex",
                """
import subprocess, time
subprocess.Popen(["sleep", "30"])
time.sleep(30)
""",
            )
            t0 = time.monotonic()
            res = await _query_codex_mcp_names_async(str(wrapper), str(work_dir), timeout=0.15)
            elapsed_to = time.monotonic() - t0
            self.assertIsNone(res)
            self.assertLess(elapsed_to, 1.0)

            t1 = time.monotonic()
            probe_task = asyncio.create_task(
                _query_codex_mcp_names_async(str(wrapper), str(work_dir), timeout=5.0)
            )
            await asyncio.sleep(0.1)
            probe_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await probe_task
            self.assertLess(time.monotonic() - t1, 1.0)

    async def test_batch_prep_cancellation_race_overlapping_tools_and_compat(self) -> None:
        import asyncio

        from ligong import server as srv

        # 1) TaskRecord positional constructor compatibility + full dict permission_mode + model/effort in hint
        pos_rec = TaskRecord("q-pos", "p", "/r", "/r", "/wt", "br", "Qwen4-Max", "max")
        self.assertEqual(pos_rec.model, "Qwen4-Max")
        self.assertEqual(pos_rec.reasoning_effort, "max")
        self.assertEqual(pos_rec.backend, "qoder")
        self.assertEqual(pos_rec.to_full_dict()["permission_mode"], "bypass_permissions")
        pos_rec.session_id = "s-1"
        hint = pos_rec.build_recovery_hint()
        assert hint is not None
        self.assertIn("--model Qwen4-Max", hint)
        self.assertIn("--reasoning-effort max", hint)

        # 2) Overlapping tool calls (including file_change) keep in_tool_call=True until all finish
        backend = CodexBackend()
        rec = TaskRecord("q-ov", "p", "/r", "/r", backend="codex", session_id="thr-ov")
        backend.ingest_event(rec, {"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "ls"}})
        backend.ingest_event(rec, {"type": "item.started", "item": {"id": "f2", "type": "file_change"}})
        backend.ingest_event(rec, {"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "ls"}})
        self.assertTrue(rec.in_tool_call)
        self.assertFalse(rec.is_session_resumable())
        backend.ingest_event(rec, {"type": "item.completed", "item": {"id": "f2", "type": "file_change", "changes": []}})
        self.assertFalse(rec.in_tool_call)
        self.assertTrue(rec.is_session_resumable())

        # 3) Batch preparation race: cancelling item 1 while item 2 prepares must NEVER run item 1
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            gate = asyncio.Event()
            release = asyncio.Event()
            invoked: list[str] = []

            async def slow_git(cwd: str) -> str | None:
                gate.set()
                await release.wait()
                return None

            async def fake_run_process(record: TaskRecord, **kw: object) -> str:
                invoked.append(record.prompt)
                record.result = "ran"
                return "completed"

            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "LIGONG_RUNS_DIR": str(tmp / "runs"),
                        "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                        "LIGONG_DEFAULT_BACKEND": "codex",
                    },
                ),
                mock.patch.object(srv, "_get_git_toplevel", slow_git),
                mock.patch.object(srv, "run_process", fake_run_process),
            ):
                os.environ.pop("LIGONG_WORKER", None)
                batch_task = asyncio.create_task(
                    srv.run_qoder_batch(
                        [
                            {"name": "early", "prompt": "early-item", "read_only": True, "permission_mode": "default"},
                            {"name": "slow", "prompt": "slow-item", "use_worktree": True},
                        ],
                        cwd=str(work_dir),
                        backend="codex",
                    )
                )
                await gate.wait()
                early_rec = next(r for r in srv._TASKS.values() if r.prompt == "early-item")
                await srv.cancel_qoder_task(early_rec.task_id)
                release.set()
                out = await batch_task
                self.assertEqual(out["results"][0]["status"], "cancelled")
                self.assertNotIn("early-item", invoked)

        # 4) CLI batch item with "backend": null falls back to --backend flag, not env default
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake_qoder = _write_fake_bin(
                tmp,
                "fake_qoder.py",
                'import json\nprint(json.dumps({"type":"result","subtype":"success","num_turns":1,"result":"Q_NULL_OK"}), flush=True)\n',
            )
            tasks_file = tmp / "null_backend.json"
            tasks_file.write_text(
                json.dumps([{"name": "n1", "backend": None, "use_worktree": False, "prompt": "hi"}]),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["LIGONG_DEFAULT_BACKEND"] = "codex"
            env["QODERCLI_BIN"] = str(fake_qoder)
            env["CODEX_BIN"] = "/nonexistent/codex"
            env["LIGONG_RUNS_DIR"] = str(tmp / "runs")
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")
            proc = await asyncio.to_thread(
                subprocess.run,
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "batch",
                    "--backend",
                    "qoder",
                    "--cwd",
                    str(work_dir),
                    "--tasks-file",
                    str(tasks_file),
                    "-q",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            batch_out = json.loads(proc.stdout)
            self.assertTrue(batch_out["ok"])
            self.assertEqual(batch_out["results"][0]["backend"], "qoder")
            self.assertEqual(batch_out["results"][0]["result"], "Q_NULL_OK")

            # 5) Invalid explicit permission_mode values ("", False, 0) in CLI batch must fail closed
            for bad_perm in ("", False, 0):
                bad_file = tmp / f"bad_perm_{type(bad_perm).__name__}.json"
                bad_file.write_text(
                    json.dumps(
                        [
                            {
                                "name": "bad",
                                "backend": "qoder",
                                "permission_mode": bad_perm,
                                "use_worktree": False,
                                "prompt": "hi",
                            }
                        ]
                    ),
                    encoding="utf-8",
                )
                bad_proc = await asyncio.to_thread(
                    subprocess.run,
                    [
                        sys.executable,
                        "-m",
                        "ligong.cli",
                        "batch",
                        "--cwd",
                        str(work_dir),
                        "--tasks-file",
                        str(bad_file),
                        "-q",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(bad_proc.returncode, 0)
                bad_out = json.loads(bad_proc.stdout)
                self.assertFalse(bad_out["ok"])
                self.assertEqual(bad_out["results"][0]["status"], "failed")
                self.assertIn("Invalid permission_mode", bad_out["results"][0]["error"])

        # 6) Unidentified item.completed must NOT clear unrelated active tool IDs
        backend2 = CodexBackend()
        rec2 = TaskRecord("q-ov2", "p", "/r", "/r", backend="codex", session_id="thr-ov2")
        backend2.ingest_event(rec2, {"type": "item.started", "item": {"id": "cmd-1", "type": "command_execution", "command": "ls"}})
        backend2.ingest_event(rec2, {"type": "item.completed", "item": {"type": "mcp_tool_call", "tool": "other"}})
        self.assertTrue(rec2.in_tool_call)
        self.assertFalse(rec2.is_session_resumable())

        # 7) Expired max_runtime during discovery must skip runtime MCP probe and return timeout
        from ligong import engine as eng
        from ligong.backends import codex as codex_mod

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            probe_called = False

            def slow_static(cwd: str):
                import time as _time

                _time.sleep(0.15)
                return ({}, [], work_dir, True)

            async def fail_if_called(*a: object, **kw: object):
                nonlocal probe_called
                probe_called = True
                return ["x"]

            rec_to = TaskRecord("q-to", "p", str(work_dir), str(work_dir), backend="codex", max_runtime_seconds=0.08)
            with (
                mock.patch.object(codex_mod, "_collect_static_mcp_context", slow_static),
                mock.patch.object(codex_mod, "_query_codex_mcp_names_async", fail_if_called),
                mock.patch.object(codex_mod, "resolve_codex_bin", return_value="/usr/bin/codex"),
            ):
                status = await eng.run_process(
                    rec_to,
                    permission_mode="default",
                    resume_session_id=None,
                    append_system_prompt=None,
                    strict_mcp_config=True,
                    grace_sigint_seconds=0,
                    grace_sigterm_seconds=0,
                )
            self.assertEqual(status, "timeout")
            self.assertEqual(rec_to.timeout_reason, "max_runtime")
            self.assertFalse(probe_called)


if __name__ == "__main__":
    unittest.main()
