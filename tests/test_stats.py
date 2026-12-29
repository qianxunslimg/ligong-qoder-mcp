import os
import tempfile
import time
import unittest
from pathlib import Path

from ligong.cli import build_parser
from ligong.server import TaskRecord, _ingest_stream_line, _publish
from ligong.stats import (
    estimate_tokens,
    format_offload_summary,
    format_stats_report,
    load_stats,
    read_antigravity_turn_info,
    record_batch_offload,
    record_task_stats,
    summarize_brain_transcripts,
    summarize_codex_sessions,
    summarize_ligong_stats,
)


class TestEstimateTokens(unittest.TestCase):
    def test_empty(self) -> None:
        self.assertEqual(estimate_tokens(""), 0)

    def test_ascii(self) -> None:
        self.assertEqual(estimate_tokens("hello"), 1)  # 5 / 4 = 1.25 -> 1

    def test_cjk(self) -> None:
        self.assertEqual(estimate_tokens("你好"), 2)  # 2 * 1.2 = 2.4 -> 2

    def test_mixed(self) -> None:
        self.assertEqual(estimate_tokens("你好hello"), 4)  # 2.4 + 1.25 = 3.65 -> 4


class TestStatsLedger(unittest.TestCase):
    def test_record_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "nested" / "stats.jsonl"
            record_task_stats({"status": "completed", "turns_completed": 3}, f)
            record_task_stats({"status": "failed", "turns_completed": 1}, f)
            entries = load_stats(stats_file=f)
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0]["status"], "completed")
            self.assertIsInstance(entries[0]["timestamp"], float)

    def test_load_stats_skips_malformed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "stats.jsonl"
            f.write_text(
                '{"status":"completed"}\nnot-json\n{"broken": \n',
                encoding="utf-8",
            )
            entries = load_stats(stats_file=f)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["status"], "completed")

    def test_load_stats_days_filter(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "stats.jsonl"
            now = time.time()
            record_task_stats({"status": "completed", "timestamp": now - 10 * 86400}, f)
            record_task_stats({"status": "failed", "timestamp": now}, f)
            entries = load_stats(days=1, stats_file=f)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["status"], "failed")


class TestSummarizeLigongStats(unittest.TestCase):
    def test_summarize(self) -> None:
        entries = [
            {
                "status": "completed",
                "model": "m1",
                "turns_completed": 5,
                "duration_seconds": 10.0,
                "duration_api_ms": 1000,
                "reported_input_tokens": 100,
                "reported_output_tokens": 50,
                "estimated_prompt_tokens": 120,
                "estimated_output_tokens": 60,
                "context_usage_ratio": 0.5,
            },
            {
                "status": "failed",
                "model": "m1",
                "turns_completed": 2,
                "duration_seconds": 3.0,
                "duration_api_ms": 200,
                "reported_input_tokens": 10,
                "reported_output_tokens": 5,
                "estimated_prompt_tokens": 20,
                "estimated_output_tokens": 10,
                "context_usage_ratio": 0.0,
            },
            {
                "status": "timeout",
                "model": "m2",
                "turns_completed": 1,
                "duration_seconds": 1.5,
                "estimated_prompt_tokens": 30,
                "estimated_output_tokens": 0,
                "context_usage_ratio": 0.0,
            },
        ]
        s = summarize_ligong_stats(entries)
        self.assertEqual(s["total_tasks"], 3)
        self.assertEqual(s["completed_tasks"], 1)
        self.assertEqual(s["failed_tasks"], 1)
        self.assertEqual(s["timeout_tasks"], 1)
        self.assertEqual(s["total_turns"], 8)
        self.assertEqual(s["total_duration_seconds"], 14.5)
        self.assertEqual(s["total_api_ms"], 1200)
        self.assertEqual(s["reported_input_tokens"], 110)
        self.assertEqual(s["reported_output_tokens"], 55)
        self.assertEqual(s["estimated_prompt_tokens"], 170)
        self.assertEqual(s["estimated_output_tokens"], 70)
        # entry1 ratio 0.5 -> 64000; entry2 -> 30; entry3 -> 30
        self.assertEqual(s["estimated_context_tokens"], 64060)

        by_model = s["by_model"]
        self.assertEqual(by_model["m1"]["tasks"], 2)
        self.assertEqual(by_model["m1"]["turns"], 7)
        self.assertEqual(by_model["m1"]["duration_seconds"], 13.0)
        self.assertEqual(by_model["m1"]["estimated_context_tokens"], 64030)
        self.assertEqual(by_model["m2"]["tasks"], 1)
        self.assertEqual(by_model["m2"]["estimated_context_tokens"], 30)

    def test_saved_tokens_and_by_repo_aggregation(self) -> None:
        entries = [
            {
                "status": "completed",
                "model": "m",
                "repo_name": "alpha",
                "turns_completed": 3,
                "estimated_saved_tokens": 1200,
                "worker_tokens_est": 5000,
            },
            {
                "status": "failed",
                "model": "m",
                "repo_name": "alpha",
                "turns_completed": 1,
                "estimated_saved_tokens": 100,
                "worker_tokens_est": 700,
            },
            {
                "status": "completed",
                "model": "m",
                "repo_name": "beta",
                "turns_completed": 2,
                "estimated_saved_tokens": 5000,
                "worker_tokens_est": 9000,
            },
            {
                "status": "completed",
                "model": "m",
                "repo_name": "gamma",
                "turns_completed": 1,
                "estimated_saved_tokens": 1300,
                "worker_tokens_est": 4000,
            },
            {
                "status": "completed",
                "model": "m",
                "repo_name": "",
                "turns_completed": 1,
                "estimated_saved_tokens": 50,
            },
        ]
        s = summarize_ligong_stats(entries)
        self.assertEqual(s["total_saved_tokens"], 7650)
        self.assertNotIn("", s["by_repo"])
        # beta leads on saved tokens; alpha ties gamma on saved tokens and wins on task count.
        self.assertEqual(list(s["by_repo"].keys()), ["beta", "alpha", "gamma"])
        self.assertEqual(
            s["by_repo"]["alpha"],
            {
                "tasks": 2,
                "completed": 1,
                "turns": 4,
                "saved_tokens": 1300,
                "worker_tokens_est": 5700,
            },
        )
        self.assertEqual(
            s["by_repo"]["beta"],
            {
                "tasks": 1,
                "completed": 1,
                "turns": 2,
                "saved_tokens": 5000,
                "worker_tokens_est": 9000,
            },
        )

        text = format_stats_report(s)
        self.assertIn("Top Repos", text)
        self.assertIn("7,650", text)
        self.assertIn("alpha", text)
        self.assertIn("beta", text)
        self.assertIn("gamma", text)
        self.assertLess(text.index("beta"), text.index("alpha"))

        empty_text = format_stats_report(summarize_ligong_stats([]))
        self.assertNotIn("Top Repos", empty_text)

    def test_publish_records_repo_name_and_saved_tokens(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as d:
            stats_file = Path(d) / "stats.jsonl"
            rec = TaskRecord(
                task_id="q-enrich",
                prompt="p",
                repo_dir="/tmp/my-repo",
                exec_cwd="/tmp/my-repo",
                status="running",
                context_usage_ratio=0.25,
            )
            rec.result = "done"
            with mock.patch.dict(
                os.environ,
                {
                    "LIGONG_STATS_FILE": str(stats_file),
                    "LIGONG_DISABLE_BRAIN_CONTEXT": "1",
                },
            ):
                _publish(rec, "completed")
            entries = load_stats(stats_file=stats_file)
            self.assertEqual(len(entries), 1)
            entry = entries[0]
            self.assertEqual(entry["repo_name"], "my-repo")
            self.assertEqual(entry["worker_tokens_est"], 32000)
            self.assertGreater(entry["estimated_saved_tokens"], 0)
            self.assertIsNotNone(entry["estimated_saving_pct"])


class TestSummarizeBrainTranscripts(unittest.TestCase):
    def test_missing_dir(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            summary = summarize_brain_transcripts(brain_dir=Path(d) / "nope")
            self.assertEqual(summary["conversations"], 0)
            self.assertEqual(summary["user_messages"], 0)
            self.assertEqual(summary["brain_turns"], 0)
            self.assertEqual(summary["estimated_brain_input_tokens"], 0)
            self.assertEqual(summary["estimated_brain_output_tokens"], 0)

    def test_parse(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            brain = Path(d) / "brain"
            log_dir = brain / "conv1" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            tf = log_dir / "transcript.jsonl"
            tf.write_text(
                '{"type":"USER_INPUT","content":"hello"}\n'
                '{"type":"PLANNER_RESPONSE","content":"done","thinking":"yes"}\n'
                '{"type":"USER_INPUT","content":"你好"}\n'
                '{"type":"PLANNER_RESPONSE","content":"four","thinking":"ab"}\n'
                "malformed\n",
                encoding="utf-8",
            )
            summary = summarize_brain_transcripts(brain_dir=brain)
            self.assertEqual(summary["conversations"], 1)
            self.assertEqual(summary["user_messages"], 2)
            self.assertEqual(summary["brain_turns"], 2)
            expected_input = estimate_tokens("hello") + estimate_tokens("你好")
            expected_output = (
                estimate_tokens("done")
                + estimate_tokens("yes")
                + estimate_tokens("four")
                + estimate_tokens("ab")
            )
            self.assertEqual(summary["estimated_brain_input_tokens"], expected_input)
            self.assertEqual(summary["estimated_brain_output_tokens"], expected_output)

    def test_days_filter(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            brain = Path(d) / "brain"
            old_dir = brain / "old" / ".system_generated" / "logs"
            new_dir = brain / "new" / ".system_generated" / "logs"
            old_dir.mkdir(parents=True)
            new_dir.mkdir(parents=True)
            old_file = old_dir / "transcript.jsonl"
            new_file = new_dir / "transcript.jsonl"
            old_file.write_text('{"type":"USER_INPUT","content":"x"}', encoding="utf-8")
            new_file.write_text('{"type":"USER_INPUT","content":"y"}', encoding="utf-8")
            old_time = time.time() - 10 * 86400
            os.utime(old_file, (old_time, old_time))
            summary = summarize_brain_transcripts(brain_dir=brain, days=1)
            self.assertEqual(summary["conversations"], 1)
            self.assertEqual(summary["user_messages"], 1)


class TestFormatStatsReport(unittest.TestCase):
    def test_report_with_and_without_brain(self) -> None:
        ligong = summarize_ligong_stats(
            [
                {
                    "status": "completed",
                    "model": "m",
                    "turns_completed": 1,
                    "estimated_prompt_tokens": 10,
                    "estimated_output_tokens": 5,
                }
            ]
        )
        text = format_stats_report(
            ligong,
            brain_summary={
                "conversations": 1,
                "user_messages": 2,
                "brain_turns": 3,
                "estimated_brain_input_tokens": 100,
                "estimated_brain_output_tokens": 200,
            },
        )
        self.assertIn("Token & Workload Telemetry", text)
        self.assertIn("Per-model breakdown", text)
        self.assertIn("Brain (Antigravity)", text)
        self.assertIn("estimates", text)

        text2 = format_stats_report(ligong)
        self.assertNotIn("Brain (Antigravity)", text2)

    def test_report_with_codex(self) -> None:
        ligong = summarize_ligong_stats([])
        text = format_stats_report(
            ligong,
            codex_summary={
                "sessions": 2,
                "tasks_completed": 3,
                "total_tokens": 1000,
                "input_tokens": 500,
                "cached_input_tokens": 100,
                "output_tokens": 300,
                "reasoning_output_tokens": 100,
            },
        )
        self.assertIn("Codex Brain", text)
        self.assertIn("Tasks completed", text)
        self.assertIn("Sessions", text)
        self.assertIn("1,000", text)


class TestSummarizeCodexSessions(unittest.TestCase):
    def test_missing_dir(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            s = summarize_codex_sessions(codex_dir=Path(d) / "nope")
            self.assertEqual(s["sessions"], 0)
            self.assertEqual(s["tasks_completed"], 0)
            self.assertEqual(s["total_tokens"], 0)
            self.assertEqual(s["input_tokens"], 0)
            self.assertEqual(s["output_tokens"], 0)

    def test_parse_token_count_and_task_complete(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            sess = Path(d) / "sessions"
            f = sess / "rollout" / "s1.jsonl"
            f.parent.mkdir(parents=True)
            f.write_text(
                '{"type":"event_msg","payload":{"type":"task_complete"}}\n'
                '{"type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":'
                '{"input_tokens":100,"cached_input_tokens":20,"output_tokens":50,'
                '"reasoning_output_tokens":10,"total_tokens":180}}}}\n'
                '{"type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":'
                '{"input_tokens":200,"cached_input_tokens":30,"output_tokens":60,'
                '"reasoning_output_tokens":15,"total_tokens":305}}}}\n'
                '{"type":"other"}\n',
                encoding="utf-8",
            )
            s = summarize_codex_sessions(codex_dir=sess)
            self.assertEqual(s["sessions"], 1)
            self.assertEqual(s["tasks_completed"], 1)
            # last token_count event wins
            self.assertEqual(s["input_tokens"], 200)
            self.assertEqual(s["cached_input_tokens"], 30)
            self.assertEqual(s["output_tokens"], 60)
            self.assertEqual(s["reasoning_output_tokens"], 15)
            self.assertEqual(s["total_tokens"], 305)

    def test_days_filter(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            sess = Path(d) / "sessions"
            old = sess / "old" / "a.jsonl"
            new = sess / "new" / "b.jsonl"
            old.parent.mkdir(parents=True)
            new.parent.mkdir(parents=True)
            old.write_text(
                '{"type":"event_msg","payload":{"type":"task_complete"}}\n',
                encoding="utf-8",
            )
            new.write_text(
                '{"type":"event_msg","payload":{"type":"task_complete"}}\n',
                encoding="utf-8",
            )
            old_time = time.time() - 10 * 86400
            os.utime(old, (old_time, old_time))
            s = summarize_codex_sessions(codex_dir=sess, days=1)
            self.assertEqual(s["sessions"], 1)
            self.assertEqual(s["tasks_completed"], 1)


class TestIngestStreamLineUsage(unittest.TestCase):
    def test_usage_extraction(self) -> None:
        rec = TaskRecord(task_id="q-test", prompt="p", repo_dir="/tmp", exec_cwd="/tmp")
        _ingest_stream_line(
            rec,
            '{"type":"assistant","message":{"content":[{"type":"text","text":"hi"}]},'
            '"usage":{"context_usage_ratio":0.3}}',
        )
        self.assertEqual(rec.context_usage_ratio, 0.3)

        _ingest_stream_line(
            rec,
            '{"type":"assistant","message":{"content":[{"type":"text","text":"hi"}]},'
            '"usage":{"context_usage_ratio":0.2}}',
        )
        self.assertEqual(rec.context_usage_ratio, 0.3)

        _ingest_stream_line(
            rec,
            '{"type":"result","subtype":"success","duration_api_ms":1234,'
            '"usage":{"input_tokens":500,"output_tokens":250,"context_usage_ratio":0.9}}',
        )
        self.assertEqual(rec.duration_api_ms, 1234)
        self.assertEqual(rec.reported_input_tokens, 500)
        self.assertEqual(rec.reported_output_tokens, 250)
        self.assertEqual(rec.context_usage_ratio, 0.9)

        full = rec.to_full_dict()
        self.assertEqual(full["usage"]["reported_input_tokens"], 500)
        self.assertEqual(full["usage"]["reported_output_tokens"], 250)
        self.assertEqual(full["usage"]["context_usage_ratio"], 0.9)
        self.assertEqual(full["usage"]["duration_api_ms"], 1234)


class TestCliStatsParser(unittest.TestCase):
    def test_stats_flags(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["stats"])
        self.assertEqual(args.command, "stats")
        self.assertIsNone(args.days)
        self.assertFalse(args.json)
        self.assertFalse(args.no_brain)
        self.assertIsNone(args.stats_file)

        args2 = parser.parse_args(
            ["stats", "--days", "7", "--json", "--no-brain", "--stats-file", "/tmp/s.jsonl"]
        )
        self.assertEqual(args2.days, 7)
        self.assertTrue(args2.json)
        self.assertTrue(args2.no_brain)
        self.assertEqual(args2.stats_file, "/tmp/s.jsonl")


class TestOffloadSummary(unittest.TestCase):
    def test_context_ratio_and_reported_offload_hints(self) -> None:
        import json
        from unittest import mock

        from ligong.stats import (
            compute_offload_summary,
            format_offload_summary,
            read_antigravity_turn_tokens,
        )
        from ligong.tasks import TaskRecord

        # Standalone (no brain_turn_tokens) explicitly labels single-task compression
        qoder_offload = compute_offload_summary(
            context_usage_ratio=0.30,
            estimated_prompt_tokens=600,
            estimated_output_tokens=400,
            diff_tokens=200,
        )
        self.assertEqual(qoder_offload["offload_scope"], "task")
        self.assertEqual(qoder_offload["offload_source"], "context_ratio")
        self.assertEqual(qoder_offload["worker_tokens_est"], 38400)
        self.assertEqual(qoder_offload["estimated_saved_tokens"], 37200)
        self.assertEqual(qoder_offload["estimated_saving_pct"], 97)
        self.assertEqual(qoder_offload["offload_hint"], "单任务省 ~37.2k tok (~97%)")

        # Whole-turn mode includes post-return boundary + reply overhead in Brain denominator
        turn_offload = compute_offload_summary(
            context_usage_ratio=0.25,  # 32,000 worker tokens
            estimated_prompt_tokens=1000,
            estimated_output_tokens=1000,
            diff_tokens=0,  # boundary = 2,000; saved = 30,000
            brain_turn_tokens=50000,  # brain_full_est = 50,000 + 2,000 + 4,000 = 56,000 -> 30k / 86k = 35%
        )
        self.assertEqual(turn_offload["offload_scope"], "turn")
        self.assertEqual(turn_offload["brain_turn_tokens"], 50000)
        self.assertEqual(turn_offload["brain_turn_est_tokens"], 56000)
        self.assertEqual(turn_offload["estimated_saving_pct"], 35)
        self.assertEqual(turn_offload["offload_hint"], "本轮省 ~30.0k tok (~35%)")

        codex_offload = compute_offload_summary(
            reported_input_tokens=40000,
            reported_output_tokens=2000,
            estimated_prompt_tokens=1000,
            estimated_output_tokens=1000,
            diff_tokens=2000,
        )
        self.assertEqual(codex_offload["offload_source"], "reported")
        self.assertEqual(codex_offload["offload_hint"], "单任务省 ~38.0k tok (~90%)")

        # Tiny tasks and zero usage omit offload_hint cleanly
        self.assertEqual(compute_offload_summary(), {})
        self.assertEqual(format_offload_summary(300, 100), {})

        # Low-compression tasks fall back to neutral "分担" label
        low_comp = format_offload_summary(2000, 1950)
        self.assertEqual(low_comp["offload_hint"], "分担 ~2.0k tok")

        # read_antigravity_turn_tokens sums ONLY PLANNER_RESPONSE steps after the last USER_EXPLICIT input
        with tempfile.TemporaryDirectory() as d:
            app_dir = Path(d)
            conv_id = "conv-test-123"
            tpath = app_dir / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True)
            rows = [
                {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "old question"},
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 99999, "cache_read_tokens": 0, "output_tokens": 500},
                {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "current question"},
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 2000, "cache_read_tokens": 300000, "output_tokens": 500},
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 3000, "cache_read_tokens": 302500, "output_tokens": 500},
            ]
            tpath.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            self.assertEqual(
                read_antigravity_turn_tokens(conversation_id=conv_id, app_data_dir=app_dir),
                6000,
            )

            # Mid-run status-check messages AFTER task `since_ts` must NOT reset the initiating turn's tokens
            rows_cross_turn = [
                {
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": "2026-12-17T06:40:00Z",
                    "content": "old unrelated turn",
                },
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 88888, "output_tokens": 112},
                {
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": "2026-12-17T06:45:14Z",
                    "content": "kick off 24-repo batch",
                },
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 14000, "output_tokens": 5200},
                {
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": "2026-12-17T06:49:23Z",
                    "content": "how is stage 3 going?",
                },
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 2300, "output_tokens": 500},
            ]
            tpath.write_text("\n".join(json.dumps(r) for r in rows_cross_turn) + "\n", encoding="utf-8")
            from datetime import datetime, timezone

            batch_start_ts = datetime(2026, 12, 17, 6, 45, 30, tzinfo=timezone.utc).timestamp()
            # Without since_ts -> resets at 06:49:23Z (2,800)
            self.assertEqual(
                read_antigravity_turn_tokens(conversation_id=conv_id, app_data_dir=app_dir),
                2800,
            )
            # With since_ts=06:45:30Z -> anchors to 06:45:14Z initiating turn (19,200) and stops
            # before the subsequent separate USER_INPUT at 06:49:23Z so unrelated later turns don't pollute it.
            tokens_turn, anchor_turn = read_antigravity_turn_info(
                conversation_id=conv_id,
                app_data_dir=app_dir,
                since_ts=batch_start_ts,
            )
            self.assertEqual(tokens_turn, 19200)
            self.assertTrue(anchor_turn and anchor_turn.startswith(f"{conv_id}:"))

            # Prefix-cache cold-start spike after long idle in an old session (e.g. 466k input, 0 cache_read)
            # must be discounted to realistic fresh input rather than distorting the turn denominator by 20x.
            rows_cold_start = [
                {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "earlier session work"},
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 3000,
                    "cache_read_tokens": 450000,
                    "output_tokens": 1000,
                },
                {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "4.5h later question"},
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 466377,
                    "cache_read_tokens": 0,
                    "output_tokens": 752,
                },
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 2500,
                    "cache_read_tokens": 466378,
                    "output_tokens": 500,
                },
            ]
            tpath.write_text("\n".join(json.dumps(r) for r in rows_cold_start) + "\n", encoding="utf-8")
            # Discounted step 1: 3,500 + 752 = 4,252; step 2: 2,500 + 500 = 3,000 -> total 7,252
            self.assertEqual(
                read_antigravity_turn_tokens(conversation_id=conv_id, app_data_dir=app_dir),
                7252,
            )

            # Subagent tool-call floor & monotonic turns_completed when qodercli spawns internal Agents
            sub_rec = TaskRecord("q-sub", "cross-repo audit", "/r", "/r")
            for _ in range(160):
                _ingest_stream_line(
                    sub_rec,
                    '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"git grep foo"}}]}}',
                )
            # Intermediate & final `result` events with small outer `num_turns` must NOT shrink turns_completed
            _ingest_stream_line(
                sub_rec,
                '{"type":"result","subtype":"success","num_turns":3,"usage":{"context_usage_ratio":0.1765},"result":"Audit complete"}',
            )
            self.assertEqual(sub_rec.turns_completed, 160)
            self.assertEqual(sub_rec.tool_calls_completed, 160)
            sub_rec.status = "completed"
            with mock.patch.dict(
                os.environ,
                {
                    "ANTIGRAVITY_CONVERSATION_ID": conv_id,
                    "ANTIGRAVITY_APP_DATA_DIR": str(app_dir),
                },
                clear=False,
            ):
                os.environ.pop("LIGONG_DISABLE_BRAIN_CONTEXT", None)
                sub_full = sub_rec.to_full_dict()
                # 160 * 650 = 104,000 > outer 22,592 -> uses subagent_tool_floor (~70–80%+ realistic saving)
                self.assertEqual(sub_full["usage"]["offload_source"], "subagent_tool_floor")
                self.assertEqual(sub_full["usage"]["worker_tokens_est"], 160 * 650)
                self.assertGreaterEqual(sub_full["usage"]["estimated_saving_pct"], 80)

            # Restore baseline rows for TaskRecord test below
            tpath.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            # TaskRecord.to_full_dict uses Antigravity env vars to compute whole-turn percentage
            with mock.patch.dict(
                os.environ,
                {
                    "ANTIGRAVITY_CONVERSATION_ID": conv_id,
                    "ANTIGRAVITY_APP_DATA_DIR": str(app_dir),
                },
                clear=False,
            ):
                os.environ.pop("LIGONG_DISABLE_BRAIN_CONTEXT", None)
                rec = TaskRecord(
                    "q-off",
                    "implement feature",
                    "/r",
                    "/r",
                    status="completed",
                    context_usage_ratio=0.25,
                )
                full = rec.to_full_dict()
                self.assertEqual(full["usage"]["offload_scope"], "turn")
                self.assertEqual(full["usage"]["brain_turn_tokens"], 6000)
                self.assertIn("本轮省 ~", full["usage"]["offload_hint"])

                rec_empty = TaskRecord("q-empty", "hi", "/r", "/r", status="completed")
                self.assertNotIn("offload_hint", rec_empty.to_full_dict()["usage"])

                # Batch subtask reports `子任务分担 ~...` + custom `label` instead of whole-turn `本轮省 %`
                batch_sub = TaskRecord(
                    "q-bsub",
                    "implement shard",
                    "/r",
                    "/r",
                    status="completed",
                    context_usage_ratio=0.20,
                    is_batch=True,
                    label="pilot-shard-a",
                )
                b_full = batch_sub.to_full_dict()
                self.assertEqual(b_full["label"], "pilot-shard-a")
                self.assertEqual(b_full["usage"]["offload_scope"], "batch_subtask")
                self.assertIn("子任务分担 ~", b_full["usage"]["offload_hint"])
                self.assertNotIn("本轮省", b_full["usage"]["offload_hint"])
                self.assertTrue(b_full["usage"].get("turn_anchor"))

    def test_record_batch_offload_reconciles_proportional_brain_shares(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            sf = Path(d) / "stats.jsonl"
            record_task_stats(
                {
                    "task_id": "q-other",
                    "status": "completed",
                    "model": "Auto",
                    "estimated_saved_tokens": 20000,
                    "estimated_saving_pct": 60,
                    "offload_scope": "turn",
                },
                stats_file=sf,
            )
            record_task_stats(
                {
                    "task_id": "q-b1",
                    "status": "completed",
                    "model": "Auto",
                    "estimated_saved_tokens": 60000,
                    "estimated_saving_pct": None,
                    "offload_scope": "batch_subtask",
                },
                stats_file=sf,
            )
            record_task_stats(
                {
                    "task_id": "q-b2",
                    "status": "completed",
                    "model": "Sonus",
                    "estimated_saved_tokens": 40000,
                    "estimated_saving_pct": None,
                    "offload_scope": "batch_subtask",
                },
                stats_file=sf,
            )
            batch_offload = format_offload_summary(
                104000,
                4000,
                source="batch_aggregate",
                brain_turn_tokens=20000,
            )
            # saved=100k, brain_turn_est=20k+4k+4k=28k -> 100/128 = 78%
            self.assertEqual(batch_offload["estimated_saving_pct"], 78)
            patched = record_batch_offload(
                ["q-b1", "q-b2"],
                batch_offload,
                turn_anchor="conv1:12345",
                stats_file=sf,
            )
            self.assertEqual(patched, 2)
            rows = {r["task_id"]: r for r in load_stats(stats_file=sf)}
            self.assertEqual(rows["q-other"]["offload_scope"], "turn")
            self.assertEqual(rows["q-other"]["estimated_saving_pct"], 60)
            self.assertEqual(rows["q-b1"]["offload_scope"], "batch_turn")
            self.assertEqual(rows["q-b1"]["estimated_saving_pct"], 78)
            self.assertEqual(rows["q-b1"]["turn_anchor"], "conv1:12345")
            self.assertEqual(rows["q-b2"]["offload_scope"], "batch_turn")
            self.assertEqual(rows["q-b2"]["estimated_saving_pct"], 78)
            # Proportional shares sum to exact whole-batch brain_turn_est_tokens (28,000)
            self.assertEqual(
                rows["q-b1"]["brain_turn_share_tokens"] + rows["q-b2"]["brain_turn_share_tokens"],
                28000,
            )


if __name__ == "__main__":
    unittest.main()
