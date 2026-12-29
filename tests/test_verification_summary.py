from __future__ import annotations

import json
import unittest

from ligong.cli_output import compact_task_payload
from ligong.tasks import TaskRecord, build_verification_summary


def _diff(path: str, lines: list[str]) -> str:
    body = "\n".join(lines)
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -0,0 +1,0 @@\n"
        f"{body}\n"
    )


class BuildVerificationSummaryTests(unittest.TestCase):
    def test_returns_none_for_read_only_and_empty_tasks(self) -> None:
        self.assertIsNone(build_verification_summary("", "", "", read_only=True))
        self.assertIsNone(
            build_verification_summary(
                "M  foo.py\n",
                _diff("foo.py", ["+x = 1"]),
                read_only=True,
            )
        )
        self.assertIsNone(build_verification_summary("", "", ""))
        self.assertIsNone(build_verification_summary(" \n\t", "  ", "\n"))

    def test_parses_porcelain_renames_untracked_quoted_and_diff_headers(self) -> None:
        status = 'R  old.py -> new.py\n?? foo.py\n M "spaced name.py"\n'
        diff = (
            "diff --git a/old.py b/new.py\n"
            "index 111..222 100644\n"
            "--- a/old.py\n"
            "+++ b/new.py\n"
            "@@ -1 +1,2 @@\n"
            "-gone\n"
            "+added1\n"
            "+added2\n"
            "diff --git a/foo.py b/foo.py\n"
            "--- /dev/null\n"
            "+++ b/foo.py\n"
            "@@ -0,0 +1 @@\n"
            "+hi\n"
        )
        summary = build_verification_summary(status, diff)
        assert summary is not None
        self.assertEqual(
            summary["files"], ["foo.py", "new.py", "spaced name.py"]
        )
        self.assertEqual(summary["file_count"], 3)
        self.assertEqual(summary["insertions"], 3)
        self.assertEqual(summary["deletions"], 1)
        self.assertNotIn("files_truncated", summary)
        self.assertNotIn("lockfiles_touched", summary)
        self.assertNotIn("flags", summary)

    def test_union_with_diff_headers_and_ignores_dev_null(self) -> None:
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -0,0 +1 @@\n"
            "+one\n"
            "diff --git a/src/b.py b//dev/null\n"
            "--- a/src/b.py\n"
            "+++ b//dev/null\n"
        )
        summary = build_verification_summary("", diff)
        assert summary is not None
        self.assertEqual(summary["files"], ["src/a.py"])
        self.assertEqual(summary["insertions"], 1)
        self.assertEqual(summary["deletions"], 0)

    def test_falls_back_to_git_diff_stat_for_counts_and_paths(self) -> None:
        stat = (
            " src/app.py | 5 +++++\n"
            " 1 file changed, 5 insertions(+), 2 deletions(-)\n"
        )
        summary = build_verification_summary("", "", stat)
        assert summary is not None
        self.assertEqual(summary["files"], ["src/app.py"])
        self.assertEqual(summary["file_count"], 1)
        self.assertEqual(summary["insertions"], 5)
        self.assertEqual(summary["deletions"], 2)

        singular = " 1 file changed, 1 insertion(+), 1 deletion(-)\n"
        summary_singular = build_verification_summary("", "", singular)
        assert summary_singular is not None
        self.assertEqual(summary_singular["insertions"], 1)
        self.assertEqual(summary_singular["deletions"], 1)

    def test_caps_files_at_30_with_truncation_flag(self) -> None:
        status = "\n".join(f"?? f{i:02d}.txt" for i in range(35)) + "\n"
        summary = build_verification_summary(status, "")
        assert summary is not None
        self.assertEqual(summary["file_count"], 35)
        self.assertEqual(len(summary["files"]), 30)
        self.assertEqual(summary["files"][0], "f00.txt")
        self.assertEqual(summary["files"][-1], "f29.txt")
        self.assertTrue(summary["files_truncated"])

        exact = "\n".join(f"?? f{i:02d}.txt" for i in range(30)) + "\n"
        summary_exact = build_verification_summary(exact, "")
        assert summary_exact is not None
        self.assertEqual(summary_exact["file_count"], 30)
        self.assertEqual(len(summary_exact["files"]), 30)
        self.assertNotIn("files_truncated", summary_exact)

    def test_detects_test_files_and_lockfiles(self) -> None:
        test_paths = [
            "tests/a.py",
            "pkg/test/a.py",
            "__tests__/a.js",
            "test_a.py",
            "a_test.py",
            "src/foo.test.js",
            "src/foo.spec.ts",
        ]
        for path in test_paths:
            with self.subTest(path=path):
                summary = build_verification_summary(f"M  {path}\n", "")
                assert summary is not None
                self.assertTrue(summary["tests_touched"])

        for path in ["src/app.py", "src/testimonials.py"]:
            with self.subTest(path=path):
                summary = build_verification_summary(f"M  {path}\n", "")
                assert summary is not None
                self.assertFalse(summary["tests_touched"])

        status = "M  uv.lock\nM  web/app.min.js\nM  src/app.py\n"
        summary = build_verification_summary(status, "")
        assert summary is not None
        self.assertEqual(summary["lockfiles_touched"], ["uv.lock", "web/app.min.js"])

    def test_large_diff_by_lines_and_file_count(self) -> None:
        big_diff = "diff --git a/big.py b/big.py\n" + "".join(
            f"+line {i}\n" for i in range(400)
        )
        summary = build_verification_summary("", big_diff)
        assert summary is not None
        self.assertIn("large_diff (400, 1 files)", summary["flags"])

        below_diff = "diff --git a/small.py b/small.py\n" + "".join(
            f"+line {i}\n" for i in range(399)
        )
        summary_below = build_verification_summary("", below_diff)
        assert summary_below is not None
        self.assertNotIn("large_diff (399, 1 files)", summary_below.get("flags", []))

        many_files = "\n".join(f"?? s{i}.py" for i in range(8)) + "\n"
        summary_many = build_verification_summary(many_files, "")
        assert summary_many is not None
        self.assertIn("large_diff (0, 8 files)", summary_many["flags"])

    def test_no_tests_with_code_change_conditions(self) -> None:
        added_20 = ["+x = 1"] * 20
        diff_20 = _diff("src/app.py", added_20)
        summary = build_verification_summary("M  src/app.py\n", diff_20)
        assert summary is not None
        self.assertIn("no_tests_with_code_change", summary["flags"])

        diff_19 = _diff("src/app.py", ["+x = 1"] * 19)
        summary_19 = build_verification_summary("M  src/app.py\n", diff_19)
        assert summary_19 is not None
        self.assertNotIn("no_tests_with_code_change", summary_19.get("flags", []))

        docs_diff = _diff("README.md", ["+docs"] * 50)
        summary_docs = build_verification_summary("M  README.md\n", docs_diff)
        assert summary_docs is not None
        self.assertNotIn("no_tests_with_code_change", summary_docs.get("flags", []))

        mixed_diff = (
            _diff("README.md", ["+docs"] * 30)
            + _diff("src/app.py", ["+x = 1"] * 10)
        )
        summary_mixed = build_verification_summary(
            "M  README.md\nM  src/app.py\n", mixed_diff
        )
        assert summary_mixed is not None
        self.assertNotIn(
            "no_tests_with_code_change", summary_mixed.get("flags", [])
        )

        with_tests_status = "M  src/app.py\n?? tests/test_app.py\n"
        summary_tests = build_verification_summary(with_tests_status, diff_20)
        assert summary_tests is not None
        self.assertTrue(summary_tests["tests_touched"])
        self.assertNotIn("no_tests_with_code_change", summary_tests.get("flags", []))

        lock_diff = _diff("uv.lock", ["+line"] * 30)
        summary_lock = build_verification_summary("M  uv.lock\n", lock_diff)
        assert summary_lock is not None
        self.assertNotIn("no_tests_with_code_change", summary_lock.get("flags", []))

        stat = " src/app.py | 25 +++++\n 1 file changed, 25 insertions(+)\n"
        summary_stat = build_verification_summary("M  src/app.py\n", "", stat)
        assert summary_stat is not None
        self.assertIn("no_tests_with_code_change", summary_stat["flags"])

    def test_detects_flags_without_leaking_secrets(self) -> None:
        akia = "AKIAIOSFODNN7EXAMPLE"
        ghp = "ghp_" + "A" * 30
        sk = "sk-" + "B" * 24
        generic = "supersecret123"
        diff = "\n".join(
            [
                "diff --git a/app.py b/app.py",
                "--- a/app.py",
                "+++ b/app.py",
                "@@ -0,0 +1,13 @@",
                f"+{akia}",
                f"+token = '{ghp}'",
                f"+key = '{sk}'",
                "+-----BEGIN RSA PRIVATE KEY-----",
                f"+password = '{generic}'",
                "+password = 'example12345'",
                "+breakpoint()",
                "+pdb.set_trace()",
                "+console.log('hi')",
                "+debugger;",
                "+# TODO fix",
                "+# TODO again FIXME HACK XXX",
            ]
        )
        summary = build_verification_summary("M  app.py\n", diff)
        assert summary is not None
        self.assertEqual(
            summary["flags"],
            [
                "possible_secret (5 in app.py)",
                "debug_print (4 in app.py)",
                "todo_added (5 in app.py)",
            ],
        )
        serialized = json.dumps(summary)
        for secret in (akia, ghp, sk, generic):
            self.assertNotIn(secret, serialized)

    def test_skips_secret_and_debug_detection_in_test_files(self) -> None:
        akia = "AKIAIOSFODNN7EXAMPLE"
        diff = _diff(
            "tests/test_app.py",
            [
                f"+{akia}",
                "+password = 'supersecret123'",
                "+breakpoint()",
                "+console.log('x')",
                "+# TODO clean up",
            ],
        )
        summary = build_verification_summary("M  tests/test_app.py\n", diff)
        assert summary is not None
        self.assertEqual(summary["flags"], ["todo_added (1 in tests/test_app.py)"])
        self.assertNotIn(akia, json.dumps(summary))

    def test_generic_secret_skipped_on_dummy_lines_but_explicit_prefix_counted(self) -> None:
        akia = "AKIAIOSFODNN7EXAMPLE"
        diff = _diff(
            "app.py",
            [
                '+password = "testpassword123"',
                f"+value = '{akia}'  # test fixture",
            ],
        )
        summary = build_verification_summary("M  app.py\n", diff)
        assert summary is not None
        self.assertEqual(summary["flags"], ["possible_secret (1 in app.py)"])
        self.assertNotIn(akia, json.dumps(summary))

    def test_flags_capped_at_eight_entries(self) -> None:
        diff_parts = []
        status_lines = []
        for i in range(10):
            path = f"f{i:02d}.py"
            status_lines.append(f"?? {path}")
            diff_parts.append(_diff(path, ["+# TODO one"]))
        summary = build_verification_summary(
            "\n".join(status_lines) + "\n", "".join(diff_parts)
        )
        assert summary is not None
        self.assertEqual(len(summary["flags"]), 8)
        self.assertTrue(all(flag.startswith("todo_added") for flag in summary["flags"]))


class TaskRecordVerificationTests(unittest.TestCase):
    def _record(self, *, read_only: bool = False) -> TaskRecord:
        return TaskRecord(
            task_id="q-verification",
            prompt="edit foo.py",
            repo_dir="/tmp/repo",
            exec_cwd="/tmp/repo",
            read_only=read_only,
            git_status="M  foo.py\n",
            git_diff=(
                "diff --git a/foo.py b/foo.py\n"
                "--- a/foo.py\n"
                "+++ b/foo.py\n"
                "@@ -1 +1 @@\n"
                "-old\n"
                "+new\n"
            ),
            git_diff_stat=" foo.py | 2 +-\n 1 file changed, 1 insertion(+), 1 deletion(-)\n",
        )

    def test_to_full_dict_includes_verification_for_dirty_write_task(self) -> None:
        full = self._record().to_full_dict()
        self.assertIn("verification", full)
        self.assertEqual(
            full["verification"],
            {
                "file_count": 1,
                "files": ["foo.py"],
                "insertions": 1,
                "deletions": 1,
                "tests_touched": False,
            },
        )

    def test_to_full_dict_omits_verification_for_read_only_and_empty_tasks(self) -> None:
        self.assertNotIn("verification", self._record(read_only=True).to_full_dict())
        empty = TaskRecord(
            task_id="q-empty",
            prompt="no-op",
            repo_dir="/tmp/repo",
            exec_cwd="/tmp/repo",
        )
        self.assertNotIn("verification", empty.to_full_dict())

    def test_compact_task_payload_preserves_verification_in_batch_stat_mode(self) -> None:
        full = self._record().to_full_dict()
        compacted = compact_task_payload(
            full, diff_mode="stat", is_batch=True, batch_size=2
        )
        self.assertNotIn("git_diff", compacted)
        self.assertEqual(compacted["verification"], full["verification"])

        single = compact_task_payload(
            full, diff_mode="stat", is_batch=False, batch_size=1
        )
        self.assertEqual(single["verification"], full["verification"])


if __name__ == "__main__":
    unittest.main()
