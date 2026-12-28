from __future__ import annotations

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
from ligong import git_ops, server
from ligong.cli import build_parser
from ligong.setup import (
    render_antigravity_rule,
    render_antigravity_skill,
    render_claude_rule,
    render_codex_rule,
    render_codex_skill,
)
from ligong.tasks import TaskRecord, build_worktree_next_action


def _git(cwd: Path | str, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "user.name", "Tester")
    (path / "base.txt").write_text("base\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "base")


def _env(tmp: Path) -> dict[str, str]:
    return {
        "LIGONG_DEFAULT_BACKEND": "qoder",
        "QODERCLI_BIN": "/nonexistent/qodercli",
        "CODEX_BIN": "/nonexistent/codex",
        "LIGONG_RUNS_DIR": str(tmp / "runs"),
        "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
        "LIGONG_STATE_FILE": str(tmp / "state.json"),
    }


async def _execute(record: TaskRecord, run_impl) -> None:
    with mock.patch.object(server, "run_process", run_impl):
        await server._execute_task(
            record,
            reasoning_effort="auto",
            permission_mode="bypass_permissions",
            resume_session_id=None,
            append_system_prompt=None,
            timeout_seconds=30,
            idle_timeout_seconds=10,
            max_diff_chars=5000,
            no_edit_turns=0,
        )


class WorktreeAutoCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_empty_new_worktree_auto_cleans_and_deletes_branch(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _init_repo(repo)
            with (
                mock.patch.dict(os.environ, _env(tmp), clear=False),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
            ):
                record = await server._prepare_task_record(
                    "noop",
                    str(repo),
                    use_worktree=True,
                    worktree_name="auto-empty",
                    model="TestModel",
                )
                wt = Path(record.worktree_path)
                branch = record.branch
                self.assertTrue(wt.is_dir())
                self.assertFalse(record.worktree_reused)

                async def _fake(rec: TaskRecord, **_kwargs: object) -> str:
                    rec.result = "OK"
                    return "completed"

                await _execute(record, _fake)

                self.assertEqual(record.status, "completed")
                self.assertTrue(record.worktree_auto_cleaned)
                self.assertIsNone(record.worktree_path)
                self.assertIsNone(record.branch)
                self.assertFalse(wt.exists())
                self.assertEqual(_git(repo, "branch", "--list", branch), "")

                full = record.to_full_dict()
                self.assertTrue(full["worktree_auto_cleaned"])
                self.assertIsNone(full["worktree_path"])
                self.assertNotIn("next_action", full)

                meta = json.loads((Path(record.job_dir) / "meta.json").read_text(encoding="utf-8"))
                self.assertTrue(meta["worktree_auto_cleaned"])
                self.assertIsNone(meta["worktree_path"])
                self.assertIsNone(meta["branch"])
                result = json.loads(Path(record.result_file).read_text(encoding="utf-8"))
                self.assertTrue(result["worktree_auto_cleaned"])
                self.assertIsNone(result["worktree_path"])

    async def test_dirty_worktree_keeps_pending_with_next_action(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _init_repo(repo)
            with (
                mock.patch.dict(os.environ, _env(tmp), clear=False),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
            ):
                record = await server._prepare_task_record(
                    "edit",
                    str(repo),
                    use_worktree=True,
                    worktree_name="dirty",
                    model="TestModel",
                )
                wt = Path(record.worktree_path)
                branch = record.branch

                async def _fake(rec: TaskRecord, **_kwargs: object) -> str:
                    (Path(rec.exec_cwd) / "change.txt").write_text("change\n", encoding="utf-8")
                    rec.result = "done"
                    return "completed"

                await _execute(record, _fake)

                self.assertEqual(record.status, "completed")
                self.assertFalse(record.worktree_auto_cleaned)
                self.assertEqual(record.worktree_path, str(wt))
                self.assertEqual(record.branch, branch)
                self.assertTrue(wt.is_dir())
                self.assertIn(branch, _git(repo, "branch", "--list", branch))
                self.assertEqual(
                    record.next_action, build_worktree_next_action(record.task_id)
                )
                full = record.to_full_dict()
                self.assertEqual(full["next_action"], record.next_action)
                self.assertNotIn("worktree_auto_cleaned", full)
                compact = cli_module._compact_task_payload(full)
                self.assertEqual(compact["next_action"], record.next_action)
                self.assertNotIn("worktree_auto_cleaned", compact)

    async def test_non_completed_empty_worktree_is_never_auto_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _init_repo(repo)
            with (
                mock.patch.dict(os.environ, _env(tmp), clear=False),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
            ):
                record = await server._prepare_task_record(
                    "fail",
                    str(repo),
                    use_worktree=True,
                    worktree_name="failed-empty",
                    model="TestModel",
                )
                wt = Path(record.worktree_path)
                branch = record.branch

                async def _fake(rec: TaskRecord, **_kwargs: object) -> str:
                    rec.error = "boom"
                    return "failed"

                await _execute(record, _fake)

                self.assertEqual(record.status, "failed")
                self.assertFalse(record.worktree_auto_cleaned)
                self.assertTrue(wt.is_dir())
                self.assertEqual(record.worktree_path, str(wt))
                self.assertIn(branch, _git(repo, "branch", "--list", branch))
                self.assertEqual(
                    record.next_action, build_worktree_next_action(record.task_id)
                )

    async def test_reused_worktree_is_never_auto_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _init_repo(repo)
            with (
                mock.patch.dict(os.environ, _env(tmp), clear=False),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
            ):
                wt, branch = await git_ops.create_worktree(
                    str(repo), "owner-task", worktree_name="reused", require_review=True
                )
                record = await server._prepare_task_record(
                    "follow-up",
                    wt,
                    use_worktree=False,
                    worktree_name=None,
                    model="TestModel",
                )
                self.assertIsNone(record.worktree_path)

                async def _fake(rec: TaskRecord, **_kwargs: object) -> str:
                    rec.result = "OK"
                    return "completed"

                await _execute(record, _fake)

                self.assertEqual(record.status, "completed")
                self.assertTrue(record.worktree_reused)
                self.assertFalse(record.worktree_auto_cleaned)
                self.assertTrue(Path(wt).is_dir())
                self.assertEqual(record.worktree_path, wt)
                self.assertEqual(record.branch, branch)
                self.assertIn(branch, _git(repo, "branch", "--list", branch))
                self.assertEqual(
                    record.next_action, build_worktree_next_action(record.task_id)
                )

    async def test_committed_head_ahead_of_base_is_never_auto_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _init_repo(repo)
            with (
                mock.patch.dict(os.environ, _env(tmp), clear=False),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
            ):
                record = await server._prepare_task_record(
                    "commit",
                    str(repo),
                    use_worktree=True,
                    worktree_name="ahead",
                    model="TestModel",
                )
                wt = Path(record.worktree_path)
                branch = record.branch

                async def _fake(rec: TaskRecord, **_kwargs: object) -> str:
                    await asyncio.to_thread(
                        _git, rec.exec_cwd, "commit", "--allow-empty", "-m", "ahead"
                    )
                    rec.result = "OK"
                    return "completed"

                await _execute(record, _fake)

                self.assertEqual(record.status, "completed")
                self.assertEqual((record.git_status or "").strip(), "")
                self.assertNotEqual(record.base_commit, _git(wt, "rev-parse", "HEAD"))
                self.assertFalse(record.worktree_auto_cleaned)
                self.assertTrue(wt.is_dir())
                self.assertEqual(record.worktree_path, str(wt))
                self.assertIn(branch, _git(repo, "branch", "--list", branch))
                self.assertTrue(record.next_action)

    async def test_cleanup_failure_does_not_crash_completion(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            repo = tmp / "repo"
            _init_repo(repo)
            with (
                mock.patch.dict(os.environ, _env(tmp), clear=False),
                mock.patch.object(git_ops, "DEFAULT_WORKTREE_ROOT", tmp / "worktrees"),
            ):
                record = await server._prepare_task_record(
                    "noop",
                    str(repo),
                    use_worktree=True,
                    worktree_name="cleanup-fail",
                    model="TestModel",
                )
                wt = Path(record.worktree_path)

                async def _fake(rec: TaskRecord, **_kwargs: object) -> str:
                    rec.result = "OK"
                    return "completed"

                with mock.patch.object(
                    server,
                    "_try_auto_clean_empty_worktree",
                    mock.AsyncMock(side_effect=RuntimeError("boom")),
                ):
                    await _execute(record, _fake)

                self.assertEqual(record.status, "completed")
                self.assertFalse(record.worktree_auto_cleaned)
                self.assertEqual(record.worktree_path, str(wt))
                self.assertTrue(wt.is_dir())
                self.assertEqual(
                    record.next_action, build_worktree_next_action(record.task_id)
                )

    async def test_existing_next_action_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            wt = Path(d) / "wt"
            wt.mkdir()
            record = TaskRecord(
                task_id="q-existing",
                prompt="p",
                repo_dir=d,
                exec_cwd=str(wt),
                worktree_path=str(wt),
                branch="qoder/existing",
                next_action="keep me",
            )
            await server._finalize_worktree_state(record, "completed", False)
            self.assertEqual(record.next_action, "keep me")


class BatchCleanupHintTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_includes_pending_worktrees_and_cleanup_hint(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            tasks_file = tmp / "tasks.json"
            tasks_file.write_text(
                json.dumps(
                    [
                        {"name": "a", "prompt": "a"},
                        {"name": "b", "prompt": "b"},
                    ]
                ),
                encoding="utf-8",
            )
            args = build_parser().parse_args(
                ["batch", "--cwd", str(tmp), "--tasks-file", str(tasks_file)]
            )

            async def _fake_item(item, idx, default_cwd, args, sem):
                if idx == 0:
                    return {
                        "name": "a",
                        "task_id": "q-pending",
                        "status": "completed",
                        "worktree_path": str(tmp / "wt-a"),
                        "branch": "qoder/a",
                    }
                return {
                    "name": "b",
                    "task_id": "q-cleaned",
                    "status": "completed",
                    "worktree_path": None,
                    "branch": None,
                    "worktree_auto_cleaned": True,
                }

            buf = StringIO()
            with (
                mock.patch.object(cli_module, "_run_one_batch_item", _fake_item),
                mock.patch.object(cli_module, "check_recursion_guard", return_value=None),
                mock.patch.object(
                    cli_module, "read_antigravity_turn_tokens", return_value=None
                ),
                redirect_stdout(buf),
            ):
                rc = await cli_module._cmd_batch(args)

            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["pending_worktrees"], ["q-pending"])
            self.assertIn("ligong merge", out["cleanup_hint"])
            self.assertIn("ligong clean", out["cleanup_hint"])
            self.assertIn("q-pending", out["cleanup_hint"])

    async def test_batch_omits_cleanup_hint_when_no_pending_worktrees(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            tasks_file = tmp / "tasks.json"
            tasks_file.write_text(
                json.dumps([{"name": "a", "prompt": "a"}]), encoding="utf-8"
            )
            args = build_parser().parse_args(
                ["batch", "--cwd", str(tmp), "--tasks-file", str(tasks_file)]
            )

            async def _fake_item(item, idx, default_cwd, args, sem):
                return {
                    "name": "a",
                    "task_id": "q-clean",
                    "status": "completed",
                    "worktree_path": None,
                    "branch": None,
                }

            buf = StringIO()
            with (
                mock.patch.object(cli_module, "_run_one_batch_item", _fake_item),
                mock.patch.object(cli_module, "check_recursion_guard", return_value=None),
                mock.patch.object(
                    cli_module, "read_antigravity_turn_tokens", return_value=None
                ),
                redirect_stdout(buf),
            ):
                rc = await cli_module._cmd_batch(args)

            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertNotIn("pending_worktrees", out)
            self.assertNotIn("cleanup_hint", out)


class SetupRuleTextTests(unittest.TestCase):
    def test_rule_blocks_mention_direct_git_ops_and_worktree_closeout(self) -> None:
        for profile in ("heavy", "balanced", "eco"):
            texts = [
                render_antigravity_rule(profile),
                render_codex_rule(profile),
                render_claude_rule(profile),
                render_antigravity_skill(profile),
                render_codex_skill(profile),
            ]
            for text in texts:
                self.assertIn("rebase", text)
                self.assertIn("push", text)
                self.assertIn("cherry-pick", text)
                self.assertIn('"use_worktree": false', text)
                self.assertIn("before replying", text)
                self.assertIn("`ligong merge <task_id>`", text)
                self.assertIn("`ligong clean <task_id> --force`", text)


if __name__ == "__main__":
    unittest.main()
