import asyncio
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ligong import cli as cli_module
from ligong.backends import get_backend, resolve_backend_name
from ligong.cli import build_parser, main
from ligong.config import (
    SESSION_MUTE_TTL_SECONDS,
    _resolve_model,
    _resolve_reasoning_effort,
    is_session_disabled,
    read_disabled_sessions,
)
from ligong.hooks import dispatch_hook_payload
from ligong.server import _prepare_task_record
from ligong.setup import (
    ANTIGRAVITY_PLUGIN_NAME,
    LIGONG_MCP_END,
    LIGONG_MCP_START,
    QODER_WORKER_END,
    QODER_WORKER_START,
    get_global_mode,
    set_global_mode,
    set_worker_preferences,
    setup_brain,
    setup_vscode_extension,
    upsert_codex_mcp_toml,
    upsert_marked_block,
)


class TestUpsertMarkedBlock(unittest.TestCase):
    def test_insert_then_replace_preserves_other_content(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "GEMINI.md"
            p.write_text("# CodeGraph Rules\n\nKeep me.\n", encoding="utf-8")

            res = upsert_marked_block(p, "Block A")
            self.assertEqual(res["action"], "inserted")
            self.assertTrue(res["written"])

            content = p.read_text(encoding="utf-8")
            self.assertIn("# CodeGraph Rules", content)
            self.assertIn("Keep me.", content)
            self.assertIn(QODER_WORKER_START, content)
            self.assertIn("Block A", content)

            res2 = upsert_marked_block(p, "Block B")
            self.assertEqual(res2["action"], "replaced")
            content2 = p.read_text(encoding="utf-8")
            self.assertIn("# CodeGraph Rules", content2)
            self.assertIn("Keep me.", content2)
            self.assertNotIn("Block A", content2)
            self.assertIn("Block B", content2)
            self.assertEqual(content2.count(QODER_WORKER_START), 1)
            self.assertEqual(content2.count(QODER_WORKER_END), 1)

            res3 = upsert_marked_block(p, "Block B")
            self.assertEqual(res3["action"], "unchanged")
            self.assertFalse(res3["written"])

    def test_dry_run_makes_no_writes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "AGENTS.md"
            res = upsert_marked_block(p, "Block", dry_run=True)
            self.assertEqual(res["action"], "inserted")
            self.assertFalse(res["written"])
            self.assertFalse(p.exists())


class TestUpsertCodexMcpToml(unittest.TestCase):
    def test_skip_when_already_defined_outside(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.toml"
            cfg.write_text(
                '[mcp_servers.ligong]\ncommand = "existing"\n', encoding="utf-8"
            )
            res = upsert_codex_mcp_toml(
                cfg, "/bin/ligong-mcp", "/bin/qodercli", "M", "high"
            )
            self.assertEqual(res["action"], "skipped")
            self.assertFalse(res["written"])
            self.assertNotIn(LIGONG_MCP_START, cfg.read_text(encoding="utf-8"))

    def test_idempotent_update(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.toml"
            res = upsert_codex_mcp_toml(
                cfg, "/bin/ligong-mcp", "/bin/qodercli", "M", "high"
            )
            self.assertEqual(res["action"], "inserted")
            content = cfg.read_text(encoding="utf-8")
            self.assertIn(LIGONG_MCP_START, content)
            self.assertIn("[mcp_servers.ligong]", content)
            self.assertIn("QODERCLI_BIN", content)

            res2 = upsert_codex_mcp_toml(
                cfg, "/opt/ligong-mcp", "/bin/qodercli", "M", "high"
            )
            self.assertEqual(res2["action"], "replaced")
            content2 = cfg.read_text(encoding="utf-8")
            self.assertIn("/opt/ligong-mcp", content2)
            self.assertEqual(content2.count(LIGONG_MCP_START), 1)
            self.assertEqual(content2.count(LIGONG_MCP_END), 1)


class TestSetupBrain(unittest.TestCase):
    def test_antigravity(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            res = setup_brain("antigravity", home_dir=home)
            self.assertTrue(res["ok"])
            self.assertTrue(res["with_hooks"])
            gemini = home / ".gemini" / "GEMINI.md"
            skill = home / ".gemini" / "config" / "skills" / "qoder-worker" / "SKILL.md"
            plugin_dir = home / ".gemini" / "config" / "plugins" / ANTIGRAVITY_PLUGIN_NAME
            plugin_json = plugin_dir / "plugin.json"
            hooks_json = plugin_dir / "hooks.json"
            self.assertTrue(gemini.exists())
            self.assertTrue(skill.exists())
            self.assertTrue(plugin_json.exists())
            self.assertTrue(hooks_json.exists())
            content = gemini.read_text(encoding="utf-8")
            self.assertIn("Phase 0 Intent Gate", content)
            self.assertIn("Mandatory `ligong batch` Sharding", content)
            self.assertIn("Pin Exact Coordinates", content)
            self.assertIn("Respect User Model Settings", content)
            self.assertIn("WaitMsBeforeAsync=500", content)
            self.assertIn("ligong run", content)
            self.assertIn("ligong batch", content)
            self.assertIn("ligong merge", content)
            self.assertIn(QODER_WORKER_START, content)
            self.assertIn("qoder-worker", skill.read_text(encoding="utf-8"))

            hooks_data = json.loads(hooks_json.read_text(encoding="utf-8"))
            self.assertIn("ligong-subagent-guard", hooks_data)
            self.assertIn("ligong-agent-usage-reminder", hooks_data)

            # --no-hooks removes plugin hooks cleanly
            res_no_hooks = setup_brain("antigravity", with_hooks=False, home_dir=home)
            self.assertTrue(res_no_hooks["ok"])
            self.assertFalse(res_no_hooks["with_hooks"])
            self.assertFalse(hooks_json.exists())
            self.assertFalse(plugin_json.exists())

    def test_codex_with_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            res = setup_brain("codex", with_mcp=True, home_dir=home)
            self.assertTrue(res["ok"])
            agents = home / ".codex" / "AGENTS.md"
            skill = home / ".codex" / "skills" / "qoder-worker" / "SKILL.md"
            cfg = home / ".codex" / "config.toml"
            self.assertTrue(agents.exists())
            self.assertTrue(skill.exists())
            self.assertTrue(cfg.exists())
            acontent = agents.read_text(encoding="utf-8")
            self.assertIn("ligong batch --cwd <dir> --tasks-file <file>", acontent)
            self.assertIn("run_qoder_batch", acontent)
            self.assertIn("dispatch_to_qoder", acontent)
            self.assertIn("resume_hint", acontent)
            self.assertIn("ligong review <task_id>", acontent)
            self.assertIn("--output-dir", acontent)
            self.assertIn("review_qoder_worktree", acontent)
            ccontent = cfg.read_text(encoding="utf-8")
            self.assertIn("[mcp_servers.ligong]", ccontent)
            self.assertIn("QODERCLI_BIN", ccontent)
            self.assertIn(LIGONG_MCP_START, ccontent)
            self.assertIn(LIGONG_MCP_END, ccontent)

    def test_claude(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            res = setup_brain("claude", home_dir=home)
            self.assertTrue(res["ok"])
            claude = home / ".claude" / "CLAUDE.md"
            self.assertTrue(claude.exists())
            self.assertIn(
                "Ligong (Qoder Worker) Delegation", claude.read_text(encoding="utf-8")
            )

    def test_dry_run_no_writes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            res = setup_brain("antigravity", dry_run=True, home_dir=home)
            self.assertTrue(res["ok"])
            self.assertFalse((home / ".gemini").exists())
            for f in res["files"]:
                self.assertFalse(f["written"])
                self.assertTrue(f["dry_run"])

    def test_unknown_brain_raises(self) -> None:
        with self.assertRaises(ValueError):
            setup_brain("nope")

    def test_global_mode_off_and_on_preserves_custom_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            gemini = home / ".gemini" / "GEMINI.md"
            gemini.parent.mkdir(parents=True, exist_ok=True)
            gemini.write_text("# Custom Top Rule\n\nKeep me.\n", encoding="utf-8")

            setup_brain("antigravity", home_dir=home)
            setup_brain("codex", home_dir=home)
            gemini.write_text(
                gemini.read_text(encoding="utf-8") + "\n<!-- CUSTOM_END -->\n",
                encoding="utf-8",
            )

            # Default mode is ON
            st0 = get_global_mode(home_dir=home, env={})
            self.assertEqual(st0["mode"], "on")
            self.assertTrue(st0["enabled"])
            self.assertEqual(sorted(st0["configured_brains"]), ["antigravity", "codex"])

            # Turn OFF globally
            off_res = set_global_mode(False, home_dir=home, env={})
            self.assertEqual(off_res["mode"], "off")
            self.assertFalse(off_res["enabled"])
            self.assertEqual(get_global_mode(home_dir=home, env={})["mode"], "off")

            g_off = gemini.read_text(encoding="utf-8")
            self.assertIn("# Custom Top Rule", g_off)
            self.assertIn("<!-- CUSTOM_END -->", g_off)
            self.assertIn("PAUSED (Brain-Direct Mode)", g_off)
            self.assertNotIn("Phase 0 Intent Gate", g_off)
            self.assertIn(
                "PAUSED (Brain-Direct Mode)",
                (home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"),
            )

            hooks_off = json.loads(
                (
                    home / ".gemini" / "config" / "plugins" / ANTIGRAVITY_PLUGIN_NAME / "hooks.json"
                ).read_text(encoding="utf-8")
            )
            self.assertFalse(hooks_off["ligong-subagent-guard"]["enabled"])
            self.assertFalse(hooks_off["ligong-agent-usage-reminder"]["enabled"])

            # Runtime hook executable also stays silent when global mode is OFF
            sub_payload = {
                "hookEventName": "PreToolUse",
                "cwd": "/work/app",
                "workspacePaths": ["/work/app"],
                "toolCall": {
                    "id": "t1",
                    "name": "invoke_subagent",
                    "args": {"TypeName": "research", "Prompt": "Find bugs"},
                },
            }
            self.assertEqual(
                dispatch_hook_payload(sub_payload, home_dir=home, env={}),
                {"decision": "allow"},
            )

            # Turn ON globally again -> restores full Phase-0 rules & active hooks
            on_res = set_global_mode(True, home_dir=home, env={})
            self.assertEqual(on_res["mode"], "on")
            self.assertTrue(on_res["enabled"])
            g_on = gemini.read_text(encoding="utf-8")
            self.assertIn("Phase 0 Intent Gate", g_on)
            self.assertIn("# Custom Top Rule", g_on)
            self.assertIn("<!-- CUSTOM_END -->", g_on)
            hooks_on = json.loads(
                (
                    home / ".gemini" / "config" / "plugins" / ANTIGRAVITY_PLUGIN_NAME / "hooks.json"
                ).read_text(encoding="utf-8")
            )
            self.assertTrue(hooks_on["ligong-subagent-guard"]["enabled"])
            self.assertEqual(
                dispatch_hook_payload(sub_payload, home_dir=home, env={}).get("decision"),
                "deny",
            )

    def test_vscode_dry_run(self) -> None:
        res = setup_brain("vscode", dry_run=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["brain"], "vscode")
        self.assertTrue(res["dry_run"])
        self.assertIn(".vsix", res["vsix"])

    def test_vscode_dev_symlink_replaces_stale_extension(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        ext_src = repo_root / "vscode-ligong"
        pkg = json.loads((ext_src / "package.json").read_text(encoding="utf-8"))
        expected_name = f"{pkg['publisher']}.{pkg['name']}-{pkg['version']}"

        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            ext_root = home / ".vscode" / "extensions"
            stale = ext_root / f"{pkg['publisher']}.{pkg['name']}-0.0.1"
            stale.mkdir(parents=True)
            (stale / "stale.txt").write_text("old", encoding="utf-8")

            with mock.patch("pathlib.Path.home", return_value=home):
                res = setup_vscode_extension(dev=True)

            target = ext_root / expected_name
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "dev-symlink")
            self.assertEqual(res["target"], str(target))
            self.assertEqual(res["source"], str(ext_src))
            self.assertFalse(res["dry_run"])
            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), ext_src.resolve())
            self.assertFalse(stale.exists())
            self.assertFalse(stale.is_symlink())

    def test_vscode_wsl_prefers_remote_cli_over_mnt_shim(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            remote_cli = home / ".vscode-server" / "bin" / "abc123" / "bin" / "remote-cli" / "code"
            remote_cli.parent.mkdir(parents=True)
            remote_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            remote_cli.chmod(0o755)

            with (
                mock.patch("pathlib.Path.home", return_value=home),
                mock.patch(
                    "shutil.which",
                    side_effect=lambda name: "/mnt/c/Users/dev/AppData/Local/Programs/Microsoft VS Code/bin/code"
                    if name == "code"
                    else None,
                ),
            ):
                res = setup_vscode_extension(dry_run=True)

            self.assertTrue(res["ok"])
            self.assertEqual(len(res["editors"]), 1)
            self.assertEqual(res["editors"][0]["editor"], "code")
            self.assertEqual(res["editors"][0]["bin"], str(remote_cli))

    def test_worker_preferences_persist_across_mode_toggle_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            state_file = home / ".config" / "ligong" / "state.json"
            env = {"LIGONG_STATE_FILE": str(state_file)}

            res1 = set_worker_preferences(
                model="Ultimate", reasoning_effort="high", home_dir=home, env=env
            )
            self.assertEqual(res1["default_backend"], "qoder")
            self.assertEqual(res1["default_model"], "Ultimate")
            self.assertEqual(res1["default_reasoning_effort"], "high")

            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("QODER_DEFAULT_MODEL", None)
                os.environ.pop("QODER_DEFAULT_REASONING_EFFORT", None)
                os.environ.pop("LIGONG_DEFAULT_BACKEND", None)
                self.assertEqual(_resolve_model(None), "Ultimate")
                self.assertEqual(_resolve_reasoning_effort(None), "high")
                self.assertEqual(_resolve_model("Fast"), "Fast")

                # Toggling global OFF/ON MUST preserve saved model & effort!
                set_global_mode(False, home_dir=home, env=env)
                self.assertFalse(get_global_mode(home_dir=home, env=env)["enabled"])
                self.assertEqual(_resolve_model(None), "Ultimate")
                set_global_mode(True, home_dir=home, env=env)
                self.assertTrue(get_global_mode(home_dir=home, env=env)["enabled"])
                self.assertEqual(_resolve_model(None), "Ultimate")

                # CLI `ligong model` switches codex backend + model cleanly
                buf = io.StringIO()
                with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                    main(["model", "gpt-5-codex", "-b", "codex", "-e", "xhigh"])
                self.assertEqual(cm.exception.code, 0)
                self.assertEqual(resolve_backend_name(None), "codex")
                self.assertEqual(get_backend("codex").resolve_model(None), "gpt-5-codex")
                self.assertEqual(get_backend("codex").resolve_reasoning_effort(None), "xhigh")
                # Qoder model preference is still intact when explicitly querying qoder
                self.assertEqual(get_backend("qoder").resolve_model(None), "Ultimate")

                # Reset restores built-in defaults
                set_worker_preferences(reset=True, home_dir=home, env=env)
                self.assertEqual(resolve_backend_name(None), "qoder")
                self.assertEqual(_resolve_model(None), "Auto")
                self.assertEqual(_resolve_reasoning_effort(None), "auto")
                parser = build_parser()
                self.assertEqual(parser.parse_args(["model"]).command, "model")

    def test_delegation_profiles_switch_rules_and_persist_across_pause(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            state_file = home / ".config" / "ligong" / "state.json"
            env = {"LIGONG_STATE_FILE": str(state_file)}

            setup_brain("antigravity", home_dir=home)
            setup_brain("codex", home_dir=home)
            setup_brain("claude", home_dir=home)

            # Default profile is balanced
            st0 = get_global_mode(home_dir=home, env=env)
            self.assertEqual(st0["profile"], "balanced")
            self.assertEqual(st0["effective_profile"], "balanced")

            # Switch to heavy (Context-Isolation Mode)
            r_heavy = set_global_mode(True, profile="heavy", home_dir=home, env=env)
            self.assertEqual(r_heavy["profile"], "heavy")
            self.assertEqual(r_heavy["effective_profile"], "heavy")
            g_heavy = (home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
            self.assertIn("Context-Isolation Mode (`heavy`)", g_heavy)
            self.assertIn("Brain (default)", g_heavy)

            # Switch to eco (Minimal-Brain Orchestrator)
            r_eco = set_global_mode(True, profile="eco", home_dir=home, env=env)
            self.assertEqual(r_eco["profile"], "eco")
            g_eco = (home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
            self.assertIn("Minimal-Brain Orchestrator (`eco`)", g_eco)
            self.assertIn("Pure Orchestrator (Brain ONLY)", g_eco)
            self.assertIn(
                "**Avoid Serial Chaining**: bundle investigation and deliverable generation into one worker pass",
                g_eco,
            )
            self.assertIn(
                "Minimal-Brain Orchestrator (`eco`)",
                (home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "Minimal-Brain Orchestrator (`eco`)",
                (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"),
            )

            # Pause then resume preserves `eco` profile!
            r_off = set_global_mode(False, home_dir=home, env=env)
            self.assertEqual(r_off["effective_profile"], "off")
            self.assertEqual(r_off["profile"], "eco")
            r_on = set_global_mode(True, home_dir=home, env=env)
            self.assertEqual(r_on["effective_profile"], "eco")
            self.assertIn(
                "Minimal-Brain Orchestrator (`eco`)",
                (home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8"),
            )

            # CLI parser accepts heavy/balanced/eco
            parser = build_parser()
            for prof in ("heavy", "balanced", "eco"):
                self.assertEqual(parser.parse_args(["mode", prof]).target, prof)


    def test_setup_templates_document_session_switch(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            res = setup_brain("antigravity", home_dir=home)
            self.assertTrue(res["ok"])
            setup_brain("codex", home_dir=home)
            setup_brain("claude", home_dir=home)
            for rel in (
                ".gemini/GEMINI.md",
                ".gemini/config/skills/qoder-worker/SKILL.md",
                ".codex/AGENTS.md",
                ".codex/skills/qoder-worker/SKILL.md",
                ".claude/CLAUDE.md",
            ):
                content = (home / rel).read_text(encoding="utf-8")
                self.assertIn("ligong session off", content, rel)
                self.assertIn("ligong session on", content, rel)
            paused = home / ".gemini" / "GEMINI.md"
            set_global_mode(False, home_dir=home, env={})
            self.assertIn("ligong session off", paused.read_text(encoding="utf-8"))


class TestSessionCLI(unittest.TestCase):
    def test_session_off_on_status_list_and_all_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "profile": "eco",
                        "default_model": "CustomModel",
                        "path_rules": [{"path": "personal", "action": "disable"}],
                    }
                ),
                encoding="utf-8",
            )
            base_env = {
                "LIGONG_STATE_FILE": str(state_file),
                "ANTIGRAVITY_CONVERSATION_ID": "conv-muted",
            }

            def _run(argv: list[str], env: dict[str, str]):
                buf = io.StringIO()
                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    redirect_stdout(buf),
                    self.assertRaises(SystemExit) as cm,
                ):
                    main(argv)
                return cm.exception.code, json.loads(buf.getvalue())

            rc, payload = _run(["session", "off"], base_env)
            self.assertEqual(rc, 0)
            self.assertEqual(
                payload,
                {
                    "ok": True,
                    "session_id": "conv-muted",
                    "session_enabled": False,
                    "disabled_sessions_count": 1,
                },
            )
            self.assertTrue(is_session_disabled("conv-muted", env=base_env))
            self.assertFalse(is_session_disabled("conv-other", env=base_env))

            # Preserves other state keys
            stored = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertTrue(stored["enabled"])
            self.assertEqual(stored["profile"], "eco")
            self.assertEqual(stored["default_model"], "CustomModel")
            self.assertEqual(stored["path_rules"], [{"path": "personal", "action": "disable"}])
            self.assertIn("conv-muted", stored["disabled_sessions"])

            # status (default) and list
            for argv in (["session"], ["session", "status"], ["session", "list"]):
                rc, payload = _run(argv, base_env)
                self.assertEqual(rc, 0)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["current_session_id"], "conv-muted")
                self.assertFalse(payload["session_enabled"])
                self.assertEqual(payload["disabled_sessions"], ["conv-muted"])

            # Isolation: conv-other remains enabled and can be muted independently
            other_env = {**base_env, "ANTIGRAVITY_CONVERSATION_ID": "conv-other"}
            rc, payload = _run(["session", "status"], other_env)
            self.assertEqual(rc, 0)
            self.assertTrue(payload["session_enabled"])
            self.assertEqual(payload["disabled_sessions"], ["conv-muted"])

            rc, payload = _run(["session", "off"], other_env)
            self.assertEqual(rc, 0)
            self.assertEqual(payload["session_id"], "conv-other")
            self.assertEqual(payload["disabled_sessions_count"], 2)

            # Explicit --id unmutes only that session
            rc, payload = _run(["session", "on", "--id", "conv-muted"], other_env)
            self.assertEqual(rc, 0)
            self.assertEqual(payload["session_id"], "conv-muted")
            self.assertTrue(payload["session_enabled"])
            self.assertEqual(payload["disabled_sessions_count"], 1)
            self.assertFalse(is_session_disabled("conv-muted", env=base_env))
            self.assertTrue(is_session_disabled("conv-other", env=base_env))

            # on --all clears everything even without an active session ID
            rc, payload = _run(
                ["session", "on", "--all"], {"LIGONG_STATE_FILE": str(state_file)}
            )
            self.assertEqual(rc, 0)
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["session_enabled"])
            self.assertTrue(payload.get("cleared_all"))
            self.assertEqual(payload["disabled_sessions_count"], 0)
            self.assertEqual(payload["disabled_sessions"], [])
            self.assertEqual(read_disabled_sessions(env=base_env), {})
            self.assertEqual(
                json.loads(state_file.read_text(encoding="utf-8"))["default_model"],
                "CustomModel",
            )

            # No active session ID -> actionable error and rc=2 for off/on
            bare_env = {"LIGONG_STATE_FILE": str(state_file)}
            for argv in (["session", "off"], ["session", "on"]):
                rc, payload = _run(argv, bare_env)
                self.assertEqual(rc, 2, argv)
                self.assertFalse(payload["ok"])
                self.assertEqual(
                    payload["error"],
                    "No active session ID detected (set ANTIGRAVITY_CONVERSATION_ID or pass --id <session_id>)",
                )

            # status without active ID reports current_session_id=None and enabled
            rc, payload = _run(["session"], bare_env)
            self.assertEqual(rc, 0)
            self.assertIsNone(payload["current_session_id"])
            self.assertTrue(payload["session_enabled"])

    def test_session_mute_ttl_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            state_file = root / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "disabled_sessions": {
                            "conv-old": time.time() - SESSION_MUTE_TTL_SECONDS - 5,
                            "conv-fresh": time.time(),
                            "invalid id!": time.time(),
                            "conv-bad-ts": "not-a-timestamp",
                        }
                    }
                ),
                encoding="utf-8",
            )
            env = {"LIGONG_STATE_FILE": str(state_file)}
            self.assertEqual(set(read_disabled_sessions(env=env)), {"conv-fresh"})
            self.assertFalse(is_session_disabled("conv-old", env=env))
            self.assertTrue(is_session_disabled("conv-fresh", env=env))

    def test_session_mute_hard_blocks_prepare_and_start(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            work_dir = root / "proj"
            work_dir.mkdir()
            runs_dir = root / "runs"
            state_file = root / "state.json"
            state_file.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "disabled_sessions": {"conv-muted": time.time()},
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "LIGONG_STATE_FILE": str(state_file),
                "LIGONG_RUNS_DIR": str(runs_dir),
                "ANTIGRAVITY_CONVERSATION_ID": "conv-muted",
                "QODERCLI_BIN": "/nonexistent/qodercli",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(
                        _prepare_task_record(
                            "do work",
                            str(work_dir),
                            use_worktree=False,
                            worktree_name=None,
                            model="Auto",
                            backend="qoder",
                        )
                    )
                err = str(ctx.exception)
                self.assertIn("Session Off", err)
                self.assertIn("conv-muted", err)
                self.assertIn("ligong session on", err)

                parser = build_parser()
                args = parser.parse_args(
                    ["start", "--cwd", str(work_dir), "--no-worktree", "do work"]
                )
                buf = io.StringIO()
                with (
                    mock.patch.object(cli_module, "check_recursion_guard", return_value=None),
                    redirect_stdout(buf),
                ):
                    rc = asyncio.run(cli_module._cmd_start(args))
                self.assertEqual(rc, 2)
                payload = json.loads(buf.getvalue())
                self.assertFalse(payload["ok"])
                self.assertIn("Session Off", payload["error"])
                self.assertIn("conv-muted", payload["error"])
                self.assertFalse(runs_dir.exists())

                # Another (unmuted) conversation can still prepare tasks
                with mock.patch.dict(
                    os.environ, {**env, "ANTIGRAVITY_CONVERSATION_ID": "conv-other"}, clear=True
                ):
                    rec = asyncio.run(
                        _prepare_task_record(
                            "do work",
                            str(work_dir),
                            use_worktree=False,
                            worktree_name=None,
                            model="Auto",
                            backend="qoder",
                            task_id="q-other1",
                        )
                    )
                    self.assertEqual(rec.task_id, "q-other1")


if __name__ == "__main__":
    unittest.main()
