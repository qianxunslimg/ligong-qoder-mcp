import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ligong.events import is_mutating_shell_command
from ligong.server import (
    TaskRecord,
    _execute_task,
    _ingest_stream_line,
    _prepare_task_record,
)


def _write_fake_qoder(directory: Path, name: str, script_body: str) -> Path:
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _qoder_thinking(thought: str) -> str:
    return json.dumps(
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": thought}]}}
    )


def _qoder_tool(name: str = "Read", path: str = "a.py") -> str:
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "name": name, "input": {"file_path": path}}]
            },
        }
    )


class TestPureThinkingTurns(unittest.TestCase):
    def test_pure_thinking_does_not_increment_turns_and_keeps_observability(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            progress = Path(d) / "progress.md"
            events: list[dict] = []
            rec = TaskRecord(
                "q-think",
                "p",
                "/tmp",
                "/tmp",
                progress_file=str(progress),
                _on_event=events.append,
            )
            _ingest_stream_line(rec, _qoder_thinking("Inspecting module entry point first"))
            self.assertEqual(rec.turns_completed, 0)
            self.assertEqual(rec.last_activity, "thinking:Inspecting module entry point first")
            self.assertFalse(rec.in_tool_call)
            self.assertTrue(progress.exists())
            self.assertIn("Inspecting module entry point first", progress.read_text(encoding="utf-8"))
            turn_events = [e for e in events if e.get("kind") == "turn"]
            self.assertEqual(len(turn_events), 1)
            self.assertEqual(turn_events[0]["turn"], 0)
            self.assertIn("thinking:", turn_events[0]["activity"])
            self.assertEqual(turn_events[0]["thinking"], "Inspecting module entry point first")
            self.assertIsNone(turn_events[0]["text"])
            self.assertEqual(turn_events[0]["tools"], [])
            self.assertTrue(rec.last_event_at > 0)

            _ingest_stream_line(rec, _qoder_tool())
            self.assertEqual(rec.turns_completed, 1)
            self.assertEqual(rec.last_activity, "turn 1: tool:Read(a.py)")

            _ingest_stream_line(rec, _qoder_thinking("Now summarize"))
            self.assertEqual(rec.turns_completed, 1)
            self.assertEqual(rec.last_activity, "turn 1: thinking:Now summarize")
            self.assertFalse(rec.in_tool_call)

    def test_pure_thinking_with_trace_disabled_still_skips_turn_increment(self) -> None:
        events: list[dict] = []
        rec = TaskRecord("q-think-notrace", "p", "/tmp", "/tmp", _on_event=events.append)
        with mock.patch.dict(os.environ, {"LIGONG_TRACE": "0"}):
            _ingest_stream_line(rec, _qoder_thinking("Hidden reasoning"))
        self.assertEqual(rec.turns_completed, 0)
        self.assertEqual(rec.last_activity, "thinking")
        turn_events = [e for e in events if e.get("kind") == "turn"]
        self.assertEqual(len(turn_events), 1)
        self.assertEqual(turn_events[0]["turn"], 0)
        self.assertIsNone(turn_events[0]["thinking"])
        self.assertIsNone(turn_events[0]["text"])
        self.assertEqual(turn_events[0]["tools"], [])

    def test_thinking_with_text_or_tool_still_counts_as_turn(self) -> None:
        rec = TaskRecord("q-mixed", "p", "/tmp", "/tmp")
        _ingest_stream_line(
            rec,
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "thinking", "thinking": "plan"},
                            {"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}},
                        ]
                    },
                }
            ),
        )
        self.assertEqual(rec.turns_completed, 1)

        _ingest_stream_line(
            rec,
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "reasoning_content": "done thinking",
                        "content": [{"type": "text", "text": "Summary complete"}],
                    },
                }
            ),
        )
        self.assertEqual(rec.turns_completed, 2)

    def test_result_num_turns_still_raises_turns_completed(self) -> None:
        rec = TaskRecord("q-result", "p", "/tmp", "/tmp")
        _ingest_stream_line(rec, _qoder_tool())
        _ingest_stream_line(
            rec,
            json.dumps({"type": "result", "subtype": "success", "num_turns": 5, "result": "ok"}),
        )
        self.assertEqual(rec.turns_completed, 5)
        self.assertEqual(rec.result, "ok")


class TestTimeoutErrorPreservation(unittest.TestCase):
    def test_result_operation_aborted_preserves_timeout_error_and_last_activity(self) -> None:
        rec = TaskRecord("q-abort", "p", "/tmp", "/tmp")
        rec.timeout_reason = "max_turns"
        rec.error = "qodercli reached max_turns safety cap (4 turns) without finishing (last)"
        rec.last_activity = "turn 4: tool:Read(a.py)"
        _ingest_stream_line(
            rec,
            json.dumps(
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}}]}}
            ),
        )
        rec.last_activity = "turn 4: tool:Read(a.py)"

        _ingest_stream_line(
            rec,
            json.dumps(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": "Operation aborted",
                    "num_turns": 4,
                    "duration_api_ms": 1234,
                    "usage": {"input_tokens": 100, "output_tokens": 20},
                }
            ),
        )
        self.assertEqual(
            rec.error,
            "qodercli reached max_turns safety cap (4 turns) without finishing (last)",
        )
        self.assertEqual(rec.last_activity, "turn 4: tool:Read(a.py)")
        self.assertEqual(rec.duration_api_ms, 1234)
        self.assertEqual(rec.reported_input_tokens, 100)
        self.assertEqual(rec.reported_output_tokens, 20)

    def test_error_event_and_result_preserve_idle_timeout(self) -> None:
        rec = TaskRecord("q-idle", "p", "/tmp", "/tmp")
        rec.timeout_reason = "idle_timeout"
        rec.error = "qodercli idle_timeout after 10s (turn 2: text:waiting)"
        rec.last_activity = "turn 2: text:waiting"
        _ingest_stream_line(
            rec,
            json.dumps({"type": "error", "message": "Operation aborted"}),
        )
        _ingest_stream_line(
            rec,
            json.dumps(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "errors": ["Operation aborted"],
                }
            ),
        )
        self.assertEqual(rec.error, "qodercli idle_timeout after 10s (turn 2: text:waiting)")
        self.assertEqual(rec.last_activity, "turn 2: text:waiting")

    def test_result_error_without_timeout_still_records_error(self) -> None:
        rec = TaskRecord("q-err", "p", "/tmp", "/tmp")
        _ingest_stream_line(
            rec,
            json.dumps(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": "Operation aborted",
                }
            ),
        )
        self.assertEqual(rec.last_activity, "finished (error_during_execution)")
        self.assertIsNotNone(rec.error)


class TestCodexPureThinkingParity(unittest.TestCase):
    def _codex_item(self, itype: str, **fields: str) -> str:
        return json.dumps({"type": "item.completed", "item": {"type": itype, **fields}})

    def test_reasoning_item_does_not_increment_turns(self) -> None:
        events: list[dict] = []
        rec = TaskRecord("c-think", "p", "/tmp", "/tmp", _on_event=events.append, backend="codex")
        _ingest_stream_line(rec, self._codex_item("reasoning", text="Checking files first"))
        self.assertEqual(rec.turns_completed, 0)
        self.assertEqual(rec.last_activity, "thinking:Checking files first")
        turn_events = [e for e in events if e.get("kind") == "turn"]
        self.assertEqual(len(turn_events), 1)
        self.assertEqual(turn_events[0]["turn"], 0)
        self.assertEqual(turn_events[0]["thinking"], "Checking files first")
        self.assertEqual(turn_events[0]["tools"], [])

        _ingest_stream_line(rec, json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "pytest -q"}}))
        self.assertEqual(rec.turns_completed, 1)
        _ingest_stream_line(rec, self._codex_item("agent_message", text="All checks passed"))
        self.assertEqual(rec.turns_completed, 2)

    def test_reasoning_item_trace_disabled_parity(self) -> None:
        rec = TaskRecord("c-think-notrace", "p", "/tmp", "/tmp", backend="codex")
        with mock.patch.dict(os.environ, {"LIGONG_TRACE": "0"}):
            _ingest_stream_line(rec, self._codex_item("reasoning", text="Hidden"))
        self.assertEqual(rec.turns_completed, 0)
        self.assertEqual(rec.last_activity, "thinking")

    def test_codex_final_events_preserve_timeout_error(self) -> None:
        rec = TaskRecord("c-timeout", "p", "/tmp", "/tmp", backend="codex")
        rec.timeout_reason = "idle_timeout"
        rec.error = "codex idle_timeout after 10s (turn 1: tool:Bash)"
        rec.last_activity = "turn 1: tool:Bash"
        rec.last_assistant_text = "partial message"

        _ingest_stream_line(rec, json.dumps({"type": "error", "error": {"message": "Operation aborted"}}))
        _ingest_stream_line(rec, json.dumps({"type": "turn.failed", "error": {"message": "Operation aborted"}}))
        _ingest_stream_line(
            rec,
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 10}}),
        )
        self.assertEqual(rec.error, "codex idle_timeout after 10s (turn 1: tool:Bash)")
        self.assertEqual(rec.last_activity, "turn 1: tool:Bash")
        self.assertEqual(rec.reported_input_tokens, 50)
        self.assertEqual(rec.reported_output_tokens, 10)
        self.assertIsNone(rec.result)


class TestThinkingAndTimeoutIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_pure_thinking_does_not_trip_max_turns_or_no_edit_caps(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_thinking_pairs.py",
                """
import json
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-pairs"}), flush=True)
for i in range(1, 3):
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": f"reason {i}"}]}}), flush=True)
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": f"echo {i}"}}]}}), flush=True)
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "num_turns": 2, "result": "DONE"}), flush=True)
""",
            )
            env = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "QODERCLI_BIN": str(fake),
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(tmp / "runs"),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }
            with mock.patch.dict(os.environ, env):
                os.environ.pop("LIGONG_WORKER", None)
                rec = await _prepare_task_record(
                    "Count turns", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=10,
                    max_turns=3,
                    no_edit_turns=3,
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec.status, "completed")
                self.assertEqual(rec.turns_completed, 2)
                self.assertEqual(rec.result, "DONE")

    async def test_sigint_operation_aborted_result_keeps_idle_timeout_error(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "work"
            work_dir.mkdir()
            fake = _write_fake_qoder(
                tmp,
                "fake_abort_result.py",
                """
import json, signal, sys, time
def on_sigint(signum, frame):
    print(json.dumps({
        "type": "result",
        "subtype": "error_during_execution",
        "is_error": True,
        "result": "Operation aborted",
        "num_turns": 1,
    }), flush=True)
    sys.exit(130)
signal.signal(signal.SIGINT, on_sigint)
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-abort"}), flush=True)
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "working"}]}}), flush=True)
time.sleep(30)
""",
            )
            env = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "QODERCLI_BIN": str(fake),
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(tmp / "runs"),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }
            with mock.patch.dict(os.environ, env):
                os.environ.pop("LIGONG_WORKER", None)
                rec = await _prepare_task_record(
                    "Idle abort", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
                )
                await _execute_task(
                    rec,
                    reasoning_effort="auto",
                    permission_mode="bypass_permissions",
                    resume_session_id=None,
                    append_system_prompt=None,
                    timeout_seconds=30,
                    idle_timeout_seconds=0.35,
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec.status, "timeout")
                self.assertEqual(rec.timeout_reason, "idle_timeout")
                self.assertIn("idle_timeout", rec.error or "")
                self.assertNotIn("Operation aborted", rec.error or "")
                self.assertNotIn("finished (", rec.last_activity)


class TestMutatingShellCommandDetection(unittest.TestCase):
    def test_mutating_commands_return_true(self) -> None:
        mutating = [
            "cat > foo.sh <<'PY'\n#!/bin/sh\necho hi\nPY",
            "echo x >> file",
            "> out.txt",
            "tee file",
            "tee -a file",
            "sed -i 's/a/b/' file",
            "sed --in-place 's/a/b/' file",
            "sed -i.bak 's/a/b/' file",
            "perl -pi -e 's/a/b/' file",
            "patch -p1 < change.diff",
            (
                "python3 - <<'PY'\n"
                "from pathlib import Path\n"
                f"Path('/tmp/{'x' * 70}/out.txt').write_text('hello')\n"
                "PY"
            ),
            "python3 -c 'from pathlib import Path; Path(\"o\").write_bytes(b\"x\")'",
            "python3 -c 'open(\"out.txt\", \"w\").write(\"x\")'",
            "python3 -c 'open(path, \"w\").write(\"x\")'",
            "python3 -c 'p.open(\"a\")'",
            "python3 -c 'open(path, mode=\"a+\")'",
            "node -e 'require(\"fs\").writeFileSync(\"x\", \"y\")'",
            "node -e 'fs.appendFileSync(\"x\", \"y\")'",
            "git -C /tmp/repo commit -m msg",
            "git -C /tmp/repo add .",
            "git apply change.patch",
            "git -C /tmp/repo checkout -b feature",
            "git -C /tmp/repo switch -C feature",
            "git -C /tmp/repo stash pop",
            "git stash apply",
            "cp -a src dst",
            "mv old new",
            "rm -rf build",
            "mkdir -p dir/sub",
            "touch marker",
            "install -m 644 src dst",
            "echo ok && cd /tmp && cp a b",
        ]
        for command in mutating:
            with self.subTest(command=command):
                self.assertTrue(is_mutating_shell_command(command))

    def test_read_only_commands_return_false(self) -> None:
        read_only = [
            "",
            "   ",
            "ls -la",
            "grep foo bar 2>/dev/null",
            "cat README.md",
            "sed -n '1,50p' a.py",
            "find . -name '*.py'",
            "head -20 file",
            "tail -20 file",
            "git status",
            "git diff",
            "git -C /tmp/repo diff",
            "git -C /tmp/repo status",
            "git log -5",
            "git checkout main",
            "git stash list",
            "echo hi",
            "pytest -q",
            "python3 -c 'print(1 >= 0)'",
            "python3 -c 'print(a > b)'",
            "grep '<div>' index.html",
            "echo 1 >= 0",
            "echo a -> b",
            "echo foo >/dev/null",
            "cmd >/dev/null 2>&1",
            "cmd 2>&1",
            "tee /dev/null",
            "perl -pe 's/a/b/' file",
            "echo a >= b && echo c => d",
        ]
        for command in read_only:
            with self.subTest(command=command):
                self.assertFalse(is_mutating_shell_command(command))


class TestShellWriteDetectionIngestion(unittest.TestCase):
    def test_qoder_multiline_bash_heredoc_write_beyond_60_chars_counts(self) -> None:
        rec = TaskRecord("q-mut", "p", "/tmp", "/tmp", backend="qoder")
        cmd = (
            "python3 - <<'PY'\n"
            "from pathlib import Path\n"
            f"Path('/tmp/{'long_directory_name_' * 4}/result.txt').write_text('done')\n"
            "PY"
        )
        self.assertGreater(len(cmd), 60)
        event = json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Bash", "input": {"command": cmd}}
                    ]
                },
            }
        )
        _ingest_stream_line(rec, event)
        self.assertEqual(rec.write_tool_calls, 1)

    def test_qoder_read_only_bash_does_not_count(self) -> None:
        rec = TaskRecord("q-ro", "p", "/tmp", "/tmp", backend="qoder")
        event = json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "git status"},
                        }
                    ]
                },
            }
        )
        _ingest_stream_line(rec, event)
        self.assertEqual(rec.write_tool_calls, 0)

    def test_codex_command_execution_counts_mutating_commands_only(self) -> None:
        rec = TaskRecord("c-mut", "p", "/tmp", "/tmp", backend="codex")
        read_only = json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "git status"},
            }
        )
        mutating = json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": (
                        "python3 - <<'PY'\n"
                        "from pathlib import Path\n"
                        f"Path('/tmp/{'x' * 70}/out.txt').write_text('x')\n"
                        "PY"
                    ),
                },
            }
        )
        file_change = json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "file_change",
                    "changes": [{"path": "a.py"}],
                },
            }
        )
        _ingest_stream_line(rec, read_only)
        self.assertEqual(rec.write_tool_calls, 0)
        _ingest_stream_line(rec, mutating)
        self.assertEqual(rec.write_tool_calls, 1)
        _ingest_stream_line(rec, read_only)
        self.assertEqual(rec.write_tool_calls, 1)
        _ingest_stream_line(rec, file_change)
        self.assertEqual(rec.write_tool_calls, 2)


class TestNoEditSpinShellMutationIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_mutating_bash_in_external_dir_not_killed_but_read_only_spin_is(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            work_dir = tmp / "clean-work"
            work_dir.mkdir()
            external_dir = tmp / "external"
            external_dir.mkdir()
            fake_edit = _write_fake_qoder(
                tmp,
                "fake_external_edit.py",
                f"""
import json, sys, time
print(json.dumps({{"type": "system", "subtype": "init", "session_id": "sess-ext"}}), flush=True)
for i in range(1, 5):
    cmd = "python3 - <<'PY'\\nfrom pathlib import Path\\nPath('{external_dir}/out.txt').write_text('x')\\nPY"
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": "Bash", "input": {{"command": cmd}}}}]}}}}), flush=True)
    print(json.dumps({{"type": "user", "message": {{"content": [{{"type": "tool_result", "content": "ok"}}]}}}}), flush=True)
    time.sleep(0.02)
print(json.dumps({{"type": "result", "subtype": "success", "result": "updated externally", "num_turns": 4}}), flush=True)
""",
            )
            env = {
                "LIGONG_DEFAULT_BACKEND": "qoder",
                "QODERCLI_BIN": str(fake_edit),
                "CODEX_BIN": "/nonexistent/codex",
                "LIGONG_RUNS_DIR": str(tmp / "runs"),
                "LIGONG_STATS_FILE": str(tmp / "stats.jsonl"),
            }
            with mock.patch.dict(os.environ, env):
                os.environ.pop("LIGONG_WORKER", None)
                rec = await _prepare_task_record(
                    "Edit external dir", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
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
                    no_edit_turns=3,
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec.status, "completed")
                self.assertEqual(rec.result, "updated externally")
                self.assertGreaterEqual(rec.write_tool_calls, 1)

            fake_ro = _write_fake_qoder(
                tmp,
                "fake_ro_spin.py",
                """
import json, signal, sys, time
signal.signal(signal.SIGINT, lambda s, f: sys.exit(0))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "sess-ro"}), flush=True)
for i in range(1, 30):
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "git status"}}]}}), flush=True)
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}), flush=True)
    time.sleep(0.1)
time.sleep(10)
""",
            )
            with mock.patch.dict(os.environ, {**env, "QODERCLI_BIN": str(fake_ro)}):
                os.environ.pop("LIGONG_WORKER", None)
                rec2 = await _prepare_task_record(
                    "Read-only spin", str(work_dir), use_worktree=False, worktree_name=None, model="Auto"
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
                    grace_sigint_seconds=1.0,
                    grace_sigterm_seconds=0.5,
                )
                self.assertEqual(rec2.status, "timeout")
                self.assertEqual(rec2.timeout_reason, "no_edit_spin")
                self.assertEqual(rec2.write_tool_calls, 0)
