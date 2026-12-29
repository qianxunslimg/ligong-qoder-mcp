import asyncio
import contextlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ligong import git_ops
from ligong.cli import _cmd_doctor, _compact_task_payload, build_parser
from ligong.engine import _make_child_preexec
from ligong.git_ops import merge_worktree_branch, review_worktree
from ligong.jobs import (
    format_event_line,
    inspect_job,
    list_jobs,
    prune_stale_active_markers,
    stop_job,
    task_icon,
)
from ligong.server import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_RUNTIME_SECONDS,
    TaskRecord,
    _await_task_safely,
    _execute_task,
    _prepare_task_record,
)
from ligong.setup import upsert_codex_mcp_toml


def _write_fake_qoder(directory: Path, name: str, script_body: str) -> Path:
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _init_git_repo(work_dir: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=work_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=work_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=work_dir, check=True)
    (work_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=work_dir, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=work_dir, check=True)


class TestIdleWatchdogAndGracefulStop(unittest.IsolatedAsyncioTestCase):
    async def test_active_task_survives_beyond_idle_timeout(self) -> None:
        """A task emitting regular turns must NOT be killed even when total time > idle_timeout."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_active.py",
                """
import json, time
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-active"}), flush=True)
for i in range(1, 5):
    time.sleep(0.18)
    print(json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": f"Step {i} done"}]}
    }), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 4, "result": "ALL 4 STEPS OK", "session_id": "sess-active"}), flush=True)
""",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "LIGONG_DEFAULT_BACKEND": "qoder",
                    "QODERCLI_BIN": str(fake),
                    "CODEX_BIN": "/nonexistent/codex",
                    "LIGONG_RUNS_DIR": str(runs_dir),
                    "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                },
            ):
                rec = await _prepare_task_record(
                    "Do 4 steps", str(work_dir), use_worktree=False, worktree_name=None, model="TestModel"
                )
                await _execute_task(
                    rec,
                    reasoning_effort="max",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=0,  # unlimited wall-clock
                    idle_timeout_seconds=0.45,  # total runtime ~0.75s > 0.45s!
                    max_diff_chars=5000,
                    grace_sigint_seconds=0.3,
                    grace_sigterm_seconds=0.3,
                )
                self.assertEqual(rec.status, "completed")
                self.assertEqual(rec.turns_completed, 4)
                self.assertEqual(rec.result, "ALL 4 STEPS OK")
                full = rec.to_full_dict()
                self.assertTrue(Path(full["progress_file"]).exists())
                self.assertIn("Step 1 done", Path(full["progress_file"]).read_text(encoding="utf-8"))
                self.assertTrue(Path(full["result_file"]).exists())

    async def test_stalled_mid_tool_triggers_idle_watchdog_graceful_sigint_and_safe_handoff(self) -> None:
        """Stalling inside a tool_use must gracefully stop, preserve ALL notes, and avoid broken -r."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_stall_tool.py",
                """
import json, signal, sys, time
def on_sigint(signum, frame):
    sys.exit(130)
signal.signal(signal.SIGINT, on_sigint)
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-midtool"}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Finding alpha verified."}]}}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Finding beta verified."}]}}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "grep -r huge ."}}]}}), flush=True)
time.sleep(30)
""",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "LIGONG_DEFAULT_BACKEND": "qoder",
                    "QODERCLI_BIN": str(fake),
                    "CODEX_BIN": "/nonexistent/codex",
                    "LIGONG_RUNS_DIR": str(runs_dir),
                    "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                },
            ):
                rec = await _prepare_task_record(
                    "Audit files", str(work_dir), use_worktree=False, worktree_name=None, model="TestModel"
                )
                await _execute_task(
                    rec,
                    reasoning_effort="max",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=60,
                    idle_timeout_seconds=0.35,
                    max_diff_chars=5000,
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec.status, "timeout")
                self.assertEqual(rec.timeout_reason, "idle_timeout")
                self.assertEqual(rec.termination_method, "sigint")
                self.assertTrue(rec.in_tool_call)
                full = rec.to_full_dict()
                self.assertFalse(full["session_resumable"])
                self.assertIn("Finding alpha verified.", full["partial_text"])
                self.assertIn("Finding beta verified.", full["partial_text"])
                self.assertNotIn("-r sess-midtool", full["resume_hint"])
                self.assertIn("progress.md", full["resume_hint"])
                self.assertTrue(len(full["tool_trace_tail"]) == 1)

    async def test_no_edit_spin_guardrail_and_max_turns_cap(self) -> None:
        """Stop write tasks that spin with zero edits, allow Edit/Bash-modified/read-only runs, and enforce max_turns."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            # Initialize a git repo so `_has_workspace_modifications` can verify Bash edits too
            await asyncio.to_thread(_init_git_repo, work_dir)

            # 1) Pure read/Bash spin with zero edits trips `no_edit_spin` cleanly
            fake_spin = _write_fake_qoder(
                tmp,
                "fake_spin.py",
                """
import json, signal, sys, time
signal.signal(signal.SIGINT, lambda s, f: sys.exit(0))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-spin"}), flush=True)
for i in range(1, 30):
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": f"git log -{i}"}}]}}), flush=True)
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}), flush=True)
    time.sleep(0.1)
time.sleep(10)
""",
            )
            env_spin = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "QODERCLI_BIN": str(fake_spin),
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(runs_dir),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }
            with mock.patch.dict(os.environ, env_spin):
                rec = await _prepare_task_record(
                    "Fix 4 issues", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                    max_turns=25,
                    no_edit_turns=4,
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec.status, "timeout")
                self.assertEqual(rec.timeout_reason, "no_edit_spin")
                self.assertGreaterEqual(rec.turns_completed, 4)
                self.assertLess(rec.turns_completed, 20)
                self.assertIn("zero file edits", rec.error or "")

            # 2) Worker editing via Bash (no Edit tool call) is NOT falsely stopped by `no_edit_spin`
            fake_bash_edit = _write_fake_qoder(
                tmp,
                "fake_bash_edit.py",
                """
import json, pathlib, sys, time
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-bash"}), flush=True)
pathlib.Path("app.py").write_text("x = 2\\n", encoding="utf-8")
for i in range(1, 7):
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": f"pytest -k t{i}"}}]}}), flush=True)
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}), flush=True)
    time.sleep(0.02)
print(json.dumps({"type": "result", "subtype": "success", "result": "updated via bash", "num_turns": 6}), flush=True)
""",
            )
            with mock.patch.dict(os.environ, {**env_spin, "QODERCLI_BIN": str(fake_bash_edit)}):
                rec2 = await _prepare_task_record(
                    "Update via script", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec2,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                    max_turns=25,
                    no_edit_turns=3,
                )
                self.assertEqual(rec2.status, "completed")
                self.assertEqual(rec2.result, "updated via bash")

            # 3) `max_turns` safety cap stops runaway runs even after edits
            fake_runaway = _write_fake_qoder(
                tmp,
                "fake_runaway.py",
                """
import json, signal, sys, time
signal.signal(signal.SIGINT, lambda s, f: sys.exit(0))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-max"}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "app.py"}}]}}), flush=True)
print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}), flush=True)
for i in range(2, 30):
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": f"echo {i}"}}]}}), flush=True)
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}), flush=True)
    time.sleep(0.08)
time.sleep(10)
""",
            )
            with mock.patch.dict(os.environ, {**env_spin, "QODERCLI_BIN": str(fake_runaway)}):
                rec3 = await _prepare_task_record(
                    "Runaway edit loop", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec3,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                    max_turns=5,
                    no_edit_turns=3,
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec3.status, "timeout")
                self.assertEqual(rec3.timeout_reason, "max_turns")
                self.assertGreaterEqual(rec3.write_tool_calls, 1)
                self.assertIn("max_turns", rec3.error or "")

    async def test_qoder_error_diagnostics_captured_from_errors_array_and_raw_stdout(self) -> None:
        """Surface qodercli JSON `errors` array, `type=error`, raw stdout, and stderr into error/events."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()

            # 1) result event with errors[] array & empty stderr (e.g. API ECONNREFUSED)
            fake_api_err = _write_fake_qoder(
                tmp,
                "fake_api_err.py",
                """
import json, sys
print(json.dumps({
    "type": "result",
    "subtype": "error_during_execution",
    "is_error": True,
    "num_turns": 0,
    "errors": ["API Error: ECONNREFUSED: Unable to connect."],
    "error_code": 500,
}), flush=True)
sys.exit(1)
""",
            )
            env_base = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(runs_dir),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }
            with mock.patch.dict(os.environ, {**env_base, "QODERCLI_BIN": str(fake_api_err)}):
                rec1 = await _prepare_task_record(
                    "Check API failure", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec1,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=15,
                    idle_timeout_seconds=10,
                )
                self.assertEqual(rec1.status, "failed")
                self.assertIn("500", rec1.error or "")
                self.assertIn("ECONNREFUSED", rec1.error or "")
                self.assertNotIn("empty or invalid result event", rec1.error or "")
                done_line = format_event_line(
                    {"kind": "done", "status": "failed", "turns_completed": 0, "error": rec1.error}
                )
                self.assertIn("ECONNREFUSED", done_line)

            # 2) non-JSON stdout error with empty stderr & exit code 1
            fake_raw_out = _write_fake_qoder(
                tmp,
                "fake_raw_out.py",
                """
import sys
print("Authentication expired: please run qodercli login", flush=True)
sys.exit(1)
""",
            )
            with mock.patch.dict(os.environ, {**env_base, "QODERCLI_BIN": str(fake_raw_out)}):
                rec2 = await _prepare_task_record(
                    "Check raw stdout failure", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec2,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=15,
                    idle_timeout_seconds=10,
                )
                self.assertEqual(rec2.status, "failed")
                self.assertIn("Authentication expired", rec2.error or "")
                full2 = rec2.to_full_dict()
                self.assertIn("Authentication expired: please run qodercli login", full2.get("raw_stdout_tail", []))
                meta2 = json.loads((Path(rec2.job_dir) / "meta.json").read_text(encoding="utf-8"))
                self.assertIn("Authentication expired", meta2.get("error") or "")

            # 3) stderr-only failure surfaces stderr directly inside record.error
            fake_stderr = _write_fake_qoder(
                tmp,
                "fake_stderr.py",
                """
import sys
print("Not logged in · Please run /login", file=sys.stderr, flush=True)
sys.exit(1)
""",
            )
            with mock.patch.dict(os.environ, {**env_base, "QODERCLI_BIN": str(fake_stderr)}):
                rec3 = await _prepare_task_record(
                    "Check stderr failure", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec3,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=15,
                    idle_timeout_seconds=10,
                )
                self.assertEqual(rec3.status, "failed")
                self.assertIn("Not logged in", rec3.error or "")

    async def test_stalled_between_turns_after_tool_result_is_resumable(self) -> None:
        """If tool_result returned and SIGINT exited cleanly, session_resumable is True with -r hint."""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_stall_clean.py",
                """
import json, signal, sys, time
signal.signal(signal.SIGINT, lambda s, f: sys.exit(0))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-clean"}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}}]}}), flush=True)
print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Ready to summarize"}]}}), flush=True)
time.sleep(30)
""",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "LIGONG_DEFAULT_BACKEND": "qoder",
                    "QODERCLI_BIN": str(fake),
                    "CODEX_BIN": "/nonexistent/codex",
                    "LIGONG_RUNS_DIR": str(runs_dir),
                    "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
                },
            ):
                rec = await _prepare_task_record(
                    "Review", str(work_dir), use_worktree=False, worktree_name=None, model="TestModel"
                )
                await _execute_task(
                    rec,
                    reasoning_effort="max",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=60,
                    idle_timeout_seconds=0.35,
                    max_diff_chars=5000,
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec.status, "timeout")
                self.assertFalse(rec.in_tool_call)
                full = rec.to_full_dict()
                self.assertTrue(full["session_resumable"])
                self.assertIn("-r sess-clean", full["resume_hint"])

    async def test_await_task_safely_handles_cancelled_bg_task(self) -> None:
        rec = TaskRecord(task_id="q-cancel", prompt="p", repo_dir="/tmp", exec_cwd="/tmp")

        async def _never() -> None:
            await asyncio.sleep(60)

        rec._bg_task = asyncio.create_task(_never())
        rec._bg_task.cancel()
        rec.status = "cancelled"
        out = await _await_task_safely(rec, 1)
        self.assertEqual(out["status"], "cancelled")

    async def test_managed_worktree_incremental_diff_but_review_and_merge_stay_cumulative(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            repo = tmp / "repo"
            repo.mkdir()
            await asyncio.to_thread(_init_git_repo, repo)

            fake = _write_fake_qoder(
                tmp,
                "fake_spec_edit.py",
                """
import json, pathlib, sys
spec = json.loads(sys.argv[-1])
for name, content in spec.items():
    pathlib.Path(name).write_text(content, encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 1, "result": "edited"}), flush=True)
""",
            )
            env = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "QODERCLI_BIN": str(fake),
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(runs_dir),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }
            large_a = "a line\n" * 3000

            async def _run(prompt_spec: dict[str, str], cwd: str, *, use_worktree: bool, worktree_name=None):
                rec = await _prepare_task_record(
                    json.dumps(prompt_spec),
                    str(cwd),
                    use_worktree=use_worktree,
                    worktree_name=worktree_name,
                    model="TestModel",
                )
                await _execute_task(
                    rec,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                    max_diff_chars=25000,
                    no_edit_turns=0,
                )
                return rec

            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
            ):
                rec1 = await _run(
                    {"a.py": large_a}, str(repo), use_worktree=True, worktree_name="incremental"
                )
                self.assertEqual(rec1.status, "completed")
                self.assertEqual(rec1.diff_scope, "cumulative")
                self.assertIn("a.py", rec1.git_diff)

                rec2 = await _run({"z.py": "z content\n"}, rec1.worktree_path, use_worktree=False)
                self.assertEqual(rec2.status, "completed")
                self.assertEqual(rec2.diff_scope, "turn_incremental")
                self.assertEqual(rec2.base_commit, rec1.base_commit)
                self.assertIn("z.py", rec2.git_diff)
                self.assertNotIn("a.py", rec2.git_diff)
                self.assertIn("z.py", rec2.git_status)
                self.assertNotIn("a.py", rec2.git_status)

                rec3 = await _run({}, rec1.worktree_path, use_worktree=False)
                self.assertEqual(rec3.status, "completed")
                self.assertEqual(rec3.diff_scope, "turn_incremental")
                self.assertEqual(rec3.git_diff, "")
                self.assertEqual(rec3.git_status, "")

                review = await review_worktree(
                    str(repo), rec1.worktree_path, rec1.branch, rec3.task_id
                )
                self.assertIn("a.py", review["git_diff"])
                self.assertIn("z.py", review["git_diff"])
                merge = await merge_worktree_branch(
                    str(repo), rec1.worktree_path, rec1.branch, cleanup=True
                )
                self.assertTrue(merge["ok"], merge)

            self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), large_a)
            self.assertEqual((repo / "z.py").read_text(encoding="utf-8"), "z content\n")

    async def test_managed_followup_falls_back_to_cumulative_after_manual_edit_and_timeout(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            repo = tmp / "repo"
            repo.mkdir()
            await asyncio.to_thread(_init_git_repo, repo)

            fake_ok = _write_fake_qoder(
                tmp,
                "fake_ok_followup.py",
                """
import json, pathlib, sys
spec = json.loads(sys.argv[-1])
for name, content in spec.items():
    pathlib.Path(name).write_text(content, encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 1, "result": "edited"}), flush=True)
""",
            )
            fake_hang = _write_fake_qoder(
                tmp,
                "fake_hang_followup.py",
                """
import json, pathlib, signal, sys, time
signal.signal(signal.SIGINT, lambda s, f: sys.exit(130))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-dirty"}), flush=True)
spec = json.loads(sys.argv[-1])
for name, content in spec.items():
    pathlib.Path(name).write_text(content, encoding="utf-8")
time.sleep(30)
""",
            )
            env_base = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(runs_dir),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }

            async def _run(
                fake: Path,
                spec: dict[str, str],
                cwd: str,
                *,
                use_worktree: bool,
                worktree_name: str | None = None,
                idle_timeout: float = 10,
            ):
                with mock.patch.dict(os.environ, {**env_base, "QODERCLI_BIN": str(fake)}):
                    rec = await _prepare_task_record(
                        json.dumps(spec),
                        str(cwd),
                        use_worktree=use_worktree,
                        worktree_name=worktree_name,
                        model="TestModel",
                    )
                    await _execute_task(
                        rec,
                        reasoning_effort="auto",
                        permission_mode="bypass_permissions",
                        resume_session_id=None,
                        append_system_prompt=None,
                        timeout_seconds=30,
                        idle_timeout_seconds=idle_timeout,
                        max_diff_chars=25000,
                        no_edit_turns=0,
                        grace_sigint_seconds=0.5,
                        grace_sigterm_seconds=0.3,
                    )
                    return rec

            with mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"):
                rec1 = await _run(
                    fake_ok,
                    {"a.py": "a\n"},
                    str(repo),
                    use_worktree=True,
                    worktree_name="manual-edit",
                )
                self.assertEqual(rec1.status, "completed")
                self.assertEqual(rec1.diff_scope, "cumulative")
                (Path(rec1.worktree_path) / "manual.py").write_text(
                    "manual\n", encoding="utf-8"
                )
                rec2 = await _run(
                    fake_ok, {"b.py": "b\n"}, rec1.worktree_path, use_worktree=False
                )
                self.assertEqual(rec2.status, "completed")
                self.assertEqual(rec2.diff_scope, "cumulative")
                self.assertIn("manual.py", rec2.git_diff)
                self.assertIn("a.py", rec2.git_diff)
                self.assertIn("b.py", rec2.git_diff)

                rec_timeout = await _run(
                    fake_hang,
                    {"dirty.py": "dirty\n"},
                    str(repo),
                    use_worktree=True,
                    worktree_name="dirty-timeout",
                    idle_timeout=0.3,
                )
                self.assertEqual(rec_timeout.status, "timeout")
                rec_follow = await _run(
                    fake_ok,
                    {"after.py": "after\n"},
                    rec_timeout.worktree_path,
                    use_worktree=False,
                )
                self.assertEqual(rec_follow.status, "completed")
                self.assertEqual(rec_follow.diff_scope, "cumulative")
                self.assertIn("dirty.py", rec_follow.git_diff)
                self.assertIn("after.py", rec_follow.git_diff)

    async def test_result_json_published_after_worktree_lock_release_and_done_event(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            repo = tmp / "repo"
            repo.mkdir()
            await asyncio.to_thread(_init_git_repo, repo)
            fake = _write_fake_qoder(
                tmp,
                "fake_publish_order.py",
                """
import json, pathlib, sys
spec = json.loads(sys.argv[-1])
for name, content in spec.items():
    pathlib.Path(name).write_text(content, encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 1, "result": "ok"}), flush=True)
""",
            )
            env = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "QODERCLI_BIN": str(fake),
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(runs_dir),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }
            lock_state = {"held": False}
            original_lock = git_ops._worktree_lock

            @contextlib.asynccontextmanager
            async def tracking_lock(wt: str):
                async with original_lock(wt) as manifest:
                    lock_state["held"] = True
                    try:
                        yield manifest
                    finally:
                        lock_state["held"] = False

            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
                mock.patch.object(git_ops, "_worktree_lock", tracking_lock),
            ):
                rec = await _prepare_task_record(
                    json.dumps({"a.py": "a\n"}),
                    str(repo),
                    use_worktree=True,
                    worktree_name="publish-order",
                    model="TestModel",
                )
                result_path = Path(rec.result_file)
                observations: list[tuple[bool, bool]] = []

                def _on_event(event: dict) -> None:
                    if event.get("kind") == "done":
                        observations.append((lock_state["held"], result_path.exists()))

                rec._on_event = _on_event
                await _execute_task(
                    rec,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                    max_diff_chars=5000,
                    no_edit_turns=0,
                )
                self.assertEqual(rec.status, "completed")
                self.assertEqual(observations, [(False, False)])
                self.assertTrue(result_path.is_file())
                self.assertFalse(result_path.with_name("result.json.staged").exists())


class TestDetachedJobsAndFixes(unittest.TestCase):
    def test_cli_defaults_and_detached_subcommands_parser(self) -> None:
        parser = build_parser()
        run_args = parser.parse_args(["run", "--cwd", "/tmp", "hello"])
        self.assertEqual(run_args.idle_timeout, DEFAULT_IDLE_TIMEOUT_SECONDS)
        self.assertEqual(run_args.timeout, DEFAULT_MAX_RUNTIME_SECONDS)

        start_args = parser.parse_args(["start", "--cwd", "/tmp", "--no-worktree", "long job"])
        self.assertEqual(start_args.command, "start")
        self.assertTrue(start_args.no_worktree)

        wait_args = parser.parse_args(["wait", "q-12345678", "--wait-seconds", "30"])
        self.assertEqual(wait_args.command, "wait")
        self.assertEqual(wait_args.task_id, "q-12345678")
        self.assertEqual(wait_args.wait_seconds, 30)

        self.assertEqual(parser.parse_args(["status", "q-12345678"]).command, "status")
        self.assertEqual(parser.parse_args(["jobs", "--limit", "5"]).limit, 5)
        self.assertEqual(parser.parse_args(["stop", "q-12345678"]).command, "stop")
        watch_args = parser.parse_args(["watch", "--no-follow"])
        self.assertEqual(watch_args.command, "watch")
        self.assertIsNone(watch_args.task_id)
        self.assertTrue(watch_args.no_follow)
        quiet_run = parser.parse_args(["run", "--cwd", "/tmp", "-q", "hi"])
        self.assertTrue(quiet_run.quiet)

    def test_thinking_stream_stderr_heartbeat_quiet_and_watch(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_thinking.py",
                """
import json
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-think"}), flush=True)
print(json.dumps({
    "type": "assistant",
    "message": {
        "content": [
            {"type": "thinking", "thinking": "Inspecting module entry point first"},
            {"type": "tool_use", "name": "Read", "input": {"file_path": "src/app.py"}}
        ]
    }
}), flush=True)
print(json.dumps({
    "type": "assistant",
    "message": {
        "reasoning_content": "Everything looks consistent now",
        "content": [{"type": "text", "text": "Summary complete"}]
    }
}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 2, "result": "DONE", "session_id": "sess-think"}), flush=True)
""",
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["LIGONG_DEFAULT_BACKEND"] = "qoder"
            env["QODERCLI_BIN"] = str(fake)
            env["CODEX_BIN"] = "/nonexistent/codex"
            env["LIGONG_RUNS_DIR"] = str(runs_dir)
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")

            # 1) Normal run: pure JSON on stdout, live 1-line heartbeats on stderr
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "run",
                    "--cwd",
                    str(work_dir),
                    "--no-worktree",
                    "Analyze app",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "completed")
            self.assertIn("💭 Inspecting module entry point first", proc.stderr)
            self.assertIn("🔧 Read(src/app.py)", proc.stderr)
            self.assertIn("💭 Everything looks consistent now", proc.stderr)
            self.assertIn("✅ completed", proc.stderr)

            progress_md = Path(data["progress_file"]).read_text(encoding="utf-8")
            self.assertIn("Thinking", progress_md)
            self.assertIn("Inspecting module entry point first", progress_md)
            self.assertIn("Everything looks consistent now", progress_md)

            # 2) ligong watch replays the latest finished run cleanly
            watch_proc = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "watch", "--no-follow"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Inspecting module entry point first", watch_proc.stdout)
            self.assertIn("Read(src/app.py)", watch_proc.stdout)
            self.assertIn("✅ completed", watch_proc.stdout)

            # 3) --quiet suppresses stderr heartbeats completely
            quiet_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "run",
                    "--cwd",
                    str(work_dir),
                    "--no-worktree",
                    "--quiet",
                    "Analyze quietly",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(quiet_proc.stdout)["status"], "completed")
            self.assertEqual(quiet_proc.stderr.strip(), "")

    def test_detached_start_wait_status_jobs_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_detached.py",
                """
import json, time
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-bg"}), flush=True)
time.sleep(0.2)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Detached work done"}]}}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 1, "result": "BG SUCCESS", "session_id": "sess-bg"}), flush=True)
""",
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["LIGONG_DEFAULT_BACKEND"] = "qoder"
            env["QODERCLI_BIN"] = str(fake)
            env["CODEX_BIN"] = "/nonexistent/codex"
            env["LIGONG_RUNS_DIR"] = str(runs_dir)
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")

            start_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "start",
                    "--cwd",
                    str(work_dir),
                    "--no-worktree",
                    "Run detached job",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            started = json.loads(start_proc.stdout)
            self.assertTrue(started["ok"])
            task_id = started["task_id"]

            wait_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "wait",
                    task_id,
                    "--poll-interval",
                    "0.1",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            waited = json.loads(wait_proc.stdout)
            self.assertEqual(waited["status"], "completed")
            self.assertEqual(waited["result"], "BG SUCCESS")

            inspected = inspect_job(task_id, runs_dir=runs_dir)
            self.assertTrue(inspected["ok"])
            self.assertEqual(inspected["result"], "BG SUCCESS")

            listed = list_jobs(limit=10, runs_dir=runs_dir)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["task_id"], task_id)

    def test_prune_stale_active_markers_removes_dead_and_finished_only(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs_dir = Path(d) / "runs"
            active = runs_dir / ".active"
            active.mkdir(parents=True)
            live_pid = os.getpid()
            dead_pid = 999_999_999

            def _job(name: str, meta: dict | None, *, write_result: bool = False) -> None:
                job_dir = runs_dir / name
                job_dir.mkdir(parents=True, exist_ok=True)
                if meta is not None:
                    (job_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
                if write_result:
                    (job_dir / "result.json").write_text(
                        json.dumps({"status": "completed"}), encoding="utf-8"
                    )
                (active / name).write_text("", encoding="utf-8")

            _job(
                "q-finished",
                {"status": "running", "worker_pid": live_pid},
                write_result=True,
            )
            _job("q-dead", {"status": "running", "worker_pid": dead_pid})
            _job("q-nometa", None)
            _job("q-completed", {"status": "completed", "worker_pid": live_pid})
            _job("q-live", {"status": "running", "worker_pid": live_pid})
            _job("q-live-pid", {"status": "running", "pid": live_pid})
            (active / "q-dir").mkdir()
            try:
                (active / "q-symlink").symlink_to(active / "q-live")
            except OSError:
                pass

            removed = prune_stale_active_markers(runs_dir)
            self.assertEqual(removed, 4)
            for name in ("q-finished", "q-dead", "q-nometa", "q-completed"):
                self.assertFalse((active / name).exists(), name)
            for name in ("q-live", "q-live-pid"):
                self.assertTrue((active / name).is_file(), name)
            self.assertTrue((active / "q-dir").is_dir())
            if (active / "q-symlink").is_symlink():
                self.assertTrue((active / "q-symlink").is_symlink())

            # list_jobs / inspect_job prune zombie markers on entry.
            _job("q-auto-list", {"status": "running", "worker_pid": dead_pid})
            list_jobs(limit=50, runs_dir=runs_dir)
            self.assertFalse((active / "q-auto-list").exists())

            _job("q-auto-inspect", {"status": "completed", "worker_pid": live_pid})
            inspected = inspect_job("q-live", runs_dir=runs_dir)
            self.assertEqual(inspected["status"], "running")
            self.assertFalse((active / "q-auto-inspect").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX session preexec helper")
    def test_make_child_preexec_spawns_in_fresh_session(self) -> None:
        preexec = _make_child_preexec()
        self.assertTrue(callable(preexec))
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import os; print(os.getsid(0) == os.getpid() and os.getpgrp() == os.getpid())",
            ],
            preexec_fn=preexec,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "True")

    def test_detached_stop_gracefully_terminates_hanging_worker(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_hang.py",
                """
import json, signal, sys, time
signal.signal(signal.SIGINT, lambda s, f: sys.exit(130))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-hang"}), flush=True)
time.sleep(60)
""",
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["LIGONG_DEFAULT_BACKEND"] = "qoder"
            env["QODERCLI_BIN"] = str(fake)
            env["CODEX_BIN"] = "/nonexistent/codex"
            env["LIGONG_RUNS_DIR"] = str(runs_dir)
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")

            start_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "start",
                    "--cwd",
                    str(work_dir),
                    "--no-worktree",
                    "Hang",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            task_id = json.loads(start_proc.stdout)["task_id"]
            stopped = stop_job(task_id, runs_dir=runs_dir, grace_seconds=2.0)
            self.assertTrue(stopped["ok"])
            self.assertIn(stopped["status"], ("stopped", "killed", "cancelled"))

    def test_batch_handles_non_dict_items_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            tasks_file = tmp / "bad.json"
            tasks_file.write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "batch",
                    "--cwd",
                    str(tmp),
                    "--tasks-file",
                    str(tasks_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            out = json.loads(proc.stdout)
            self.assertFalse(out["ok"])
            self.assertEqual(out["results"][0]["status"], "failed")
            self.assertIn("JSON object", out["results"][0]["error"])

    def test_semantic_task_icons(self) -> None:
        self.assertEqual(task_icon(), "🛠️")
        self.assertEqual(task_icon(read_only=True), "🔍")
        self.assertEqual(task_icon(read_only=True, output_dir="/tmp/out"), "📊")
        self.assertEqual(task_icon(batch=True), "⚡")
        line = format_event_line({"kind": "start", "label": "rev", "read_only": True})
        self.assertIn("🔍 rev", line)
        line_rep = format_event_line(
            {"kind": "start", "label": "rep", "read_only": True, "output_dir": "/tmp/out"}
        )
        self.assertIn("📊 rep", line_rep)

    def test_cli_compact_stdout_vs_full_json_and_disk_result(self) -> None:
        compacted = _compact_task_payload(
            {
                "task_id": "q-1",
                "status": "completed",
                "result": "ok",
                "error": None,
                "worktree_path": None,
                "stderr": "",
                "git_diff": "",
                "read_only": False,
                "idle_seconds": 0.0,
                "preexisting_files_excluded": 0,
                "idle_timeout_seconds": 0,
                "max_runtime_seconds": 0,
                "usage": {
                    "reported_input_tokens": 0,
                    "reported_output_tokens": 0,
                    "context_usage_ratio": 0.0,
                    "duration_api_ms": 0,
                    "estimated_prompt_tokens": 12,
                    "estimated_output_tokens": 3,
                },
            }
        )
        self.assertNotIn("error", compacted)
        self.assertNotIn("stderr", compacted)
        self.assertNotIn("git_diff", compacted)
        self.assertNotIn("read_only", compacted)
        self.assertNotIn("idle_seconds", compacted)
        self.assertEqual(compacted["idle_timeout_seconds"], 0)
        self.assertEqual(compacted["max_runtime_seconds"], 0)
        self.assertEqual(
            compacted["usage"],
            {"estimated_prompt_tokens": 12, "estimated_output_tokens": 3},
        )

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_ok.py",
                'import json\nprint(json.dumps({"type":"result","subtype":"success","num_turns":1,"result":"OK"}), flush=True)\n',
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["LIGONG_DEFAULT_BACKEND"] = "qoder"
            env["QODERCLI_BIN"] = str(fake)
            env["CODEX_BIN"] = "/nonexistent/codex"
            env["LIGONG_RUNS_DIR"] = str(runs_dir)
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")

            compact_proc = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "run", "--cwd", str(work_dir), "--no-worktree", "-q", "hi"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(len(compact_proc.stdout.strip().splitlines()), 1)
            compact_data = json.loads(compact_proc.stdout)
            self.assertNotIn("stderr", compact_data)
            self.assertNotIn("worktree_path", compact_data)
            disk_result = json.loads(Path(compact_data["result_file"]).read_text(encoding="utf-8"))
            self.assertIn("stderr", disk_result)
            self.assertIn("worktree_path", disk_result)

            full_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "run",
                    "--cwd",
                    str(work_dir),
                    "--no-worktree",
                    "-q",
                    "--full-json",
                    "hi",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertGreater(len(full_proc.stdout.strip().splitlines()), 5)
            full_data = json.loads(full_proc.stdout)
            self.assertIn("stderr", full_data)
            self.assertIn("worktree_path", full_data)

    def test_compact_task_payload_truncates_large_result_without_touching_source(self) -> None:
        big = "x" * 25000
        with tempfile.TemporaryDirectory() as d:
            result_file = Path(d) / "result.json"
            result_file.write_text("{}", encoding="utf-8")
            payload = {
                "task_id": "q-1",
                "status": "completed",
                "result": big,
                "result_file": str(result_file),
            }
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LIGONG_MAX_RESULT_CHARS", None)
                compact = _compact_task_payload(payload)
            self.assertTrue(compact["result_truncated"])
            self.assertTrue(compact["result"].startswith("x" * 16000))
            self.assertNotIn("x" * 16001, compact["result"])
            self.assertIn("result truncated at 16000 chars", compact["result"])
            self.assertIn("full output (25000 chars)", compact["result"])
            self.assertIn(str(result_file), compact["result"])
            self.assertEqual(compact["result_file"], str(result_file))
            self.assertEqual(len(payload["result"]), 25000)

            missing = dict(payload, result_file=str(Path(d) / "missing.json"))
            with mock.patch.dict(os.environ, {"LIGONG_MAX_RESULT_CHARS": "100"}, clear=False):
                compact_missing = _compact_task_payload(missing)
            self.assertTrue(compact_missing["result_truncated"])
            self.assertNotIn("result_file", compact_missing)
            self.assertIn("(not persisted to disk)", compact_missing["result"])
            self.assertNotIn("saved in", compact_missing["result"])

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LIGONG_MAX_RESULT_CHARS", None)
            payload = {
                "task_id": "q-1",
                "status": "completed",
                "result": big,
                "result_file": "/tmp/example/result.json",
            }
        with mock.patch.dict(os.environ, {"LIGONG_MAX_RESULT_CHARS": "0"}, clear=False):
            unlimited = _compact_task_payload(payload)
        self.assertEqual(unlimited["result"], big)
        self.assertNotIn("result_truncated", unlimited)

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_big_result.py",
                'import json\nprint(json.dumps({"type":"result","subtype":"success","num_turns":1,"result":"Z"*25000}), flush=True)\n',
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env.pop("LIGONG_MAX_RESULT_CHARS", None)
            env["LIGONG_DEFAULT_BACKEND"] = "qoder"
            env["QODERCLI_BIN"] = str(fake)
            env["CODEX_BIN"] = "/nonexistent/codex"
            env["LIGONG_RUNS_DIR"] = str(runs_dir)
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")

            compact_proc = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "run", "--cwd", str(work_dir), "--no-worktree", "-q", "big"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            compact_data = json.loads(compact_proc.stdout)
            self.assertTrue(compact_data["result_truncated"])
            self.assertIn("result truncated at 16000 chars", compact_data["result"])
            disk_result = json.loads(
                Path(compact_data["result_file"]).read_text(encoding="utf-8")
            )
            self.assertEqual(disk_result["result"], "Z" * 25000)

            full_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ligong.cli",
                    "run",
                    "--cwd",
                    str(work_dir),
                    "--no-worktree",
                    "-q",
                    "--full-json",
                    "big",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            full_data = json.loads(full_proc.stdout)
            self.assertEqual(full_data["result"], "Z" * 25000)
            self.assertNotIn("result_truncated", full_data)

    def test_compact_task_payload_bounds_structured_result_and_error(self) -> None:
        structured = {"answer": "y" * 100, "items": [1, 2, 3]}
        with mock.patch.dict(os.environ, {"LIGONG_MAX_RESULT_CHARS": "50"}, clear=False):
            compact = _compact_task_payload(
                {
                    "task_id": "q-2",
                    "status": "failed",
                    "result": structured,
                    "error": "e" * 100,
                }
            )
            self.assertTrue(compact["result_truncated"])
            self.assertIsInstance(compact["result"], str)
            self.assertIn("result truncated at 50 chars", compact["result"])
            self.assertIn("(not persisted to disk)", compact["result"])
            self.assertIn("error truncated at 50 chars", compact["error"])
            self.assertTrue(compact["error"].startswith("e" * 50))
            self.assertEqual(len(structured["answer"]), 100)

            small = _compact_task_payload({"result": [1, 2, 3]})
            self.assertEqual(small["result"], [1, 2, 3])
            self.assertNotIn("result_truncated", small)

            compact_list = _compact_task_payload({"result": ["z" * 100]})
            self.assertTrue(compact_list["result_truncated"])
            self.assertIsInstance(compact_list["result"], str)
            self.assertIn("result truncated at 50 chars", compact_list["result"])

    def test_wait_and_watch_exit_nonzero_when_result_persistence_failed_with_live_pid(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            task_id = "q-failpersist"
            job_dir = runs_dir / task_id
            job_dir.mkdir(parents=True)
            (runs_dir / ".active").mkdir()
            error = "Cannot persist task result: disk full"
            meta = {
                "task_id": task_id,
                "label": task_id,
                "status": "failed",
                "error": error,
                "turns_completed": 3,
                "started_at": 1000.0,
                "finished_at": 1005.0,
                "last_event_ts": 1005.0,
                "pid": os.getpid(),
                "worker_pid": os.getpid(),
                "detached": True,
                "job_dir": str(job_dir),
                "progress_file": str(job_dir / "progress.md"),
                "result_file": None,
            }
            (job_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            (job_dir / "events.jsonl").write_text(
                json.dumps(
                    {
                        "kind": "done",
                        "status": "failed",
                        "turns_completed": 3,
                        "error": error,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["LIGONG_RUNS_DIR"] = str(runs_dir)

            wait_proc = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "wait", task_id, "--poll-interval", "0.1"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertNotEqual(wait_proc.returncode, 0)
            waited = json.loads(wait_proc.stdout)
            self.assertEqual(waited["status"], "failed")
            self.assertIn("disk full", waited["error"])
            self.assertEqual(waited["turns_completed"], 3)
            self.assertFalse(waited["ok"])
            self.assertNotIn("result_file", waited)

            watch_proc = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "watch", task_id, "--poll-interval", "0.1"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertNotEqual(watch_proc.returncode, 0)
            self.assertIn("Cannot persist task result: disk full", watch_proc.stdout)
            watched = json.loads(watch_proc.stdout.strip().splitlines()[-1])
            self.assertEqual(watched["status"], "failed")
            self.assertEqual(watched["turns_completed"], 3)
            self.assertIn("disk full", watched["error"])
            self.assertFalse(watched["ok"])
            self.assertNotIn("result_file", watched)

    def test_merge_and_clean_by_task_id_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            runs_dir = tmp / "runs"
            wt_root = tmp / "worktrees"
            repo = tmp / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True, capture_output=True)
            (repo / "base.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

            fake = _write_fake_qoder(
                tmp,
                "fake_edit.py",
                (
                    "import json, sys\n"
                    "from pathlib import Path\n"
                    "Path(sys.argv[-1]).write_text('hello\\n', encoding='utf-8')\n"
                    'print(json.dumps({"type":"result","subtype":"success","num_turns":1,"result":"edited"}), flush=True)\n'
                ),
            )
            env = os.environ.copy()
            env.pop("LIGONG_WORKER", None)
            env["LIGONG_DEFAULT_BACKEND"] = "qoder"
            env["QODERCLI_BIN"] = str(fake)
            env["CODEX_BIN"] = "/nonexistent/codex"
            env["LIGONG_RUNS_DIR"] = str(runs_dir)
            env["QODER_MCP_WORKTREE_ROOT"] = str(wt_root)
            env["LIGONG_STATS_FILE"] = str(tmp / "stats.jsonl")

            # 1) ligong run -> ligong merge <task_id>
            run1 = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "run", "--cwd", str(repo), "--worktree-name", "add-a", "-q", "a.txt"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            tid1 = json.loads(run1.stdout)["task_id"]
            merge1 = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "merge", tid1],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(json.loads(merge1.stdout)["ok"])
            self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "hello\n")

            # 2) ligong run -> ligong clean <task_id> --force
            run2 = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "run", "--cwd", str(repo), "--worktree-name", "add-b", "-q", "b.txt"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            tid2 = json.loads(run2.stdout)["task_id"]
            clean2 = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "clean", tid2, "--force"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(json.loads(clean2.stdout)["ok"])
            self.assertFalse((repo / "b.txt").exists())

            # 3) Fail-closed checks: mixed flags, path traversal, missing args
            bad_mix = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "merge", tid1, "--repo", str(repo)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_mix.returncode, 2)
            bad_path = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "merge", "../evil"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_path.returncode, 2)
            missing = subprocess.run(
                [sys.executable, "-m", "ligong.cli", "clean"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(missing.returncode, 2)

    def test_doctor_reports_git_and_bwrap_status(self) -> None:
        import contextlib
        import io

        args = build_parser().parse_args(["doctor"])
        with (
            mock.patch.dict(os.environ, {"LIGONG_DEFAULT_BACKEND": "qoder"}),
            mock.patch("ligong.cli._resolve_qoder_bin", return_value="/nonexistent/qodercli"),
            mock.patch("ligong.cli.resolve_codex_bin", return_value="/nonexistent/codex"),
            mock.patch("ligong.cli.shutil.which", side_effect=lambda name: None if name == "bwrap" else "/usr/bin/git"),
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = asyncio.run(_cmd_doctor(args))
        self.assertEqual(rc, 1)
        data = json.loads(buf.getvalue())
        self.assertFalse(data["ok"])
        self.assertFalse(data["read_only_ready"])
        self.assertIn("bubblewrap", data["read_only_error"])

    def test_toml_string_escaping(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.toml"
            res = upsert_codex_mcp_toml(
                cfg, r'C:\bin\ligong-"mcp"', "/bin/qoder", "Qwen4-Max", "max"
            )
            self.assertEqual(res["action"], "inserted")
            content = cfg.read_text(encoding="utf-8")
            self.assertIn(r'command = "C:\\bin\\ligong-\"mcp\""', content)


if __name__ == "__main__":
    unittest.main()
