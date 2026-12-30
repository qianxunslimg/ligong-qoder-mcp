from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from ligong.config import (
    SESSION_MUTE_TTL_SECONDS,
    is_session_disabled,
    read_disabled_sessions,
    resolve_current_session_id,
    set_session_disabled,
)
from ligong.hooks import (
    _read_recent_turn_stats,
    dispatch_hook_payload,
    is_excluded_workspace,
)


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

            # Transcript with 2 file edits: below threshold in every profile (eco T=3)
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
                "artifactDirectoryPath": str(root / "art_two"),
            }
            for profile in ("heavy", "balanced", "eco"):
                state_file.write_text(
                    json.dumps({"enabled": True, "profile": profile}), encoding="utf-8"
                )
                self.assertEqual(dispatch_hook_payload(payload_two, home_dir=root, env=env), {})

            # Transcript with 3 file edits: nudges in eco (and balanced, T=3), silent in heavy
            t_three = root / "three_edits.jsonl"
            _write_transcript(
                t_three,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Update files"},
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
            payload_three = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "cwd": "/work",
                "workspacePaths": ["/work"],
                "transcriptPath": str(t_three),
                "artifactDirectoryPath": str(root / "art_eco"),
            }
            state_file.write_text(json.dumps({"enabled": True, "profile": "heavy"}), encoding="utf-8")
            self.assertEqual(dispatch_hook_payload(payload_three, home_dir=root, env=env), {})

            state_file.write_text(json.dumps({"enabled": True, "profile": "balanced"}), encoding="utf-8")
            payload_three_balanced = dict(payload_three, artifactDirectoryPath=str(root / "art_bal"))
            res_balanced = dispatch_hook_payload(payload_three_balanced, home_dir=root, env=env)
            self.assertIn("injectSteps", res_balanced)

            state_file.write_text(json.dumps({"enabled": True, "profile": "eco"}), encoding="utf-8")
            res_eco = dispatch_hook_payload(payload_three, home_dir=root, env=env)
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

            # 2) Post-Ligong new solo file edits in `eco` mode trigger Post-Task Reminder (>=3 edits)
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
                            {"name": "edit_file", "args": {"Path": "/work/docs/c.md"}},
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

    def test_pre_invocation_phase0_refresh_cooldown(self) -> None:
        from ligong.hooks import PHASE0_REFRESH_COOLDOWN_STEPS

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps({"enabled": True, "profile": "balanced"}), encoding="utf-8")
            env = {"LIGONG_STATE_FILE": str(state_file)}

            def _turn_transcript(name: str, model_steps: int) -> Path:
                t = root / f"{name}.jsonl"
                steps = [
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "tool_calls": []}
                    for _ in range(model_steps)
                ]
                steps.append({"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Continue"})
                _write_transcript(t, steps)
                return t

            def _payload(t: Path, artifact: str) -> dict:
                return {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(t),
                    "artifactDirectoryPath": str(root / artifact),
                }

            artifact = "art_phase0"
            # Turn 1: 46 total steps >= 40 -> fires and records last_phase0_step = 46
            t1 = _turn_transcript("t1", 45)
            r1 = dispatch_hook_payload(_payload(t1, artifact), home_dir=root, env=env)
            self.assertIn("Ligong Phase-0 Gate", r1["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Turn 2: 50 total steps, only 4 steps elapsed (< 40) -> silent (no per-turn spam)
            t2 = _turn_transcript("t2", 49)
            self.assertEqual(dispatch_hook_payload(_payload(t2, artifact), home_dir=root, env=env), {})

            # Turn 3: 46 + 40 = 86 total steps -> fires again once cooldown has elapsed
            self.assertGreaterEqual(PHASE0_REFRESH_COOLDOWN_STEPS, 40)
            t3 = _turn_transcript("t3", 85)
            r3 = dispatch_hook_payload(_payload(t3, artifact), home_dir=root, env=env)
            self.assertIn("Ligong Phase-0 Gate", r3["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_pre_invocation_explore_thresholds_per_profile(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            env = {"LIGONG_STATE_FILE": str(state_file)}

            def _transcript(name: str, read_count: int) -> Path:
                t = root / f"{name}.jsonl"
                _write_transcript(
                    t,
                    [
                        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Explore repo"},
                        {
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "read_file", "args": {"Path": f"/work/r{i}.py"}}
                                for i in range(read_count)
                            ],
                        },
                    ],
                )
                return t

            def _payload(t: Path, artifact: str) -> dict:
                return {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 1,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(t),
                    "artifactDirectoryPath": str(root / artifact),
                }

            # eco: 5 read-only steps silent, 6 fires
            state_file.write_text(json.dumps({"enabled": True, "profile": "eco"}), encoding="utf-8")
            self.assertEqual(
                dispatch_hook_payload(_payload(_transcript("eco5", 5), "art_eco5"), home_dir=root, env=env),
                {},
            )
            r_eco6 = dispatch_hook_payload(
                _payload(_transcript("eco6", 6), "art_eco6"), home_dir=root, env=env
            )
            msg_eco6 = r_eco6["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Ligong Agent-Usage Reminder · eco", msg_eco6)
            self.assertNotIn("STOP solo local work", msg_eco6)
            self.assertIn("blind handoffs", msg_eco6)

            # balanced: 7 read-only steps silent, 8 fires
            state_file.write_text(json.dumps({"enabled": True, "profile": "balanced"}), encoding="utf-8")
            self.assertEqual(
                dispatch_hook_payload(_payload(_transcript("bal7", 7), "art_bal7"), home_dir=root, env=env),
                {},
            )
            r_bal8 = dispatch_hook_payload(
                _payload(_transcript("bal8", 8), "art_bal8"), home_dir=root, env=env
            )
            self.assertIn(
                "Ligong Agent-Usage Reminder · balanced",
                r_bal8["injectSteps"][0]["systemMessage"]["systemMessage"],
            )

    def test_post_ligong_acceptance_review_grace_window(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps({"enabled": True, "profile": "eco"}), encoding="utf-8")
            env = {"LIGONG_STATE_FILE": str(state_file)}

            def _transcript(name: str, followups: list[dict]) -> Path:
                t = root / f"{name}.jsonl"
                _write_transcript(
                    t,
                    [
                        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Run and review"},
                        {
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": 'ligong run --cwd /work "fix"'}}
                            ],
                        },
                        *followups,
                    ],
                )
                return t

            def _payload(t: Path, artifact: str) -> dict:
                return {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 3,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(t),
                    "artifactDirectoryPath": str(root / artifact),
                }

            def _edit_step(count: int) -> dict:
                return {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "edit_file", "args": {"Path": f"/work/docs/{i}.md"}}
                        for i in range(count)
                    ],
                }

            def _read_step(count: int) -> dict:
                return {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": f"/work/f{i}.py"}} for i in range(count)
                    ],
                }

            # eco post-Ligong: 2 tiny edits do not fire; 3 fire
            self.assertEqual(
                dispatch_hook_payload(
                    _payload(_transcript("grace_edit2", [_edit_step(2)]), "art_ge2"),
                    home_dir=root,
                    env=env,
                ),
                {},
            )
            r_edit3 = dispatch_hook_payload(
                _payload(_transcript("grace_edit3", [_edit_step(3)]), "art_ge3"), home_dir=root, env=env
            )
            self.assertIn(
                "Ligong Post-Task Reminder",
                r_edit3["injectSteps"][0]["systemMessage"]["systemMessage"],
            )

            # eco explore_limit=6 -> grace allows 7 reads; 8 fire
            self.assertEqual(
                dispatch_hook_payload(
                    _payload(_transcript("grace_read7", [_read_step(7)]), "art_gr7"),
                    home_dir=root,
                    env=env,
                ),
                {},
            )
            r_read8 = dispatch_hook_payload(
                _payload(_transcript("grace_read8", [_read_step(8)]), "art_gr8"), home_dir=root, env=env
            )
            self.assertIn(
                "Ligong Post-Task Reminder",
                r_read8["injectSteps"][0]["systemMessage"]["systemMessage"],
            )

    def test_tiered_context_rot_alert(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps({"enabled": True, "profile": "balanced"}), encoding="utf-8")
            env = {"LIGONG_STATE_FILE": str(state_file)}

            def _context_tip(name: str, cache_tokens: int) -> str:
                t = root / f"{name}.jsonl"
                _write_transcript(
                    t,
                    [
                        {
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "input_tokens": 5000,
                            "cache_read_tokens": cache_tokens,
                            "output_tokens": 400,
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": 'ligong run --cwd /work "ok"'}}
                            ],
                        },
                        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Next phase"},
                    ],
                )
                payload = {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(t),
                    "artifactDirectoryPath": str(root / f"art_{name}"),
                }
                res = dispatch_hook_payload(payload, home_dir=root, env=env)
                return res["injectSteps"][0]["systemMessage"]["systemMessage"]

            # 190k (input 5k + cache 185k) -> Context Quota Tip, not severe alert
            msg_190 = _context_tip("ctx190", 185_000)
            self.assertIn("Context Quota Tip", msg_190)
            self.assertNotIn("Context Rot Alert", msg_190)

            # 260k -> severe Context Rot Alert
            msg_260 = _context_tip("ctx260", 255_000)
            self.assertIn("Context Rot Alert", msg_260)
            self.assertIn("~260k", msg_260)

    def test_eco_reminder_splits_firm_edit_stop_from_calm_read_nudge(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps({"enabled": True, "profile": "eco"}), encoding="utf-8")
            env = {"LIGONG_STATE_FILE": str(state_file)}

            def _edit_transcript(name: str, count: int) -> Path:
                t = root / f"{name}.jsonl"
                _write_transcript(
                    t,
                    [
                        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Fix scripts"},
                        {
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "edit_file", "args": {"Path": f"/work/{i}.py"}}
                                for i in range(count)
                            ],
                        },
                    ],
                )
                return t

            # 2 tiny edits stay silent in eco mode (T=3 threshold)
            res_edit2 = dispatch_hook_payload(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 2,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(_edit_transcript("eco_edit2", 2)),
                    "artifactDirectoryPath": str(root / "art_edit2"),
                },
                home_dir=root,
                env=env,
            )
            self.assertEqual(res_edit2, {})

            res_edit = dispatch_hook_payload(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 2,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(_edit_transcript("eco_edit3", 3)),
                    "artifactDirectoryPath": str(root / "art_edit"),
                },
                home_dir=root,
                env=env,
            )
            msg_edit = res_edit["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("If only a tiny final tweak remains you can finish it", msg_edit)
            self.assertIn("package remaining code, script, test, or doc edits", msg_edit)
            self.assertNotIn("STOP solo file editing", msg_edit)
            self.assertNotIn("Reading a few key files", msg_edit)

            t_read = root / "eco_read.jsonl"
            _write_transcript(
                t_read,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Check repo"},
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": f"/work/f{i}.py"}}
                            for i in range(6)
                        ],
                    },
                ],
            )
            res_read = dispatch_hook_payload(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 2,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(t_read),
                    "artifactDirectoryPath": str(root / "art_read"),
                },
                home_dir=root,
                env=env,
            )
            msg_read = res_read["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("avoid blind handoffs", msg_read)
            self.assertNotIn("STOP solo file editing", msg_read)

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

    def test_ligong_usage_stats_only_count_delegation_invocations(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)

            def _stats(name: str, tool_call: dict) -> dict:
                t = root / f"{name}.jsonl"
                _write_transcript(
                    t,
                    [
                        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Check"},
                        {"source": "MODEL", "type": "PLANNER_RESPONSE", "tool_calls": [tool_call]},
                    ],
                )
                return _read_recent_turn_stats(t)

            non_delegation_cmds = [
                "ligong status",
                "ligong clean q-123 --force",
                "ligong merge",
                "ligong review",
                "ligong rules list",
                "ligong session status",
                "cd /work/ligong-qoder-mcp && git status",
            ]
            for idx, cmd in enumerate(non_delegation_cmds):
                stats = _stats(
                    f"non_delegation_{idx}",
                    {"name": "run_command", "args": {"CommandLine": cmd}},
                )
                self.assertFalse(stats["ligong_used_in_turn"], cmd)
                self.assertFalse(stats["ligong_used_recently"], cmd)

            # Pure ligong admin commands must not inflate explore_calls either
            for idx, cmd in enumerate(non_delegation_cmds[:6]):
                stats = _stats(
                    f"admin_explore_{idx}",
                    {"name": "run_command", "args": {"CommandLine": cmd}},
                )
                self.assertEqual(stats["explore_calls"], 0, cmd)

            delegation_cmds = [
                'ligong run --cwd /work "do work"',
                "ligong batch --cwd /work --tasks-file t.json",
                'ligong start --cwd /work "do work"',
                "ligong wait task-123",
            ]
            for idx, cmd in enumerate(delegation_cmds):
                stats = _stats(
                    f"delegation_{idx}",
                    {"name": "run_command", "args": {"CommandLine": cmd}},
                )
                self.assertTrue(stats["ligong_used_in_turn"], cmd)
                self.assertTrue(stats["ligong_used_recently"], cmd)
                self.assertEqual(stats["explore_calls"], 0, cmd)

            # MCP delegation tools (direct name or call_mcp_tool wrapper) count as ligong usage
            for idx, (name, args) in enumerate(
                [
                    ("mcp_ligong_dispatch_to_qoder", {"cwd": "/work", "prompt": "x"}),
                    (
                        "call_mcp_tool",
                        {"ToolName": "wait_qoder_task", "TaskId": "task-123"},
                    ),
                ]
            ):
                stats = _stats(
                    f"mcp_delegation_{idx}",
                    {"name": name, "args": args},
                )
                self.assertTrue(stats["ligong_used_in_turn"])
                self.assertTrue(stats["ligong_used_recently"])

    def test_session_config_ttl_and_env_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            env = {"LIGONG_STATE_FILE": str(home / "state.json")}

            # Env precedence + explicit override + safe ID validation
            self.assertEqual(
                resolve_current_session_id(
                    env={
                        "ANTIGRAVITY_CONVERSATION_ID": "  conv-antigravity  ",
                        "CLAUDE_SESSION_ID": "conv-claude",
                    }
                ),
                "conv-antigravity",
            )
            self.assertEqual(
                resolve_current_session_id(
                    "conv-explicit",
                    env={"ANTIGRAVITY_CONVERSATION_ID": "conv-antigravity"},
                ),
                "conv-explicit",
            )
            self.assertEqual(
                resolve_current_session_id(env={"LIGONG_SESSION_ID": "conv-lg"}),
                "conv-lg",
            )
            self.assertEqual(
                resolve_current_session_id(env={"ANTIGRAVITY_CONVERSATION_ID": "bad id!"}),
                "",
            )
            self.assertEqual(resolve_current_session_id("", env={}), "")

            # Preserve unrelated state keys while muting / unmuting
            state_file = home / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "profile": "eco",
                        "default_model": "X",
                        "path_rules": [{"path": "personal", "action": "disable"}],
                        "disabled_sessions": {
                            "conv-expired": time.time() - SESSION_MUTE_TTL_SECONDS - 60,
                            "bad id!": time.time(),
                            "conv-valid": time.time(),
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(read_disabled_sessions(home_dir=home, env=env), {
                "conv-valid": read_disabled_sessions(home_dir=home, env=env)["conv-valid"]
            })
            self.assertTrue(is_session_disabled("conv-valid", home_dir=home, env=env))
            self.assertFalse(is_session_disabled("conv-expired", home_dir=home, env=env))
            self.assertFalse(is_session_disabled("", home_dir=home, env=env))

            res = set_session_disabled("conv-muted", True, home_dir=home, env=env)
            self.assertEqual(res["session_enabled"], False)
            self.assertEqual(res["disabled_sessions"], ["conv-muted", "conv-valid"])
            stored = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(stored["enabled"], True)
            self.assertEqual(stored["profile"], "eco")
            self.assertEqual(stored["default_model"], "X")
            self.assertEqual(stored["path_rules"], [{"path": "personal", "action": "disable"}])
            self.assertEqual(set(stored["disabled_sessions"]), {"conv-muted", "conv-valid"})

            res_clear = set_session_disabled(None, False, clear_all=True, home_dir=home, env=env)
            self.assertEqual(res_clear["disabled_sessions"], [])
            self.assertEqual(read_disabled_sessions(home_dir=home, env=env), {})
            stored_after = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(stored_after["default_model"], "X")
            self.assertEqual(stored_after["path_rules"], [{"path": "personal", "action": "disable"}])

    def test_session_mute_pre_tool_use_policy(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            state_file = home / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "disabled_sessions": {"conv-muted": time.time()},
                    }
                ),
                encoding="utf-8",
            )

            def _payload(tool_name: str, args: dict, conv_id: str) -> dict:
                return {
                    "hookEventName": "PreToolUse",
                    "conversationId": conv_id,
                    "cwd": "/work/app",
                    "workspacePaths": ["/work/app"],
                    "toolCall": {"id": "t1", "name": tool_name, "args": args},
                }

            # Muted session blocks ligong run/batch and MCP dispatch
            for cmd in (
                'ligong run --cwd /work/app "do work"',
                "ligong batch --cwd /work/app --tasks-file t.json",
                "ligong start --cwd /work/app \"do work\"",
                'ligong session status && ligong run --cwd /work/app "do work"',
            ):
                denied = dispatch_hook_payload(
                    _payload("run_command", {"CommandLine": cmd}, "conv-muted"),
                    home_dir=home,
                    env={},
                )
                self.assertEqual(denied.get("decision"), "deny", cmd)
                self.assertIn("Session Off", denied.get("reason", ""))

            denied_mcp = dispatch_hook_payload(
                _payload(
                    "mcp_ligong_dispatch_to_qoder",
                    {"cwd": "/work/app", "prompt": "x"},
                    "conv-muted",
                ),
                home_dir=home,
                env={},
            )
            self.assertEqual(denied_mcp.get("decision"), "deny")
            self.assertIn("Session Off", denied_mcp.get("reason", ""))

            # `ligong session on` is always allowed so the session can unmute itself
            for cmd in (
                "ligong session on",
                "ligong session off",
                "ligong session status",
                "ligong session list",
                "uv run ligong session on --id conv-muted",
            ):
                allowed = dispatch_hook_payload(
                    _payload("run_command", {"CommandLine": cmd}, "conv-muted"),
                    home_dir=home,
                    env={},
                )
                self.assertEqual(allowed.get("decision"), "allow", cmd)

            # Muted session must NOT block built-in subagents or normal tools
            sub = dispatch_hook_payload(
                _payload(
                    "invoke_subagent",
                    {"TypeName": "research", "Prompt": "Find bugs"},
                    "conv-muted",
                ),
                home_dir=home,
                env={},
            )
            self.assertEqual(sub, {"decision": "allow"})
            normal = dispatch_hook_payload(
                _payload("run_command", {"CommandLine": "ls -la"}, "conv-muted"),
                home_dir=home,
                env={},
            )
            self.assertEqual(normal.get("decision"), "allow")

            # Other conversation sessions remain unaffected
            other_insert = dispatch_hook_payload(
                _payload(
                    "run_command",
                    {
                        "CommandLine": 'ligong run --cwd /work/app "do work"',
                        "toolSummary": "Run task",
                    },
                    "conv-other",
                ),
                home_dir=home,
                env={},
            )
            self.assertEqual(other_insert.get("decision"), "allow")
            other_sub = dispatch_hook_payload(
                _payload(
                    "invoke_subagent",
                    {"TypeName": "research", "Prompt": "Find bugs"},
                    "conv-other",
                ),
                home_dir=home,
                env={},
            )
            self.assertEqual(other_sub.get("decision"), "deny")

            # Env-based session ID resolution also applies in hooks
            env_muted = dispatch_hook_payload(
                {
                    "hookEventName": "PreToolUse",
                    "cwd": "/work/app",
                    "workspacePaths": ["/work/app"],
                    "toolCall": {
                        "id": "t_env",
                        "name": "run_command",
                        "args": {"CommandLine": 'ligong run --cwd /work/app "x"'},
                    },
                },
                home_dir=home,
                env={"ANTIGRAVITY_CONVERSATION_ID": "conv-muted"},
            )
            self.assertEqual(env_muted.get("decision"), "deny")

    def test_session_mute_pre_invocation_notice_and_silences_nudges(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / ".config" / "ligong" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "profile": "eco",
                        "disabled_sessions": {"conv-muted": time.time()},
                    }
                ),
                encoding="utf-8",
            )
            env = {"LIGONG_STATE_FILE": str(state_file)}
            transcript = root / "transcript.jsonl"
            _write_transcript(
                transcript,
                [
                    {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Update files"},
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

            def _payload(conv_id: str, artifact: str, inv_num: int = 0, use_session_key: bool = False) -> dict:
                payload = {
                    "hookEventName": "PreInvocation",
                    "invocationNum": inv_num,
                    "cwd": "/work",
                    "workspacePaths": ["/work"],
                    "transcriptPath": str(transcript),
                    "artifactDirectoryPath": str(root / artifact),
                }
                payload["session_id" if use_session_key else "conversationId"] = conv_id
                return payload

            first = dispatch_hook_payload(_payload("conv-muted", "art_muted", 0), home_dir=root, env=env)
            self.assertIn("injectSteps", first)
            msg = first["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Ligong Policy · Session Off", msg)
            self.assertIn("ligong session on", msg)
            self.assertNotIn("Agent-Usage Reminder", msg)
            self.assertEqual(first.get("terminationBehavior"), "")

            # Debounced once per user turn
            self.assertEqual(
                dispatch_hook_payload(_payload("conv-muted", "art_muted", 0), home_dir=root, env=env),
                {},
            )
            # Mid-turn muted session never receives eco/balanced nudges
            self.assertEqual(
                dispatch_hook_payload(_payload("conv-muted", "art_muted_mid", 1), home_dir=root, env=env),
                {},
            )
            # Payload `session_id` key works too
            via_session_key = dispatch_hook_payload(
                _payload("conv-muted", "art_muted_alt", 0, use_session_key=True),
                home_dir=root,
                env=env,
            )
            self.assertIn("Ligong Policy · Session Off", via_session_key["injectSteps"][0]["systemMessage"]["systemMessage"])

            # A different conversation is not muted and still receives the eco nudge
            other = dispatch_hook_payload(_payload("conv-other", "art_other", 1), home_dir=root, env=env)
            self.assertIn("injectSteps", other)
            other_msg = other["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Ligong Agent-Usage Reminder", other_msg)
            self.assertIn("eco", other_msg)

            # Env-provided conversation ID triggers session-off notice
            env_payload = _payload("ignored", "art_env", 0)
            env_payload.pop("conversationId")
            env_res = dispatch_hook_payload(
                env_payload,
                home_dir=root,
                env={**env, "ANTIGRAVITY_CONVERSATION_ID": "conv-muted"},
            )
            self.assertIn(
                "Ligong Policy · Session Off",
                env_res["injectSteps"][0]["systemMessage"]["systemMessage"],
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
