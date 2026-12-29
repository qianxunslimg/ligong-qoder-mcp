from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ligong import cli, cli_output, jobs


class DiffModeBudgetTests(unittest.TestCase):
    def test_single_auto_keeps_small_diff_and_truncates_large_diff(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            rf = Path(d) / "result.json"
            rf.write_text("{}", encoding="utf-8")

            small = cli_output.compact_task_payload(
                {
                    "task_id": "q-11111111",
                    "status": "completed",
                    "git_diff": "+hello\n",
                    "git_diff_stat": "a.py | 1 +\n",
                    "result_file": str(rf),
                },
                diff_mode="auto",
                is_batch=False,
                batch_size=1,
            )
            self.assertEqual(small["git_diff"], "+hello\n")
            self.assertNotIn("git_diff_truncated", small)
            self.assertNotIn("git_diff_omitted", small)

            big_diff = "+" + ("x" * 12000)
            large = cli_output.compact_task_payload(
                {
                    "task_id": "q-22222222",
                    "status": "completed",
                    "worktree_path": "/tmp/wt",
                    "git_diff": big_diff,
                    "git_diff_stat": "big.py | 1 +\n",
                    "result_file": str(rf),
                },
                diff_mode="auto",
                is_batch=False,
                batch_size=1,
            )
            self.assertTrue(large["git_diff_truncated"])
            self.assertEqual(large["git_diff_chars"], len(big_diff))
            self.assertLess(len(large["git_diff"]), len(big_diff))
            self.assertIn("ligong review q-22222222", large["git_diff"])

    def test_multi_item_batch_auto_omits_raw_diff_and_keeps_stat(self) -> None:
        payload = {
            "ok": True,
            "total": 2,
            "completed": 2,
            "results": [
                {
                    "task_id": "q-aaaa1111",
                    "status": "completed",
                    "git_diff_stat": "a.py | 10 +++++\n",
                    "git_diff": "+line\n" * 200,
                },
                {
                    "task_id": "q-bbbb2222",
                    "status": "completed",
                    "git_diff_stat": "b.py | 5 +++++\n",
                    "git_diff": "+other\n" * 200,
                },
            ],
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli_output.print_task_json(payload, full_json=False, diff_mode="auto")
        parsed = json.loads(buf.getvalue())
        for item in parsed["results"]:
            self.assertNotIn("git_diff", item)
            self.assertTrue(item["git_diff_omitted"])
            self.assertGreater(item["git_diff_chars"], 0)
            self.assertIn("git_diff_stat", item)

        buf_full = io.StringIO()
        with redirect_stdout(buf_full):
            cli_output.print_task_json(payload, full_json=False, diff_mode="full")
        parsed_full = json.loads(buf_full.getvalue())
        self.assertEqual(parsed_full["results"][0]["git_diff"], "+line\n" * 200)

    def test_cli_parser_accepts_diff_mode_and_gc(self) -> None:
        parser = cli.build_parser()
        run_args = parser.parse_args(["run", "--cwd", "/tmp", "--diff-mode", "stat", "hello"])
        self.assertEqual(run_args.diff_mode, "stat")
        batch_args = parser.parse_args(
            ["batch", "--cwd", "/tmp", "--tasks-file", "/tmp/t.json", "--diff-mode", "compact"]
        )
        self.assertEqual(batch_args.diff_mode, "compact")
        gc_args = parser.parse_args(["gc", "--days", "7", "--apply"])
        self.assertEqual(gc_args.days, 7)
        self.assertTrue(gc_args.apply)


class ZombieSelfHealAndGcTests(unittest.TestCase):
    def test_gc_dry_run_and_apply_reconcile_zombies_and_prune_expired(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs = Path(d)
            active = runs / ".active"
            active.mkdir(parents=True)
            old_ts = time.time() - 20 * 86400

            def _make_run(tid: str, status: str, *, pid: int = 99999999, with_result: bool = True, age_old: bool = True) -> Path:
                job = runs / tid
                job.mkdir(parents=True)
                meta = {
                    "task_id": tid,
                    "status": status,
                    "pid": pid,
                    "started_at": old_ts - 60 if age_old else time.time() - 60,
                    "finished_at": old_ts if (status != "running" and age_old) else None,
                }
                (job / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
                if with_result:
                    (job / "result.json").write_text(json.dumps(meta), encoding="utf-8")
                if age_old:
                    for fp in job.iterdir():
                        os.utime(fp, (old_ts, old_ts))
                    os.utime(job, (old_ts, old_ts))
                return job

            zombie = _make_run("q-11111111", "running", pid=99999999, with_result=False, age_old=False)
            (active / zombie.name).touch()
            old_done = _make_run("q-22222222", "completed", with_result=True, age_old=True)
            old_failed = _make_run("q-33333333", "failed", with_result=True, age_old=True)
            live = _make_run("q-44444444", "running", pid=os.getpid(), with_result=False, age_old=False)
            (active / live.name).touch()

            with mock.patch.object(jobs, "is_pid_alive", side_effect=lambda p: p == os.getpid()):
                preview = jobs.gc_jobs(days=14, apply=False, runs_dir=runs)
                self.assertTrue(preview["dry_run"])
                self.assertEqual(preview["reconciled_zombies"], [zombie.name])
                self.assertEqual(preview["task_ids"], [old_done.name, old_failed.name])
                # Dry-run must NOT mutate zombie meta.json or delete files
                self.assertEqual(jobs.read_job_meta(zombie.name, runs)["status"], "running")
                self.assertTrue(old_done.is_dir())
                self.assertTrue(old_failed.is_dir())

                applied = jobs.gc_jobs(days=14, apply=True, runs_dir=runs)
                self.assertFalse(applied["dry_run"])
                self.assertEqual(applied["reconciled_zombies"], [zombie.name])
                self.assertEqual(applied["pruned_count"], 2)
                self.assertEqual(jobs.read_job_meta(zombie.name, runs)["status"], "crashed")
                self.assertFalse((active / zombie.name).exists())
                self.assertFalse(old_done.exists())
                self.assertFalse(old_failed.exists())
                # Live process must stay untouched
                self.assertEqual(jobs.read_job_meta(live.name, runs)["status"], "running")
                self.assertTrue((active / live.name).exists())
