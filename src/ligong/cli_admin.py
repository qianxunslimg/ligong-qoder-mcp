"""Admin, setup, stats, rules, and mode/model CLI command handlers."""

from __future__ import annotations

import argparse
import inspect
from pathlib import Path
from typing import Any

from .backends import get_backend, resolve_backend_name
from .cli_output import print_json
from .config import (
    get_state_file_path,
    is_session_disabled,
    read_disabled_sessions,
    read_path_rules,
    remove_path_rule,
    resolve_current_session_id,
    set_session_disabled,
    upsert_path_rule,
)
from .hooks import run_stdio_hook
from .server import list_qoder_models
from .setup import (
    get_global_mode,
    set_global_mode,
    set_worker_preferences,
    setup_brain,
    setup_vscode_extension,
)
from .stats import (
    format_stats_report,
    load_stats,
    summarize_brain_transcripts,
    summarize_codex_sessions,
    summarize_ligong_stats,
)


async def cmd_models(_args: argparse.Namespace) -> int:
    res = await list_qoder_models()
    print_json(res)
    return 0 if res.get("ok") else 1


async def cmd_stats(args: argparse.Namespace) -> int:
    stats_file = Path(args.stats_file) if args.stats_file else None
    entries = load_stats(days=args.days, stats_file=stats_file)
    ligong_summary = summarize_ligong_stats(entries)

    brain = args.brain
    if getattr(args, "no_brain", False):
        brain = "none"

    brain_summary = None
    codex_summary = None
    if brain in ("all", "antigravity"):
        brain_summary = summarize_brain_transcripts(days=args.days)
    if brain in ("all", "codex"):
        codex_summary = summarize_codex_sessions(days=args.days)

    if args.json:
        data: dict[str, Any] = {"ligong": ligong_summary}
        if brain_summary is not None:
            data["brain"] = brain_summary
        if codex_summary is not None:
            data["codex"] = codex_summary
        print_json(data)
    else:
        print(format_stats_report(ligong_summary, brain_summary, codex_summary))
    return 0


async def cmd_rules(args: argparse.Namespace) -> int:
    action = getattr(args, "rules_action", None) or "list"
    state_file = get_state_file_path()
    if action == "add":
        rules = upsert_path_rule(args.path, args.action)
    elif action == "remove":
        _removed, rules = remove_path_rule(args.path)
    else:
        rules = read_path_rules()
    print_json({"ok": True, "state_file": str(state_file), "path_rules": rules})
    return 0


async def cmd_session(args: argparse.Namespace) -> int:
    action = getattr(args, "session_action", None) or "status"
    sid = resolve_current_session_id(getattr(args, "id", None))
    if action == "off":
        if not sid:
            print_json(
                {
                    "ok": False,
                    "error": "No active session ID detected (set ANTIGRAVITY_CONVERSATION_ID or pass --id <session_id>)",
                }
            )
            return 2
        res = set_session_disabled(sid, True)
        print_json(
            {
                "ok": True,
                "session_id": sid,
                "session_enabled": False,
                "disabled_sessions_count": res["disabled_sessions_count"],
            }
        )
        return 0
    if action == "on":
        if getattr(args, "all", False):
            res = set_session_disabled(sid or None, False, clear_all=True)
            print_json(
                {
                    "ok": True,
                    "session_id": sid or None,
                    "session_enabled": True,
                    "cleared_all": True,
                    "disabled_sessions": res["disabled_sessions"],
                    "disabled_sessions_count": res["disabled_sessions_count"],
                }
            )
            return 0
        if not sid:
            print_json(
                {
                    "ok": False,
                    "error": "No active session ID detected (set ANTIGRAVITY_CONVERSATION_ID or pass --id <session_id>)",
                }
            )
            return 2
        res = set_session_disabled(sid, False)
        print_json(
            {
                "ok": True,
                "session_id": sid,
                "session_enabled": True,
                "disabled_sessions_count": res["disabled_sessions_count"],
            }
        )
        return 0
    disabled_sessions = read_disabled_sessions()
    print_json(
        {
            "ok": True,
            "current_session_id": sid or None,
            "session_enabled": not is_session_disabled(sid),
            "disabled_sessions": sorted(disabled_sessions.keys()),
        }
    )
    return 0


def _callable_accepts_kwarg(func: Any, name: str) -> bool:
    try:
        return name in inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False


async def cmd_setup(args: argparse.Namespace) -> int:
    dev = bool(getattr(args, "dev", False))
    vscode_accepts_dev = _callable_accepts_kwarg(setup_vscode_extension, "dev")
    brain_accepts_dev = _callable_accepts_kwarg(setup_brain, "dev")
    try:
        if args.brain == "vscode" and vscode_accepts_dev and not brain_accepts_dev:
            result = setup_vscode_extension(dry_run=args.dry_run, dev=dev)
        elif vscode_accepts_dev and brain_accepts_dev:
            result = setup_brain(
                args.brain,
                with_mcp=args.with_mcp,
                with_hooks=not getattr(args, "no_hooks", False),
                dry_run=args.dry_run,
                dev=dev,
            )
        else:
            result = setup_brain(
                args.brain,
                with_mcp=args.with_mcp,
                with_hooks=not getattr(args, "no_hooks", False),
                dry_run=args.dry_run,
            )
    except ValueError as exc:
        print_json({"ok": False, "error": str(exc)})
        return 2
    print_json(result)
    return 0 if result.get("ok") else 1


async def cmd_hook(_args: argparse.Namespace) -> int:
    return run_stdio_hook()


async def cmd_on(args: argparse.Namespace) -> int:
    res = set_global_mode(True, dry_run=args.dry_run)
    print_json(res)
    return 0


async def cmd_off(args: argparse.Namespace) -> int:
    res = set_global_mode(False, dry_run=args.dry_run)
    print_json(res)
    return 0


async def cmd_mode(args: argparse.Namespace) -> int:
    target = getattr(args, "target", None)
    if target is None or target == "status":
        print_json(get_global_mode())
        return 0
    if target == "toggle":
        current = get_global_mode()["enabled"]
        print_json(set_global_mode(not current, dry_run=args.dry_run))
        return 0
    if target in ("heavy", "balanced", "eco"):
        print_json(set_global_mode(True, profile=target, dry_run=args.dry_run))
        return 0
    print_json(set_global_mode(target == "on", dry_run=args.dry_run))
    return 0


async def cmd_model(args: argparse.Namespace) -> int:
    has_mutation = bool(
        (args.model and args.model.strip())
        or (args.backend and args.backend.strip())
        or (args.effort and args.effort.strip())
        or args.reset
    )
    if not has_mutation:
        default_backend = resolve_backend_name(None)
        backend_impl = get_backend(default_backend)
        qoder_impl = get_backend("qoder")
        codex_impl = get_backend("codex")
        state = get_global_mode()
        print_json(
            {
                "ok": True,
                "default_backend": default_backend,
                "default_model": backend_impl.resolve_model(None),
                "default_reasoning_effort": backend_impl.resolve_reasoning_effort(None),
                "qoder_model": qoder_impl.resolve_model(None),
                "qoder_effort": qoder_impl.resolve_reasoning_effort(None),
                "codex_model": codex_impl.resolve_model(None),
                "codex_effort": codex_impl.resolve_reasoning_effort(None),
                "state_file": state["state_file"],
            }
        )
        return 0

    res = set_worker_preferences(
        backend=args.backend,
        model=args.model,
        reasoning_effort=args.effort,
        reset=args.reset,
        dry_run=args.dry_run,
    )
    print_json(res)
    return 0
