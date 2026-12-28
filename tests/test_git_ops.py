from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from ligong import git_ops
from ligong.git_ops import (
    collect_git_changes,
    create_worktree,
    merge_worktree_branch,
    remove_worktree,
)


class GitOpsIntegrationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()

        self._prev_worktree_root = git_ops.DEFAULT_WORKTREE_ROOT
        git_ops.DEFAULT_WORKTREE_ROOT = self.root / "_worktrees"

        self._git("init")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test User")

    def tearDown(self) -> None:
        git_ops.DEFAULT_WORKTREE_ROOT = self._prev_worktree_root
        self._tmp.cleanup()

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout

    def _commit(self, message: str) -> None:
        self._git("add", "-A")
        self._git("commit", "-m", message)

    async def test_collect_git_changes_includes_tracked_and_untracked(self) -> None:
        (self.repo / "tracked.txt").write_text("original\n", encoding="utf-8")
        self._commit("initial")

        worktree_path, branch = await create_worktree(
            str(self.repo), "task-a", worktree_name="changes"
        )
        wt = Path(worktree_path)
        (wt / "tracked.txt").write_text("modified in worktree\n", encoding="utf-8")
        (wt / "new_file.txt").write_text("fresh untracked content\n", encoding="utf-8")

        status, _stat, diff = await collect_git_changes(str(wt))

        self.assertIn("modified in worktree", diff)
        self.assertIn("=== New Untracked File: new_file.txt ===", diff)
        self.assertIn("fresh untracked content", diff)
        self.assertIn("new_file.txt", status)

        await remove_worktree(
            str(self.repo), worktree_path, branch=branch, delete_branch=True, force=True
        )

    async def test_merge_worktree_branch_merges_and_cleans_up(self) -> None:
        (self.repo / "app.txt").write_text("base\n", encoding="utf-8")
        self._commit("base")

        worktree_path, branch = await create_worktree(
            str(self.repo), "task-b", worktree_name="feature"
        )
        wt = Path(worktree_path)
        (wt / "app.txt").write_text("feature change\n", encoding="utf-8")
        (wt / "extra.txt").write_text("extra content\n", encoding="utf-8")

        result = await merge_worktree_branch(
            str(self.repo),
            worktree_path,
            branch,
            commit_message="apply feature",
            cleanup=True,
        )

        self.assertTrue(result["ok"], result)
        self.assertFalse(result["conflict"])
        self.assertEqual((self.repo / "app.txt").read_text(encoding="utf-8"), "feature change\n")
        self.assertTrue((self.repo / "extra.txt").exists())
        self.assertFalse(wt.exists())
        self.assertEqual(self._git("branch", "--list", branch).strip(), "")
        self.assertEqual(self._git("status", "--short").strip(), "")

    async def test_merge_default_lands_files_in_working_tree_without_commit(self) -> None:
        (self.repo / "modify.txt").write_text("base\n", encoding="utf-8")
        (self.repo / "delete.txt").write_text("gone soon\n", encoding="utf-8")
        (self.repo / "binary.bin").write_bytes(b"\x00base\xff")
        (self.repo / "latin1.txt").write_bytes(b"caf\xe9\n")
        self._commit("base")
        head_before = self._git("rev-parse", "HEAD").strip()

        worktree_path, branch = await create_worktree(
            str(self.repo), "task-default", worktree_name="default-merge"
        )
        wt = Path(worktree_path)
        (wt / "modify.txt").write_text("modified\n", encoding="utf-8")
        (wt / "delete.txt").unlink()
        (wt / "new.txt").write_text("new file\n", encoding="utf-8")
        (wt / "binary.bin").write_bytes(b"\x00changed\xff\xfe")
        (wt / "latin1.txt").write_bytes(b"caf\xe8\n")

        result = await merge_worktree_branch(str(self.repo), worktree_path, branch)

        self.assertTrue(result["ok"], result)
        self.assertFalse(result["conflict"])
        self.assertTrue(result["applied"])
        self.assertFalse(result["committed"])
        self.assertFalse(result["worktree_committed"])
        self.assertTrue(result["worktree_removed"])
        self.assertTrue(result["branch_deleted"])
        self.assertEqual(self._git("rev-parse", "HEAD").strip(), head_before)
        self.assertEqual(int(self._git("rev-list", "--count", "HEAD").strip()), 1)
        self.assertEqual((self.repo / "modify.txt").read_text(encoding="utf-8"), "modified\n")
        self.assertFalse((self.repo / "delete.txt").exists())
        self.assertEqual((self.repo / "new.txt").read_text(encoding="utf-8"), "new file\n")
        self.assertEqual((self.repo / "binary.bin").read_bytes(), b"\x00changed\xff\xfe")
        self.assertEqual((self.repo / "latin1.txt").read_bytes(), b"caf\xe8\n")
        self.assertFalse(wt.exists())
        self.assertEqual(self._git("branch", "--list", branch).strip(), "")

    async def test_merge_two_worktrees_into_dirty_working_tree_without_commits(self) -> None:
        (self.repo / "a.txt").write_text("base a\n", encoding="utf-8")
        (self.repo / "b.txt").write_text("base b\n", encoding="utf-8")
        self._commit("base")
        head_before = self._git("rev-parse", "HEAD").strip()

        wt_a, branch_a = await create_worktree(str(self.repo), "task-a", worktree_name="first")
        wt_b, branch_b = await create_worktree(str(self.repo), "task-b", worktree_name="second")
        (Path(wt_a) / "a.txt").write_text("changed a\n", encoding="utf-8")
        (Path(wt_a) / "one.txt").write_text("one\n", encoding="utf-8")
        (Path(wt_b) / "b.txt").write_text("changed b\n", encoding="utf-8")
        (Path(wt_b) / "two.txt").write_text("two\n", encoding="utf-8")

        first = await merge_worktree_branch(str(self.repo), wt_a, branch_a)
        self.assertTrue(first["ok"], first)
        self.assertTrue(first["applied"])
        self.assertFalse(first["committed"])
        second = await merge_worktree_branch(str(self.repo), wt_b, branch_b)
        self.assertTrue(second["ok"], second)
        self.assertTrue(second["applied"])
        self.assertFalse(second["committed"])

        self.assertEqual(self._git("rev-parse", "HEAD").strip(), head_before)
        self.assertEqual(int(self._git("rev-list", "--count", "HEAD").strip()), 1)
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "changed a\n")
        self.assertEqual((self.repo / "b.txt").read_text(encoding="utf-8"), "changed b\n")
        self.assertEqual((self.repo / "one.txt").read_text(encoding="utf-8"), "one\n")
        self.assertEqual((self.repo / "two.txt").read_text(encoding="utf-8"), "two\n")
        self.assertFalse(Path(wt_a).exists())
        self.assertFalse(Path(wt_b).exists())
        self.assertEqual(self._git("branch", "--list", branch_a).strip(), "")
        self.assertEqual(self._git("branch", "--list", branch_b).strip(), "")

    async def test_merge_conflict_leaves_target_working_tree_untouched(self) -> None:
        (self.repo / "app.txt").write_text("base\n", encoding="utf-8")
        self._commit("base")
        head_before = self._git("rev-parse", "HEAD").strip()

        worktree_path, branch = await create_worktree(
            str(self.repo), "task-conflict", worktree_name="conflict-dirty"
        )
        wt = Path(worktree_path)
        (wt / "app.txt").write_text("worktree version\n", encoding="utf-8")

        (self.repo / "app.txt").write_text("local edit\n", encoding="utf-8")
        (self.repo / "untouched.txt").write_text("keep me\n", encoding="utf-8")
        status_before = self._git("status", "--porcelain", "--untracked-files=all")

        result = await merge_worktree_branch(str(self.repo), worktree_path, branch)

        self.assertFalse(result["ok"], result)
        self.assertTrue(result["conflict"])
        self.assertFalse(result["applied"])
        self.assertFalse(result["committed"])
        self.assertEqual((self.repo / "app.txt").read_text(encoding="utf-8"), "local edit\n")
        self.assertNotIn("<<<<<<<", (self.repo / "app.txt").read_text(encoding="utf-8"))
        self.assertEqual((self.repo / "untouched.txt").read_text(encoding="utf-8"), "keep me\n")
        self.assertEqual(
            self._git("status", "--porcelain", "--untracked-files=all"), status_before
        )
        self.assertEqual(self._git("rev-parse", "HEAD").strip(), head_before)
        self.assertTrue(wt.exists())

    async def test_merge_explicit_commit_creates_one_normal_commit(self) -> None:
        (self.repo / "app.txt").write_text("base\n", encoding="utf-8")
        self._commit("base")
        head_before = self._git("rev-parse", "HEAD").strip()

        worktree_path, branch = await create_worktree(
            str(self.repo), "task-commit", worktree_name="explicit-commit"
        )
        wt = Path(worktree_path)
        (wt / "app.txt").write_text("committed change\n", encoding="utf-8")
        (wt / "extra.txt").write_text("extra\n", encoding="utf-8")

        result = await merge_worktree_branch(
            str(self.repo),
            worktree_path,
            branch,
            commit_message="fix(core): clean change",
        )

        self.assertTrue(result["ok"], result)
        self.assertFalse(result["conflict"])
        self.assertTrue(result["applied"])
        self.assertTrue(result["committed"])
        self.assertFalse(result["worktree_committed"])
        head_after = self._git("rev-parse", "HEAD").strip()
        self.assertNotEqual(head_after, head_before)
        self.assertEqual(result["merged_commit"], head_after)
        self.assertEqual(int(self._git("rev-list", "--count", "HEAD").strip()), 2)
        self.assertEqual(len(self._git("rev-list", "--parents", "-n", "1", "HEAD").split()), 2)
        self.assertEqual(self._git("log", "-1", "--format=%s").strip(), "fix(core): clean change")
        self.assertEqual(self._git("status", "--short").strip(), "")
        self.assertFalse(wt.exists())
        self.assertEqual(self._git("branch", "--list", branch).strip(), "")

        dirty_wt, dirty_branch = await create_worktree(
            str(self.repo), "task-dirty", worktree_name="dirty-target"
        )
        (Path(dirty_wt) / "app.txt").write_text("unreviewed\n", encoding="utf-8")
        (self.repo / "app.txt").write_text("dirty target\n", encoding="utf-8")
        rejected = await merge_worktree_branch(
            str(self.repo),
            dirty_wt,
            dirty_branch,
            commit_message="fix: should be rejected",
        )
        self.assertFalse(rejected["ok"], rejected)
        self.assertIn("uncommitted changes", rejected["error"])
        self.assertEqual(self._git("rev-parse", "HEAD").strip(), head_after)
        self.assertEqual(int(self._git("rev-list", "--count", "HEAD").strip()), 2)
        self.assertEqual((self.repo / "app.txt").read_text(encoding="utf-8"), "dirty target\n")
        self.assertTrue(Path(dirty_wt).exists())

    async def test_merge_never_creates_qoder_commits(self) -> None:
        (self.repo / "app.txt").write_text("base\n", encoding="utf-8")
        self._commit("base")

        wt_a, branch_a = await create_worktree(str(self.repo), "task-a", worktree_name="no-qoder-a")
        (Path(wt_a) / "a.txt").write_text("a\n", encoding="utf-8")
        first = await merge_worktree_branch(str(self.repo), wt_a, branch_a)
        self.assertTrue(first["ok"], first)
        self.assertNotIn("qoder", self._git("log", "--format=%B").lower())
        (self.repo / "a.txt").unlink()

        wt_b, branch_b = await create_worktree(str(self.repo), "task-b", worktree_name="no-qoder-b")
        (Path(wt_b) / "b.txt").write_text("b\n", encoding="utf-8")
        second = await merge_worktree_branch(
            str(self.repo), wt_b, branch_b, commit_message="fix(core): clean change"
        )
        self.assertTrue(second["ok"], second)
        log = self._git("log", "--format=%B").lower()
        self.assertNotIn("qoder", log)
        self.assertNotIn("feat(qoder)", log)
        self.assertEqual(int(self._git("rev-list", "--count", "HEAD").strip()), 2)

    async def test_merge_worktree_branch_conflict_aborts_cleanly(self) -> None:
        (self.repo / "app.txt").write_text("base\n", encoding="utf-8")
        self._commit("base")

        worktree_path, branch = await create_worktree(
            str(self.repo), "task-c", worktree_name="conflict"
        )
        wt = Path(worktree_path)
        (wt / "app.txt").write_text("worktree version\n", encoding="utf-8")

        (self.repo / "app.txt").write_text("main version\n", encoding="utf-8")
        self._commit("main change")

        result = await merge_worktree_branch(str(self.repo), worktree_path, branch)

        self.assertFalse(result["ok"], result)
        self.assertTrue(result["conflict"])
        self.assertEqual(self._git("status", "--short").strip(), "")
        self.assertEqual((self.repo / "app.txt").read_text(encoding="utf-8"), "main version\n")


if __name__ == "__main__":
    unittest.main()
