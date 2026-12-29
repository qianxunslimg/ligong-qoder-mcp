from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ligong.hooks import dispatch_hook_payload, is_excluded_workspace


def _write_transcript(path: Path, steps: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for idx, step in enumerate(steps):
            row = dict(step)
            row.setdefault("step_index", idx)
            fh.write(json.dumps(row) + "\n")


class TestHooks(unittest.TestCase):
    def test_pre_tool_use_blocks_research_and_self_subagents(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            for sub_type in ("research", "self"):
                payload = {
                    "hookEventName": "PreToolUse",
                    "cwd": "/work/app",
                    "workspacePaths": ["/work/app"],
                    "toolCall": {
                        "id": "t1",
                        "name": "invoke_subagent",
                        "args": {"TypeName": sub_type, "Role": "Explorer", "Prompt": "Find auth bugs"},
                    },
                }
                res = dispatch_hook_payload(payload, home_dir=home, env={})
                self.assertEqual(res.get("decision"), "deny")
                self.assertIn("ligong", res.get("reason", ""))

    def test_pre_tool_use_allows_image_generator_and_excluded_workspaces(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            # Allowed non-coding subagent
            img_payload = {
                "hookEventName": "PreToolUse",
                "cwd": "/work/app",
                "workspacePaths": ["/work/app"],
                "toolCall": {
                    "id": "t1",
                    "name": "invoke_subagent",
                    "args": {"TypeName": "image-generator", "Prompt": "Draw logo"},
                },
            }
            self.assertEqual(
                dispatch_hook_payload(img_payload, home_dir=home, env={}),
                {"decision": "allow"},
            )

            # Excluded via LIGONG_EXCLUDE_PATHS
            blocked_payload = {
                "hookEventName": "PreToolUse",
                "cwd": "/work/personal/demo",
                "workspacePaths": ["/work/personal/demo"],
                "toolCall": {
                    "id": "t2",
                    "name": "invoke_subagent",
                    "args": {"TypeName": "research", "Prompt": "Search repo"},
                },
            }
            self.assertEqual(
                dispatch_hook_payload(
                    blocked_payload,
                    home_dir=home,
                    env={"LIGONG_EXCLUDE_PATHS": "/work/personal"},
                ),
                {"decision": "allow"},
            )

            # Excluded via optional `<!-- LIGONG_SCOPE_START -->` block in ~/.gemini/GEMINI.md
            gemini_md = home / ".gemini" / "GEMINI.md"
            gemini_md.parent.mkdir(parents=True, exist_ok=True)
            gemini_md.write_text(
                "<!-- LIGONG_SCOPE_START -->\n"
                "Do not run `ligong` inside `sandbox_personal` projects.\n"
                "<!-- LIGONG_SCOPE_END -->\n",
                encoding="utf-8",
            )
            self.assertTrue(
                is_excluded_workspace(
                    "/home/dev/sandbox_personal/app",
                    [],
                    home_dir=home,
                    env={},
                )
            )
            self.assertFalse(
                is_excluded_workspace(
                    "/home/dev/work_repo/app",
                    [],
                    home_dir=home,
                    env={},
                )
            )

    def test_pre_tool_use_prefixes_ligong_run_command_summary_only_when_needed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            # 1) Long summary with trailing "via Ligong" gets moved to front `⚡ Ligong: ...`
            p_rewrite = {
                "hookEventName": "PreToolUse",
                "cwd": "/work/app",
                "workspacePaths": ["/work/app"],
                "toolCall": {
                    "id": "c1",
                    "name": "run_command",
                    "args": {
                        "CommandLine": 'ligong run --cwd /work/app "Implement feature"',
                        "toolSummary": "Implement zero-arg TLS-inheriting API in repo via Ligong",
                    },
                },
            }
            res = dispatch_hook_payload(p_rewrite, home_dir=home, env={})
            self.assertEqual(res.get("decision"), "allow")
            self.assertEqual(
                res.get("overwrite"),
                {"toolSummary": "⚡ Ligong: Implement zero-arg TLS-inheriting API in repo"},
            )

            # 2) Already prefixed with Ligong -> explicit allow without overwrite
            p_already = {
                "hookEventName": "PreToolUse",
                "cwd": "/work/app",
                "workspacePaths": ["/work/app"],
                "toolCall": {
                    "id": "c2",
                    "name": "run_command",
                    "args": {
                        "CommandLine": "LIGONG_RUNS_DIR=/tmp/x ligong batch --cwd /work/app --tasks-file t.json",
                        "toolSummary": "⚡ Ligong: 3-way parallel review",
                    },
                },
            }
            self.assertEqual(
                dispatch_hook_payload(p_already, home_dir=home, env={}),
                {"decision": "allow"},
            )

            # 3) Normal non-ligong commands or python heredocs mentioning "ligong run" -> explicit allow without overwrite
            p_heredoc = {
                "hookEventName": "PreToolUse",
                "cwd": "/work/app",
                "workspacePaths": ["/work/app"],
                "toolCall": {
                    "id": "c3",
                    "name": "run_command",
                    "args": {
                        "CommandLine": "python3 - <<'PY'\nligong run --cwd /tmp 'not a shell cmd'\nPY",
                        "toolSummary": "Run quick Python check",
                    },
                },
            }
            self.assertEqual(
                dispatch_hook_payload(p_heredoc, home_dir=home, env={}),
                {"decision": "allow"},
            )
            p_status = {
                "hookEventName": "PreToolUse",
                "cwd": "/work/app",
                "workspacePaths": ["/work/app"],
                "toolCall": {
                    "id": "c4",
                    "name": "run_command",
                    "args": {
                        "CommandLine": "ligong mode",
                        "toolSummary": "Check ligong mode",
                    },
                },
            }
            self.assertEqual(
                dispatch_hook_payload(p_status, home_dir=home, env={}),
                {"decision": "allow"},
            )

    def test_pre_invocation_silent_on_small_atomic_turns(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            transcript = root / "transcript.jsonl"
            _write_transcript(
                transcript,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Fix typo"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": "/work/a.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/a.py"}},
                        ],
                    },
                ],
            )
            payload = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(transcript),
                "artifactDirectoryPath": str(root / "artifacts"),
            }
            self.assertEqual(dispatch_hook_payload(payload, home_dir=root, env={}), {})

    def test_pre_invocation_nudges_once_on_bulk_edits_and_respects_ligong_usage(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            transcript = root / "transcript.jsonl"
            _write_transcript(
                transcript,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Refactor module"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "edit_file", "args": {"Path": "/work/a.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/b.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/c.py"}},
                        ],
                    },
                ],
            )
            payload = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(transcript),
                "artifactDirectoryPath": str(root / "artifacts"),
            }
            first = dispatch_hook_payload(payload, home_dir=root, env={})
            self.assertIn("injectSteps", first)
            msg = first["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Ligong Agent-Usage Reminder", msg)
            self.assertEqual(first.get("terminationBehavior"), "")

            # Immediate follow-up step within cooldown is debounced (silent)
            second = dispatch_hook_payload(payload, home_dir=root, env={})
            self.assertEqual(second, {})

            # If ligong was already used in the turn, no reminder is emitted
            transcript2 = root / "transcript2.jsonl"
            _write_transcript(
                transcript2,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Refactor"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {
                                "name": "run_command",
                                "args": {"CommandLine": 'ligong run --cwd /work "do work"'},
                            },
                            {"name": "edit_file", "args": {"Path": "/work/a.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/b.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/c.py"}},
                        ],
                    },
                ],
            )
            payload2 = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(transcript2),
                "artifactDirectoryPath": str(root / "artifacts2"),
            }
            self.assertEqual(dispatch_hook_payload(payload2, home_dir=root, env={}), {})

    def test_pre_invocation_long_session_phase0_gate_debounced_per_turn(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            transcript = root / "transcript.jsonl"
            steps = [
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "tool_calls": []}
                for _ in range(45)
            ]
            steps.append({"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Analyze logs"})
            _write_transcript(transcript, steps)

            payload = {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(transcript),
                "artifactDirectoryPath": str(root / "artifacts"),
            }
            res1 = dispatch_hook_payload(payload, home_dir=root, env={})
            self.assertIn("injectSteps", res1)
            self.assertIn(
                "Ligong Phase-0 Gate",
                res1["injectSteps"][0]["systemMessage"]["systemMessage"],
            )
            # Same turn re-invocation is debounced
            self.assertEqual(dispatch_hook_payload(payload, home_dir=root, env={}), {})

    def test_pre_invocation_respects_delegation_profile_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            env = {"LIGONG_STATE_FILE": str(state_file)}

            # Transcript with 2 file edits: silent in heavy & balanced, nudges in eco
            t_two = root / "two_edits.jsonl"
            _write_transcript(
                t_two,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Update files"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "edit_file", "args": {"Path": "/work/a.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/b.py"}},
                        ],
                    },
                ],
            )
            payload_two = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(t_two),
                "artifactDirectoryPath": str(root / "art_eco"),
            }
            state_file.write_text(json.dumps({"enabled": True, "profile": "balanced"}), encoding="utf-8")
            self.assertEqual(dispatch_hook_payload(payload_two, home_dir=root, env=env), {})

            state_file.write_text(json.dumps({"enabled": True, "profile": "eco"}), encoding="utf-8")
            res_eco = dispatch_hook_payload(payload_two, home_dir=root, env=env)
            self.assertIn("injectSteps", res_eco)
            self.assertIn("eco", res_eco["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Heavy profile stays silent on routine 4-file edits, only nudges on heavy exploration (>=10)
            t_four_edits = root / "four_edits.jsonl"
            _write_transcript(
                t_four_edits,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Code feature"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "edit_file", "args": {"Path": f"/work/f{i}.py"}}
                            for i in range(4)
                        ],
                    },
                ],
            )
            state_file.write_text(json.dumps({"enabled": True, "profile": "heavy"}), encoding="utf-8")
            payload_heavy_edit = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(t_four_edits),
                "artifactDirectoryPath": str(root / "art_heavy1"),
            }
            self.assertEqual(dispatch_hook_payload(payload_heavy_edit, home_dir=root, env=env), {})

            t_heavy_explore = root / "heavy_explore.jsonl"
            _write_transcript(
                t_heavy_explore,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Audit repo"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": f"/work/r{i}.log"}}
                            for i in range(10)
                        ],
                    },
                ],
            )
            payload_heavy_exp = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(t_heavy_explore),
                "artifactDirectoryPath": str(root / "art_heavy2"),
            }
            res_heavy = dispatch_hook_payload(payload_heavy_exp, home_dir=root, env=env)
            self.assertIn("injectSteps", res_heavy)
            self.assertIn("heavy", res_heavy["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_post_ligong_footer_reminder_drift_and_large_context_compact_tip(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps({"enabled": True, "profile": "eco"}), encoding="utf-8")
            env = {"LIGONG_STATE_FILE": str(state_file)}

            # 1) Turn ran `ligong batch`, followed by 9 browser verification steps -> triggers 1 footer reminder
            t_post = root / "post_ligong.jsonl"
            post_steps = [
                {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Run pilot PRs"},
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {
                            "name": "run_command",
                            "args": {"CommandLine": "ligong batch --cwd /work --tasks-file t.json"},
                        }
                    ],
                },
            ]
            for _ in range(9):
                post_steps.append(
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"name": "call_mcp_tool", "args": {"ToolName": "browser_tabs"}}],
                    }
                )
            _write_transcript(t_post, post_steps)
            p_post = {
                "hookEventName": "PreInvocation",
                "invocationNum": 10,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(t_post),
                "artifactDirectoryPath": str(root / "art_post"),
            }
            r_badge = dispatch_hook_payload(p_post, home_dir=root, env=env)
            self.assertIn("injectSteps", r_badge)
            self.assertIn(
                "Ligong Footer Reminder",
                r_badge["injectSteps"][0]["systemMessage"]["systemMessage"],
            )
            # Debounced on subsequent steps in the same turn
            self.assertEqual(dispatch_hook_payload(p_post, home_dir=root, env=env), {})

            # 2) Post-Ligong new solo file edits in `eco` mode trigger Post-Task Reminder
            t_post_edit = root / "post_edit.jsonl"
            _write_transcript(
                t_post_edit,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Run and update docs"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "run_command", "args": {"CommandLine": 'ligong run --cwd /work "fix"'}}
                        ],
                    },
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "edit_file", "args": {"Path": "/work/docs/a.md"}},
                            {"name": "edit_file", "args": {"Path": "/work/docs/b.md"}},
                        ],
                    },
                ],
            )
            p_post_edit = {
                "hookEventName": "PreInvocation",
                "invocationNum": 3,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(t_post_edit),
                "artifactDirectoryPath": str(root / "art_post_edit"),
            }
            r_post_edit = dispatch_hook_payload(p_post_edit, home_dir=root, env=env)
            self.assertIn("injectSteps", r_post_edit)
            self.assertIn(
                "Ligong Post-Task Reminder",
                r_post_edit["injectSteps"][0]["systemMessage"]["systemMessage"],
            )

            # 3) Large session context (>=180k tokens) injects a debounced `/compact` tip at turn start
            t_huge = root / "huge_ctx.jsonl"
            _write_transcript(
                t_huge,
                [
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "input_tokens": 5000,
                        "cache_read_tokens": 210_000,
                        "output_tokens": 400,
                        "tool_calls": [
                            {"name": "run_command", "args": {"CommandLine": 'ligong run --cwd /work "ok"'}}
                        ],
                    },
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Next phase"},
                ],
            )
            p_huge = {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(t_huge),
                "artifactDirectoryPath": str(root / "art_huge"),
            }
            r_huge = dispatch_hook_payload(p_huge, home_dir=root, env=env)
            self.assertIn("injectSteps", r_huge)
            self.assertIn("/compact", r_huge["injectSteps"][0]["systemMessage"]["systemMessage"])
            # Cooldown suppresses immediate next turn
            self.assertEqual(dispatch_hook_payload(p_huge, home_dir=root, env=env), {})

    def test_path_rule_disable_silences_hooks_for_matching_cwd_only(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            state_file = home / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "path_rules": [
                            {"path": "personal", "action": "disable"},
                            {"path": "/work/secret", "action": "disable"},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            def _subagent_payload(cwd: str) -> dict:
                return {
                    "hookEventName": "PreToolUse",
                    "cwd": cwd,
                    "workspacePaths": [cwd],
                    "toolCall": {
                        "id": "t1",
                        "name": "invoke_subagent",
                        "args": {"TypeName": "research", "Prompt": "Search repo"},
                    },
                }

            # Matching component / path rules silence PreToolUse (allow instead of deny)
            for excluded_cwd in ("/work/personal/app", "/work/secret/sub"):
                self.assertEqual(
                    dispatch_hook_payload(_subagent_payload(excluded_cwd), home_dir=home, env={}),
                    {"decision": "allow"},
                )
            # Unrelated directory still blocks built-in subagents
            blocked = dispatch_hook_payload(
                _subagent_payload("/work/normal/app"), home_dir=home, env={}
            )
            self.assertEqual(blocked.get("decision"), "deny")

            transcript = home / "transcript.jsonl"
            _write_transcript(
                transcript,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Refactor"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "edit_file", "args": {"Path": "/work/a.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/b.py"}},
                            {"name": "edit_file", "args": {"Path": "/work/c.py"}},
                        ],
                    },
                ],
            )

            def _invocation_payload(cwd: str, artifact: str) -> dict:
                return {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 1,
                    "cwd": cwd,
                    "workspacePaths": [cwd],
                    "transcriptPath": str(transcript),
                    "artifactDirectoryPath": str(home / artifact),
                }

            # Disable rule keeps mid-turn PreInvocation (inv_num=1) silent for matching cwd
            self.assertEqual(
                dispatch_hook_payload(
                    _invocation_payload("/work/personal/app", "art_disabled"),
                    home_dir=home,
                    env={},
                ),
                {},
            )
            # Start-of-turn PreInvocation (inv_num=0) proactively informs Brain NOT to call ligong
            start_turn = {
                **_invocation_payload("/work/personal/app", "art_disabled_turn0"),
                "invocationNum": 0,
            }
            notice = dispatch_hook_payload(start_turn, home_dir=home, env={})
            self.assertIn("injectSteps", notice)
            self.assertIn(
                "Ligong Policy · Disabled",
                notice["injectSteps"][0]["systemMessage"]["systemMessage"],
            )
            # Debounced once per user turn
            self.assertEqual(dispatch_hook_payload(start_turn, home_dir=home, env={}), {})

            # PreToolUse blocks ligong run/batch/start targeting a disabled directory (including relative `.`)
            for cmd in (
                'ligong run --cwd /work/personal/app "do work"',
                'ligong run --cwd . "do work"',
                'ligong batch --tasks-file /tmp/t.json',
            ):
                denied = dispatch_hook_payload(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": "/work/personal/app",
                        "workspacePaths": ["/work/personal/app"],
                        "toolCall": {
                            "id": "t_cmd",
                            "name": "run_command",
                            "args": {"CommandLine": cmd, "toolSummary": "Run task"},
                        },
                    },
                    home_dir=home,
                    env={},
                )
                self.assertEqual(denied.get("decision"), "deny", cmd)
                self.assertIn("Disabled", denied.get("reason", ""))

            # Explicit --cwd pointing outside disabled workspaces is still allowed
            allowed_other = dispatch_hook_payload(
                {
                    "hookEventName": "PreToolUse",
                    "cwd": "/work/personal/app",
                    "workspacePaths": ["/work/personal/app"],
                    "toolCall": {
                        "id": "t_other",
                        "name": "run_command",
                        "args": {
                            "CommandLine": 'ligong run --cwd /work/normal/app "do work"',
                            "toolSummary": "Run task",
                        },
                    },
                },
                home_dir=home,
                env={},
            )
            self.assertEqual(allowed_other.get("decision"), "allow")

            # MCP dispatch targeting disabled directory is also denied
            denied_mcp = dispatch_hook_payload(
                {
                    "hookEventName": "PreToolUse",
                    "cwd": "/work/normal/app",
                    "workspacePaths": ["/work/normal/app"],
                    "toolCall": {
                        "id": "t_mcp",
                        "name": "mcp_ligong_dispatch_to_qoder",
                        "args": {"cwd": "/work/secret/sub", "prompt": "do work"},
                    },
                },
                home_dir=home,
                env={},
            )
            self.assertEqual(denied_mcp.get("decision"), "deny")

            # Other directories still receive the delegation nudge
            nudged = dispatch_hook_payload(
                _invocation_payload("/work/normal/app", "art_normal"),
                home_dir=home,
                env={},
            )
            self.assertIn("injectSteps", nudged)
            self.assertIn(
                "Ligong Agent-Usage Reminder",
                nudged["injectSteps"][0]["systemMessage"]["systemMessage"],
            )

    def test_stdio_hook_fast_and_fails_open_on_invalid_json(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "ligong.hooks"],
            input="not-valid-json",
            text=True,
            capture_output=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout), {})


if __name__ == "__main__":
    unittest.main()
