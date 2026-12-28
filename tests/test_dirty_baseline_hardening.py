from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from ligong import cli as cli_module
from ligong import git_ops
from ligong.cli import build_parser


def _git(cwd: Path | str, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


class DirtyBaselineInheritanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self._prev_worktree_root = git_ops.DEFAULT_WORKTREE_ROOT
        git_ops.DEFAULT_WORKTREE_ROOT = self.root / "_worktrees"
        self._env = mock.patch.dict(
            os.environ, {"QODER_MCP_REPO_LOCK_ROOT": str(self.root / "_locks")}
        )
        self._env.start()
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test User")
        (self.repo / "base.txt").write_text("base\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "base")

    def tearDown(self) -> None:
        git_ops.DEFAULT_WORKTREE_ROOT = self._prev_worktree_root
        self._env.stop()
        self._tmp.cleanup()

    def _make_dirty(self) -> tuple[str, str]:
        head = _git(self.repo, "rev-parse", "HEAD")
        (self.repo / "base.txt").write_text("inherited edit\n", encoding="utf-8")
        (self.repo / "untracked.txt").write_text("inherited untracked\n", encoding="utf-8")
        return head, _git(self.repo, "rev-parse", "HEAD^{tree}")

    async def test_capture_clean_and_dirty_baselines(self) -> None:
        clean = await git_ops.capture_repo_baseline(str(self.repo))
        head = _git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(clean["base_commit"], head)
        self.assertEqual(clean["base_tree"], _git(self.repo, "rev-parse", "HEAD^{tree}"))
        self.assertEqual(clean["worker_base_commit"], head)
        self.assertFalse(clean["inherited_dirty"])

        head, head_tree = self._make_dirty()
        dirty = await git_ops.capture_repo_baseline(str(self.repo))
        self.assertEqual(dirty["base_commit"], head)
        self.assertNotEqual(dirty["base_tree"], head_tree)
        self.assertNotEqual(dirty["worker_base_commit"], head)
        self.assertTrue(dirty["inherited_dirty"])
        parents = _git(self.repo, "rev-list", "--parents", "-n", "1", dirty["worker_base_commit"])
        self.assertEqual(parents.split()[1:], [head])
        message = _git(self.repo, "log", "-1", "--format=%B", dirty["worker_base_commit"])
        self.assertEqual(message, "worktree baseline")
        self.assertNotIn("qoder", message.lower())
        self.assertNotIn("ligong", message.lower())
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(_git(self.repo, "diff", "--cached", "--name-only"), "")
        self.assertIn("base.txt", _git(self.repo, "status", "--porcelain"))

    async def test_dirty_worktree_is_clean_and_review_excludes_inherited_edits(self) -> None:
        head, head_tree = self._make_dirty()
        baseline = await git_ops.capture_repo_baseline(str(self.repo))
        wt, branch = await git_ops.create_worktree(
            str(self.repo), "task-two", worktree_name="inherit", require_review=True, baseline=baseline
        )
        self.assertTrue(branch.startswith("ligong/"))
        self.assertEqual(_git(wt, "status", "--porcelain"), "")
        self.assertEqual((Path(wt) / "base.txt").read_text(encoding="utf-8"), "inherited edit\n")
        self.assertEqual(
            (Path(wt) / "untracked.txt").read_text(encoding="utf-8"), "inherited untracked\n"
        )
        manifest = json.loads((await git_ops._manifest_path(wt)).read_text(encoding="utf-8"))
        self.assertEqual(manifest["base"], head)
        self.assertEqual(manifest["base_tree"], baseline["base_tree"])
        self.assertEqual(manifest["worker_base"], baseline["worker_base_commit"])
        self.assertTrue(manifest["inherited_dirty"])
        self.assertEqual(manifest["created_by"], "task-two")
        self.assertEqual(manifest["branch"], branch)

        (Path(wt) / "task.txt").write_text("task edit\n", encoding="utf-8")
        await git_ops.finish_review(wt, "task-two", await git_ops.snapshot(wt))
        review = await git_ops.review_worktree(str(self.repo), wt, branch, "task-two")
        self.assertIn("task.txt", review["git_diff"])
        self.assertIn("task edit", review["git_diff"])
        self.assertNotIn("inherited edit", review["git_diff"])
        self.assertNotIn("inherited untracked", review["git_diff"])
        self.assertEqual(review["base_tree"], baseline["base_tree"])

        merged = await git_ops.merge_worktree_branch(str(self.repo), wt, branch)
        self.assertTrue(merged["ok"], merged)
        self.assertTrue(merged["applied"])
        self.assertFalse(merged["committed"])
        self.assertFalse(Path(wt).exists())
        self.assertEqual((self.repo / "task.txt").read_text(encoding="utf-8"), "task edit\n")
        self.assertEqual((self.repo / "base.txt").read_text(encoding="utf-8"), "inherited edit\n")
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD^{tree}"), head_tree)

    async def test_shared_baseline_shards_use_identical_worker_base(self) -> None:
        await git_ops.capture_repo_baseline(str(self.repo))  # warm lock path
        self._make_dirty()
        baseline = await git_ops.capture_repo_baseline(str(self.repo))
        wt_a, branch_a = await git_ops.create_worktree(
            str(self.repo), "a", worktree_name="shard-a", baseline=baseline
        )
        wt_b, branch_b = await git_ops.create_worktree(
            str(self.repo), "b", worktree_name="shard-b", baseline=baseline
        )
        info_a = json.loads((await git_ops._manifest_path(wt_a)).read_text(encoding="utf-8"))
        info_b = json.loads((await git_ops._manifest_path(wt_b)).read_text(encoding="utf-8"))
        self.assertEqual(info_a["worker_base"], info_b["worker_base"])
        self.assertEqual(_git(wt_a, "rev-parse", "HEAD"), info_a["worker_base"])
        self.assertEqual(_git(wt_b, "rev-parse", "HEAD"), info_b["worker_base"])
        self.assertEqual(_git(wt_a, "status", "--porcelain"), "")
        self.assertEqual(_git(wt_b, "status", "--porcelain"), "")
        await git_ops.remove_worktree(
            str(self.repo), wt_a, branch=branch_a, delete_branch=True, force=True
        )
        await git_ops.remove_worktree(
            str(self.repo), wt_b, branch=branch_b, delete_branch=True, force=True
        )

    async def test_dirty_preflight_limits(self) -> None:
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        (self.repo / "c.txt").write_text("c\n", encoding="utf-8")
        with (
            mock.patch.object(git_ops, "MAX_DIRTY_FILE_COUNT", 2),
            self.assertRaisesRegex(ValueError, "too many dirty files"),
        ):
            await git_ops.capture_repo_baseline(str(self.repo))
        (self.repo / "a.txt").unlink()
        (self.repo / "b.txt").unlink()
        (self.repo / "c.txt").unlink()
        (self.repo / "big.bin").write_bytes(b"x" * 32)
        with (
            mock.patch.object(git_ops, "MAX_UNTRACKED_FILE_BYTES", 16),
            self.assertRaisesRegex(ValueError, "too large"),
        ):
            await git_ops.capture_repo_baseline(str(self.repo))
        with (
            mock.patch.object(git_ops, "MAX_UNTRACKED_TOTAL_BYTES", 16),
            self.assertRaisesRegex(ValueError, "too large"),
        ):
            await git_ops.capture_repo_baseline(str(self.repo))

    async def test_capture_rejects_in_progress_git_operation(self) -> None:
        (self.repo / ".git" / "MERGE_HEAD").write_text(
            _git(self.repo, "rev-parse", "HEAD") + "\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "operation in progress"):
            await git_ops.capture_repo_baseline(str(self.repo))

    async def test_merge_with_diff_noprefix_true_still_applies_patch(self) -> None:
        _git(self.repo, "config", "diff.noprefix", "true")
        wt, branch = await git_ops.create_worktree(str(self.repo), "noprefix")
        (Path(wt) / "base.txt").write_text("changed without prefix\n", encoding="utf-8")
        merged = await git_ops.merge_worktree_branch(str(self.repo), wt, branch)
        self.assertTrue(merged["ok"], merged)
        self.assertTrue(merged["applied"])
        self.assertEqual(
            (self.repo / "base.txt").read_text(encoding="utf-8"),
            "changed without prefix\n",
        )
        self.assertFalse(Path(wt).exists())

    async def test_dirty_baseline_works_with_use_config_only_identity(self) -> None:
        _git(self.repo, "config", "--unset", "user.name")
        _git(self.repo, "config", "--unset", "user.email")
        _git(self.repo, "config", "user.useConfigOnly", "true")
        self._make_dirty()
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))
        }
        env.update(
            {
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            }
        )
        with mock.patch.dict(os.environ, env, clear=True):
            baseline = await git_ops.capture_repo_baseline(str(self.repo))
        self.assertTrue(baseline["inherited_dirty"])
        message = _git(
            self.repo, "log", "-1", "--format=%B", baseline["worker_base_commit"]
        )
        self.assertEqual(message, "worktree baseline")

    async def test_worker_reset_to_base_commit_is_rejected(self) -> None:
        head, _ = self._make_dirty()
        baseline = await git_ops.capture_repo_baseline(str(self.repo))
        self.assertTrue(baseline["inherited_dirty"])
        wt, branch = await git_ops.create_worktree(
            str(self.repo), "reset", require_review=True, baseline=baseline
        )
        _git(wt, "reset", "--hard", head)
        with self.assertRaisesRegex(ValueError, "worker baseline"):
            await git_ops.review_worktree(str(self.repo), wt, branch, "reset")
        await git_ops.finish_review(wt, "reset", await git_ops.snapshot(wt))
        merged = await git_ops.merge_worktree_branch(
            str(self.repo), wt, branch, task_id="reset"
        )
        self.assertFalse(merged["ok"], merged)
        self.assertIn("worker baseline", merged["error"])
        self.assertTrue(Path(wt).is_dir())
        self.assertEqual(
            (self.repo / "base.txt").read_text(encoding="utf-8"), "inherited edit\n"
        )

    async def test_repo_lock_is_nonblocking_and_async(self) -> None:
        import fcntl

        lock_path = git_ops._repo_lock_path(str(self.repo))
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entered = asyncio.Event()
        ticks = 0

        async def waiter() -> None:
            async with git_ops._repo_lock(str(self.repo)):
                entered.set()

        async def ticker() -> None:
            nonlocal ticks
            for _ in range(3):
                ticks += 1
                await asyncio.sleep(0.01)

        try:
            with mock.patch.object(
                asyncio, "to_thread", side_effect=AssertionError("must not block executor")
            ):
                task = asyncio.create_task(waiter())
                await ticker()
                self.assertFalse(entered.is_set())
                self.assertGreaterEqual(ticks, 3)
                fcntl.flock(fd, fcntl.LOCK_UN)
                await asyncio.wait_for(task, timeout=2.0)
                self.assertTrue(entered.is_set())
        finally:
            os.close(fd)

    async def test_shared_baseline_rejects_target_branch_change(self) -> None:
        baseline = await git_ops.capture_repo_baseline(str(self.repo))
        self.assertEqual(baseline["target"], "refs/heads/main")
        _git(self.repo, "switch", "-c", "other")
        with self.assertRaisesRegex(ValueError, "Target branch changed"):
            await git_ops.create_worktree(str(self.repo), "branch-shift", baseline=baseline)

    async def test_capture_rejects_embedded_git_repository(self) -> None:
        embedded = self.repo / "embedded"
        embedded.mkdir()
        _git(embedded, "init", "-q", "-b", "main")
        _git(embedded, "config", "user.email", "test@example.com")
        _git(embedded, "config", "user.name", "Test User")
        (embedded / "f.txt").write_text("x\n", encoding="utf-8")
        _git(embedded, "add", "-A")
        _git(embedded, "commit", "-qm", "nested")
        with self.assertRaisesRegex(ValueError, "embedded Git repository"):
            await git_ops.capture_repo_baseline(str(self.repo))

    async def test_capture_rejects_dirty_submodule(self) -> None:
        sub_src = self.root / "sub-src"
        sub_src.mkdir()
        _git(sub_src, "init", "-q", "-b", "main")
        _git(sub_src, "config", "user.email", "test@example.com")
        _git(sub_src, "config", "user.name", "Test User")
        (sub_src / "s.txt").write_text("s\n", encoding="utf-8")
        _git(sub_src, "add", "-A")
        _git(sub_src, "commit", "-qm", "sub")
        _git(
            self.repo,
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            str(sub_src),
            "sub",
        )
        _git(self.repo, "commit", "-qm", "add submodule")
        clean = await git_ops.capture_repo_baseline(str(self.repo))
        self.assertFalse(clean["inherited_dirty"])
        (self.repo / "sub" / "s.txt").write_text("dirty\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "dirty submodule"):
            await git_ops.capture_repo_baseline(str(self.repo))

    async def test_capture_fails_closed_when_untracked_lstat_fails(self) -> None:
        ghost = self.repo / "ghost.txt"
        ghost.write_text("x\n", encoding="utf-8")
        original_lstat = os.lstat

        def flaky_lstat(path: object, *args: object, **kwargs: object) -> os.stat_result:
            if str(path).endswith("ghost.txt"):
                raise FileNotFoundError("vanished")
            return original_lstat(path, *args, **kwargs)  # type: ignore[arg-type]

        with (
            mock.patch.object(git_ops.os, "lstat", side_effect=flaky_lstat),
            self.assertRaisesRegex(ValueError, "Cannot inspect untracked path"),
        ):
            await git_ops.capture_repo_baseline(str(self.repo))


class AutoCleanAndMergeHardeningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self._prev_worktree_root = git_ops.DEFAULT_WORKTREE_ROOT
        git_ops.DEFAULT_WORKTREE_ROOT = self.root / "_worktrees"
        self._env = mock.patch.dict(
            os.environ, {"QODER_MCP_REPO_LOCK_ROOT": str(self.root / "_locks")}
        )
        self._env.start()
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test User")
        (self.repo / "app.txt").write_text("base\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "base")

    def tearDown(self) -> None:
        git_ops.DEFAULT_WORKTREE_ROOT = self._prev_worktree_root
        self._env.stop()
        self._tmp.cleanup()

    async def test_auto_clean_removes_only_provably_empty_worktree(self) -> None:
        wt, branch = await git_ops.create_worktree(str(self.repo), "empty", require_review=True)
        cleaned = await git_ops.try_auto_clean_empty_worktree(str(self.repo), wt, branch, "empty")
        self.assertTrue(cleaned["worktree_removed"], cleaned)
        self.assertTrue(cleaned["branch_deleted"], cleaned)
        self.assertFalse(Path(wt).exists())
        self.assertEqual(_git(self.repo, "branch", "--list", branch), "")

        ignored_wt, ignored_branch = await git_ops.create_worktree(
            str(self.repo), "ignored", require_review=True
        )
        (Path(ignored_wt) / "build").mkdir()
        (Path(ignored_wt) / "build" / "artifact.bin").write_text("x", encoding="utf-8")
        skipped = await git_ops.try_auto_clean_empty_worktree(
            str(self.repo), ignored_wt, ignored_branch, "ignored"
        )
        self.assertFalse(skipped["worktree_removed"], skipped)
        self.assertTrue(Path(ignored_wt).is_dir())
        await git_ops.remove_worktree(
            str(self.repo), ignored_wt, branch=ignored_branch, delete_branch=True, force=True
        )

        staged_wt, staged_branch = await git_ops.create_worktree(
            str(self.repo), "staged", require_review=True
        )
        (Path(staged_wt) / "app.txt").write_text("changed\n", encoding="utf-8")
        _git(staged_wt, "add", "app.txt")
        (Path(staged_wt) / "app.txt").write_text("base\n", encoding="utf-8")
        drift = await git_ops.try_auto_clean_empty_worktree(
            str(self.repo), staged_wt, staged_branch, "staged"
        )
        self.assertFalse(drift["worktree_removed"], drift)
        await git_ops.remove_worktree(
            str(self.repo), staged_wt, branch=staged_branch, delete_branch=True, force=True
        )

    async def test_auto_clean_tracks_branch_when_inherited_dirty_branch_unmerged(self) -> None:
        (self.repo / "base.txt").write_text("dirty\n", encoding="utf-8")
        wt, branch = await git_ops.create_worktree(str(self.repo), "dirty-baseline")
        cleaned = await git_ops.try_auto_clean_empty_worktree(
            str(self.repo), wt, branch, "dirty-baseline"
        )
        self.assertTrue(cleaned["worktree_removed"], cleaned)
        self.assertFalse(cleaned["branch_deleted"], cleaned)
        self.assertFalse(Path(wt).exists())
        self.assertIn(branch, _git(self.repo, "branch", "--list", branch))

    async def test_auto_clean_bypasses_running_owner_only_for_internal_path(self) -> None:
        wt, branch = await git_ops.create_worktree(str(self.repo), "live", require_review=True)
        with (
            mock.patch.object(
                git_ops, "read_job_meta", return_value={"status": "running", "pid": os.getpid()}
            ),
            mock.patch.object(git_ops, "is_pid_alive", return_value=True),
        ):
            denied = await git_ops.remove_worktree(
                str(self.repo), wt, branch=branch, delete_branch=True, force=True, task_id="live"
            )
            self.assertFalse(denied["ok"], denied)
            self.assertTrue(Path(wt).is_dir())
            cleaned = await git_ops.try_auto_clean_empty_worktree(
                str(self.repo), wt, branch, "live"
            )
            self.assertTrue(cleaned["worktree_removed"], cleaned)
        self.assertFalse(Path(wt).exists())

    async def test_explicit_commit_hook_failure_preserves_worktree_and_staged_changes(self) -> None:
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
        wt, branch = await git_ops.create_worktree(
            str(self.repo), "hook", require_review=True
        )
        (Path(wt) / "app.txt").write_text("changed\n", encoding="utf-8")
        await git_ops.finish_review(wt, "hook", await git_ops.snapshot(wt))
        result = await git_ops.merge_worktree_branch(
            str(self.repo), wt, branch, commit_message="fix: blocked"
        )
        self.assertFalse(result["ok"], result)
        self.assertTrue(result["applied"], result)
        self.assertTrue(result["staged"], result)
        self.assertFalse(result["committed"], result)
        self.assertFalse(result["worktree_committed"], result)
        self.assertIn("worktree", result["error"].lower())
        self.assertTrue(Path(wt).is_dir())
        self.assertEqual(_git(self.repo, "diff", "--cached", "--name-only"), "app.txt")
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), _git(self.repo, "log", "-1", "--format=%H", "HEAD"))
        self.assertEqual(_git(self.repo, "log", "-1", "--format=%s"), "base")

    async def test_merge_skips_cleanup_when_worktree_changes_during_commit_hook(self) -> None:
        wt, branch = await git_ops.create_worktree(
            str(self.repo), "hook-ok", require_review=True
        )
        (Path(wt) / "app.txt").write_text("changed\n", encoding="utf-8")
        await git_ops.finish_review(wt, "hook-ok", await git_ops.snapshot(wt))
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text(
            f"#!/bin/sh\necho hook-edit >> '{Path(wt) / 'app.txt'}'\nexit 0\n",
            encoding="utf-8",
        )
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
        result = await git_ops.merge_worktree_branch(
            str(self.repo), wt, branch, commit_message="fix: hook edit"
        )
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["committed"])
        self.assertFalse(result["worktree_committed"])
        self.assertFalse(result.get("worktree_removed", False), result)
        self.assertTrue(result.get("cleanup_skipped"), result)
        self.assertTrue(Path(wt).is_dir())
        self.assertIn("hook-edit", (Path(wt) / "app.txt").read_text(encoding="utf-8"))
        await git_ops.remove_worktree(
            str(self.repo), wt, branch=branch, delete_branch=True, force=True
        )

    async def test_merge_default_preserves_target_index_and_tree_equality_is_empty(self) -> None:
        (self.repo / "staged.txt").write_text("staged\n", encoding="utf-8")
        _git(self.repo, "add", "staged.txt")
        wt, branch = await git_ops.create_worktree(str(self.repo), "index")
        (Path(wt) / "app.txt").write_text("changed\n", encoding="utf-8")
        result = await git_ops.merge_worktree_branch(str(self.repo), wt, branch)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        self.assertIn("staged.txt", _git(self.repo, "diff", "--cached", "--name-only"))

        empty_wt, empty_branch = await git_ops.create_worktree(str(self.repo), "noop")
        empty_result = await git_ops.merge_worktree_branch(str(self.repo), empty_wt, empty_branch)
        self.assertTrue(empty_result["ok"], empty_result)
        self.assertFalse(empty_result["applied"])
        self.assertTrue(empty_result["worktree_removed"])


    async def test_auto_clean_refuses_hidden_index_flags(self) -> None:
        wt, branch = await git_ops.create_worktree(
            str(self.repo), "assume", require_review=True
        )
        (Path(wt) / "app.txt").write_text("hidden\n", encoding="utf-8")
        _git(wt, "update-index", "--assume-unchanged", "app.txt")
        cleaned = await git_ops.try_auto_clean_empty_worktree(
            str(self.repo), wt, branch, "assume"
        )
        self.assertFalse(cleaned["worktree_removed"], cleaned)
        self.assertIn("assume-unchanged", cleaned["reason"])
        self.assertTrue(Path(wt).is_dir())
        await git_ops.remove_worktree(
            str(self.repo), wt, branch=branch, delete_branch=True, force=True
        )

        wt2, branch2 = await git_ops.create_worktree(
            str(self.repo), "skip", require_review=True
        )
        _git(wt2, "update-index", "--skip-worktree", "app.txt")
        cleaned2 = await git_ops.try_auto_clean_empty_worktree(
            str(self.repo), wt2, branch2, "skip"
        )
        self.assertFalse(cleaned2["worktree_removed"], cleaned2)
        self.assertIn("skip-worktree", cleaned2["reason"])
        self.assertTrue(Path(wt2).is_dir())
        await git_ops.remove_worktree(
            str(self.repo), wt2, branch=branch2, delete_branch=True, force=True
        )

    async def test_merge_cleanup_skips_on_ignored_file_drift(self) -> None:
        wt, branch = await git_ops.create_worktree(str(self.repo), "ignored-drift")
        (Path(wt) / "app.txt").write_text("changed\n", encoding="utf-8")
        build = Path(wt) / "build"
        build.mkdir()
        artifact = build / "artifact.bin"
        artifact.write_text("x", encoding="utf-8")
        result = await git_ops.merge_worktree_branch(str(self.repo), wt, branch)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        self.assertFalse(result.get("worktree_removed", False), result)
        self.assertTrue(result.get("cleanup_skipped"), result)
        self.assertIn("ignored", result.get("cleanup_error", ""))
        self.assertTrue(artifact.is_file())
        self.assertEqual((self.repo / "app.txt").read_text(encoding="utf-8"), "changed\n")
        artifact.unlink()
        build.rmdir()
        await git_ops.remove_worktree(
            str(self.repo), wt, branch=branch, delete_branch=True, force=True
        )

    async def test_merge_noop_cleanup_skips_on_real_index_drift(self) -> None:
        wt, branch = await git_ops.create_worktree(str(self.repo), "index-drift")
        (Path(wt) / "app.txt").write_text("staged-only\n", encoding="utf-8")
        _git(wt, "add", "app.txt")
        (Path(wt) / "app.txt").write_text("base\n", encoding="utf-8")
        result = await git_ops.merge_worktree_branch(str(self.repo), wt, branch)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["applied"], result)
        self.assertFalse(result.get("worktree_removed", False), result)
        self.assertTrue(result.get("cleanup_skipped"), result)
        self.assertIn("drift", result.get("cleanup_error", ""))
        self.assertTrue(Path(wt).is_dir())
        await git_ops.remove_worktree(
            str(self.repo), wt, branch=branch, delete_branch=True, force=True
        )

    async def test_merge_rejects_gitlink_delta(self) -> None:
        wt, branch = await git_ops.create_worktree(str(self.repo), "gitlink")
        nested = Path(wt) / "nested"
        nested.mkdir()
        _git(nested, "init", "-q", "-b", "main")
        _git(nested, "config", "user.email", "test@example.com")
        _git(nested, "config", "user.name", "Test User")
        (nested / "f.txt").write_text("x\n", encoding="utf-8")
        _git(nested, "add", "-A")
        _git(nested, "commit", "-qm", "nested")
        result = await git_ops.merge_worktree_branch(str(self.repo), wt, branch)
        self.assertFalse(result["ok"], result)
        self.assertIn("gitlink", result["error"])
        self.assertTrue(Path(wt).is_dir())
        shutil.rmtree(nested)
        await git_ops.remove_worktree(
            str(self.repo), wt, branch=branch, delete_branch=True, force=True
        )

    async def test_merge_rejects_target_head_changed_after_capture(self) -> None:
        wt, branch = await git_ops.create_worktree(
            str(self.repo), "head-move", require_review=True
        )
        (Path(wt) / "app.txt").write_text("changed\n", encoding="utf-8")
        await git_ops.finish_review(wt, "head-move", await git_ops.snapshot(wt))
        original_snapshot = git_ops.snapshot
        moved = False

        async def moving_snapshot(path: str) -> dict[str, str]:
            nonlocal moved
            result = await original_snapshot(path)
            if not moved and Path(path).resolve() == Path(wt).resolve():
                moved = True
                _git(self.repo, "commit", "--allow-empty", "-m", "concurrent")
            return result

        with mock.patch.object(git_ops, "snapshot", side_effect=moving_snapshot):
            result = await git_ops.merge_worktree_branch(
                str(self.repo), wt, branch, task_id="head-move"
            )
        self.assertFalse(result["ok"], result)
        self.assertIn("HEAD changed", result["error"])
        self.assertTrue(Path(wt).is_dir())
        self.assertEqual((self.repo / "app.txt").read_text(encoding="utf-8"), "base\n")


class BatchPendingFilterTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_batch_pending_excludes_running_items(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            tasks_file = tmp / "tasks.json"
            tasks_file.write_text(
                json.dumps([{"name": "a", "prompt": "a"}, {"name": "b", "prompt": "b"}]),
                encoding="utf-8",
            )
            args = build_parser().parse_args(
                ["batch", "--cwd", str(tmp), "--tasks-file", str(tasks_file)]
            )

            async def _fake_item(item, idx, default_cwd, args, sem):
                if idx == 0:
                    return {
                        "name": "a",
                        "task_id": "q-running",
                        "status": "running",
                        "worktree_path": str(tmp / "wt-a"),
                        "branch": "ligong/a",
                    }
                return {
                    "name": "b",
                    "task_id": "q-done",
                    "status": "completed",
                    "worktree_path": str(tmp / "wt-b"),
                    "branch": "ligong/b",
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
            self.assertEqual(rc, 1)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["pending_worktrees"], ["q-done"])


if __name__ == "__main__":
    unittest.main()
