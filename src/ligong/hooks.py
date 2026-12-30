from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

from .config import is_session_disabled, match_path_rule, resolve_current_session_id
from .git_ops import resolve_managed_repo_dir

# Debounced thresholds for PreInvocation agent-usage-reminder (profile-aware).
EDIT_REMINDER_THRESHOLD = 3
EXPLORE_REMINDER_THRESHOLD = 8
CONTEXT_REFRESH_STEP_THRESHOLD = 40
COOLDOWN_PLANNER_STEPS = 12
PHASE0_REFRESH_COOLDOWN_STEPS = 40
POST_LIGONG_BADGE_DRIFT_STEPS = 8
LARGE_CONTEXT_COMPACT_THRESHOLD_TOKENS = 180_000
SEVERE_CONTEXT_ROT_THRESHOLD_TOKENS = 250_000
COMPACT_HINT_COOLDOWN_STEPS = 30

_PROFILE_HOOK_CONFIG: dict[str, dict[str, int | bool]] = {
    # Context-Isolation (`heavy`): keep routine editing silent; only nudge on prolonged noisy exploration.
    "heavy": {
        "nudge_edits": False,
        "edit_threshold": 999,
        "explore_threshold": 10,
        "phase0_step_threshold": 60,
    },
    # Architect/Editor (`balanced`): default balanced guardrails.
    "balanced": {
        "nudge_edits": True,
        "edit_threshold": EDIT_REMINDER_THRESHOLD,
        "explore_threshold": EXPLORE_REMINDER_THRESHOLD,
        "phase0_step_threshold": CONTEXT_REFRESH_STEP_THRESHOLD,
    },
    # Pure Orchestrator (`eco`): remind early when Brain starts coding/exploring/writing long docs solo.
    "eco": {
        "nudge_edits": True,
        "edit_threshold": 3,
        "explore_threshold": 6,
        "phase0_step_threshold": 36,
    },
}

_EDIT_TOOLS = frozenset(
    {
        "edit_file",
        "write_file",
        "replace_file_content",
        "multi_replace_file_content",
        "apply_patch",
    }
)
_READ_EXPLORE_TOOLS = frozenset(
    {
        "read_file",
        "view_file",
        "grep_search",
        "find_by_name",
        "list_dir",
    }
)
_ALLOWED_SUBAGENT_TYPES = frozenset(
    {
        "image-generator",
        "image_generator",
        "browser",
    }
)

_REMOTE_OR_EXTERNAL_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:ssh|sshpass|scp|rsync|curl|kubectl|helm|terraform|ansible)\b"
)
_LIGONG_EXEC_SUBCMD_RE = re.compile(
    r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|[^\s;|&]+)\s+)*"
    r"(?:[\w./~-]+/)?ligong\s+(?:run|batch|start|wait)\b"
)
_LIGONG_CLI_SUBCMD_RE = re.compile(
    r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)\s+)*"
    r"(?:uv\s+run\s+)?(?:\S*/)?ligong\s+\S+"
)
_LIGONG_SUMMARY_PREFIX_RE = re.compile(r"^\s*(?:[⚡🛠️🔍📊]\s*)?ligong\b", re.IGNORECASE)
_SCOPE_START = "<!-- LIGONG_SCOPE_START -->"
_SCOPE_END = "<!-- LIGONG_SCOPE_END -->"
_QUOTED_TOKEN_RE = re.compile(r"`([^`\n]{2,120})`")


def _state_file_path(home: Path, env_map: dict[str, str]) -> Path:
    explicit = env_map.get("LIGONG_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = env_map.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else home / ".config"
    return base / "ligong" / "state.json"


def get_active_delegation_profile(
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Return active delegation profile (`heavy` / `balanced` / `eco`) from state.json."""
    env_map = env if env is not None else os.environ
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    state_path = _state_file_path(home, env_map)
    if not state_path.is_file():
        return "balanced"
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            prof = str(data.get("profile") or "").strip().lower()
            if prof in _PROFILE_HOOK_CONFIG:
                return prof
    except (OSError, json.JSONDecodeError):
        return "balanced"
    return "balanced"


def is_globally_enabled(
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> bool:
    """Return True unless global auto-delegation has been switched off via `ligong off`."""
    env_map = env if env is not None else os.environ
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    state_path = _state_file_path(home, env_map)
    if not state_path.is_file():
        return True
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("enabled") is False:
            return False
    except (OSError, json.JSONDecodeError):
        return True
    return True


def _extract_scope_excluded_tokens(gemini_md_path: Path) -> list[str]:
    """Extract path tokens inside an optional `<!-- LIGONG_SCOPE_START -->` user block."""
    if not gemini_md_path.is_file():
        return []
    try:
        text = gemini_md_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    start = text.find(_SCOPE_START)
    end = text.find(_SCOPE_END)
    if start == -1 or end == -1 or end <= start:
        return []
    block = text[start + len(_SCOPE_START) : end]
    tokens: list[str] = []
    for raw in _QUOTED_TOKEN_RE.findall(block):
        tok = raw.strip()
        if not tok or tok in {"ligong", "coolie", "qodercli", "qoder", "codex"}:
            continue
        if " " in tok:
            continue
        cleaned = tok.replace("...", "").rstrip("/")
        if cleaned:
            tokens.append(cleaned)
    return tokens


_LIGONG_LAUNCH_SUBCMD_RE = re.compile(
    r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)\s+)*"
    r"(?:uv\s+run\s+)?(?:\S*/)?ligong\s+(?:run|batch|start)\b"
)
_HEREDOC_OPEN_RE = re.compile(r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z0-9_]+))")
_LIGONG_MCP_EXEC_TOOLS = frozenset(
    {"dispatch_to_qoder", "run_qoder_batch", "start_qoder_task"}
)
_LIGONG_MCP_DELEGATION_TOOLS = _LIGONG_MCP_EXEC_TOOLS | {"wait_qoder_task"}


def _strip_heredoc_bodies(cmd: str) -> str:
    """Drop heredoc body lines while preserving shell commands before and after heredocs."""
    out: list[str] = []
    closing: str | None = None
    for line in cmd.splitlines():
        if closing is not None:
            if line.strip() == closing:
                closing = None
            continue
        m = _HEREDOC_OPEN_RE.search(line)
        if m:
            closing = m.group(1) or m.group(2) or m.group(3)
            out.append(line[: m.start()])
        else:
            out.append(line)
    return "\n".join(out)


def _is_ligong_launch_invocation(cmd: str) -> bool:
    """Return True if a shell command launches `ligong run|batch|start` outside heredoc bodies."""
    for seg in re.split(r"(?:&&|\|\||;|\n)", _strip_heredoc_bodies(cmd)):
        if _LIGONG_LAUNCH_SUBCMD_RE.match(seg):
            return True
    return False


def _extract_hook_session_id(payload: dict[str, Any], env_map: dict[str, str] | None) -> str:
    """Resolve the session/conversation ID from hook payload fields or environment."""
    for key in ("conversationId", "session_id", "sessionId"):
        raw = payload.get(key)
        if isinstance(raw, str):
            sid = resolve_current_session_id(raw, env={})
            if sid:
                return sid
    return resolve_current_session_id(env=env_map)


def _matched_disable_rule(
    cwd: str,
    workspace_paths: list[str] | None = None,
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]] | None:
    """Return `(matched_path, rule)` if `cwd` or any workspace path hits a `disable` path rule."""
    candidates = [p for p in [cwd, *(workspace_paths or [])] if isinstance(p, str) and p.strip()]
    for cand in candidates:
        routing = resolve_managed_repo_dir(cand)
        rule = match_path_rule(routing, home_dir=home_dir, env=env)
        if rule and rule.get("action") == "disable":
            return routing, rule
    return None


def _extract_ligong_cmd_cwd(cmd_line: str) -> str | None:
    """Extract `--cwd <dir>` (or `--cwd=<dir>`) from a `ligong run|batch|start` shell command."""
    try:
        tokens = shlex.split(cmd_line)
    except ValueError:
        tokens = cmd_line.split()
    for idx, tok in enumerate(tokens):
        if tok == "--cwd" and idx + 1 < len(tokens):
            return tokens[idx + 1]
        if tok.startswith("--cwd=") and len(tok) > 6:
            return tok[6:]
    return None


def _resolve_hook_target_cwd(
    raw_target: str | None,
    base_cwd: str,
    workspace_paths: list[str] | None = None,
) -> list[str]:
    """Resolve an explicit `--cwd` / MCP `cwd` relative to the hook payload workspace."""
    if raw_target is None or not raw_target.strip():
        return [p for p in [base_cwd, *(workspace_paths or [])] if isinstance(p, str) and p.strip()]
    cleaned = raw_target.strip()
    if cleaned in {"$PWD", "${PWD}"}:
        return [p for p in [base_cwd, *(workspace_paths or [])] if isinstance(p, str) and p.strip()]
    p = Path(cleaned).expanduser()
    if p.is_absolute():
        return [str(p)]
    anchors = [a for a in [base_cwd, *(workspace_paths or [])] if isinstance(a, str) and a.strip()]
    if anchors:
        return [str(Path(anchors[0]).expanduser() / p)]
    return [cleaned]


def is_excluded_workspace(
    cwd: str,
    workspace_paths: list[str],
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> bool:
    """Check whether delegation reminders are disabled or scoped out for the active workspace."""
    env_map = env if env is not None else os.environ
    if env_map.get("LIGONG_DISABLE_HOOKS", "").strip().lower() in {"1", "true", "yes"}:
        return True
    if env_map.get("LIGONG_ACTIVE_WORKER", "").strip():
        return True
    if not is_globally_enabled(home_dir=home_dir, env=env_map):
        return True

    if _matched_disable_rule(cwd, workspace_paths, home_dir=home_dir, env=env_map):
        return True

    patterns: list[str] = []
    raw_env_excl = env_map.get("LIGONG_EXCLUDE_PATHS", "")
    for part in re.split(r"[:,]", raw_env_excl):
        part = part.strip().rstrip("/")
        if part:
            patterns.append(part)

    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    patterns.extend(_extract_scope_excluded_tokens(home / ".gemini" / "GEMINI.md"))
    if not patterns:
        return False

    candidates = [p for p in [cwd, *(workspace_paths or [])] if isinstance(p, str) and p.strip()]
    for cand in candidates:
        norm = cand.replace("\\", "/").rstrip("/")
        segments = set(norm.split("/"))
        for pat in patterns:
            pat_norm = pat.replace("\\", "/").rstrip("/")
            if "/" in pat_norm:
                if norm == pat_norm or norm.startswith(pat_norm + "/") or f"/{pat_norm.lstrip('/')}/" in (norm + "/"):
                    return True
            elif pat_norm in segments:
                return True
    return False


def _read_recent_turn_stats(transcript_path: Path, max_bytes: int = 786_432) -> dict[str, Any]:
    """Read tail of transcript.jsonl and summarize tool activity in the current user turn."""
    stats = {
        "total_steps": 0,
        "turn_anchor_idx": 0,
        "planner_steps_in_turn": 0,
        "edit_calls": 0,
        "edited_files": set(),
        "explore_calls": 0,
        "ligong_used_in_turn": False,
        "ligong_used_recently": False,
        "steps_since_last_ligong": 0,
        "post_ligong_edit_calls": 0,
        "post_ligong_edited_files": set(),
        "post_ligong_explore_calls": 0,
        "latest_context_tokens": 0,
    }
    if not transcript_path.is_file():
        return stats
    try:
        size = transcript_path.stat().st_size
        with transcript_path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()  # align to line boundary
            raw_lines = fh.read().decode("utf-8", errors="ignore").splitlines()
    except OSError:
        return stats

    parsed: list[dict[str, Any]] = []
    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            parsed.append(obj)

    if not parsed:
        return stats

    last_step_idx = parsed[-1].get("step_index")
    stats["total_steps"] = int(last_step_idx) + 1 if isinstance(last_step_idx, int) else len(parsed)

    # Locate the latest explicit user prompt (turn anchor)
    turn_start_pos = 0
    for idx in range(len(parsed) - 1, -1, -1):
        obj = parsed[idx]
        if obj.get("source") == "USER_EXPLICIT" and obj.get("type") == "USER_INPUT":
            turn_start_pos = idx
            step_idx = obj.get("step_index")
            stats["turn_anchor_idx"] = int(step_idx) if isinstance(step_idx, int) else idx
            break

    # Check recent planner steps across turns for context refresh awareness & latest context window size
    recent_planner = [o for o in parsed[-30:] if o.get("type") == "PLANNER_RESPONSE"]
    for obj in recent_planner:
        inp = obj.get("input_tokens")
        cache = obj.get("cache_read_tokens")
        ctx = (inp if isinstance(inp, int) and inp > 0 else 0) + (
            cache if isinstance(cache, int) and cache > 0 else 0
        )
        if ctx > 0:
            stats["latest_context_tokens"] = ctx
        for tc in obj.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            if _tool_call_uses_ligong(tc):
                stats["ligong_used_recently"] = True
                break

    for obj in parsed[turn_start_pos:]:
        if obj.get("type") != "PLANNER_RESPONSE":
            continue
        stats["planner_steps_in_turn"] += 1
        step_used_ligong = False
        step_edits = 0
        step_edit_targets: list[str] = []
        step_explores = 0
        for tc in obj.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            if _tool_call_uses_ligong(tc):
                stats["ligong_used_in_turn"] = True
                step_used_ligong = True
                continue
            tname = str(tc.get("name") or tc.get("tool_name") or "").strip().lower()
            args = _parse_tool_args(tc)
            if tname in _EDIT_TOOLS:
                stats["edit_calls"] += 1
                step_edits += 1
                target = str(args.get("Path") or args.get("TargetFile") or "").strip()
                if target:
                    stats["edited_files"].add(target)
                    step_edit_targets.append(target)
            elif tname in _READ_EXPLORE_TOOLS:
                stats["explore_calls"] += 1
                step_explores += 1
            elif tname == "run_command":
                cmd = str(args.get("CommandLine") or "").strip()
                if _classify_ligong_shell_command(cmd) == "admin":
                    continue
                if cmd and not _REMOTE_OR_EXTERNAL_CMD_RE.search(cmd):
                    stats["explore_calls"] += 1
                    step_explores += 1

        if step_used_ligong:
            stats["steps_since_last_ligong"] = 0
            stats["post_ligong_edit_calls"] = 0
            stats["post_ligong_edited_files"] = set()
            stats["post_ligong_explore_calls"] = 0
        elif stats["ligong_used_in_turn"]:
            stats["steps_since_last_ligong"] += 1
            stats["post_ligong_edit_calls"] += step_edits
            stats["post_ligong_edited_files"].update(step_edit_targets)
            stats["post_ligong_explore_calls"] += step_explores
    return stats


def _parse_tool_args(tc: dict[str, Any]) -> dict[str, Any]:
    raw = tc.get("args") if "args" in tc else tc.get("arguments")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def _is_ligong_mcp_delegation_tool(tool_name: str) -> bool:
    return any(
        tool_name == m or tool_name.endswith((f"_{m}", f"__{m}"))
        for m in _LIGONG_MCP_DELEGATION_TOOLS
    )


def _classify_ligong_shell_command(cmd: str) -> str | None:
    """Classify a shell command as `exec`, admin `ligong` CLI, or unrelated."""
    exec_found = False
    admin_found = False
    for seg in re.split(r"(?:&&|\|\||;|\n)", _strip_heredoc_bodies(cmd)):
        if _LIGONG_LAUNCH_SUBCMD_RE.match(seg) or _LIGONG_EXEC_SUBCMD_RE.match(seg):
            exec_found = True
            break
        if _LIGONG_CLI_SUBCMD_RE.match(seg):
            admin_found = True
    if exec_found:
        return "exec"
    return "admin" if admin_found else None


def _tool_call_uses_ligong(tc: dict[str, Any]) -> bool:
    tname = str(tc.get("name") or tc.get("tool_name") or "").strip().lower()
    if _is_ligong_mcp_delegation_tool(tname):
        return True
    args = _parse_tool_args(tc)
    if tname in {"call_mcp_tool", "invoke_mcp_tool"}:
        mcp_name = str(args.get("ToolName") or args.get("tool_name") or "").strip().lower()
        if _is_ligong_mcp_delegation_tool(mcp_name):
            return True
    if tname == "run_command":
        cmd = str(args.get("CommandLine") or "")
        if _classify_ligong_shell_command(cmd) == "exec":
            return True
    return False


def _load_hook_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_hook_state(state_path: Path, state: dict[str, Any]) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    except OSError:
        pass


def _state_file_for_payload(payload: dict[str, Any]) -> Path | None:
    artifact_dir = payload.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir.strip():
        return Path(artifact_dir) / "scratch" / ".ligong_hook_state.json"
    conv_id = str(payload.get("conversationId") or "").strip()
    if conv_id and re.fullmatch(r"[A-Za-z0-9._-]+", conv_id):
        cache_root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        return cache_root / "ligong" / "hook_state" / f"{conv_id}.json"
    return None


def _is_ligong_worker_invocation(cmd: str) -> bool:
    """Return True if a shell command invokes `ligong run|batch|start|wait` at command start."""
    for seg in re.split(r"(?:&&|\|\||;|\n)", _strip_heredoc_bodies(cmd)):
        if _LIGONG_EXEC_SUBCMD_RE.match(seg):
            return True
    return False


def _prefix_ligong_tool_summary(summary: str) -> str | None:
    """Ensure `toolSummary` starts with `⚡ Ligong: ` so narrow UI popovers never truncate it away."""
    clean = summary.strip()
    if _LIGONG_SUMMARY_PREFIX_RE.match(clean):
        return None
    # Strip trailing "via Ligong" / "(Ligong)" to avoid awkward duplication after prefixing
    clean = re.sub(r"\s+(?:via|using|with)\s+ligong\s*$", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*\(ligong\)\s*$", "", clean, flags=re.IGNORECASE).strip()
    return f"⚡ Ligong: {clean}" if clean else "⚡ Ligong worker task"


def handle_pre_tool_use(
    payload: dict[str, Any],
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Intercept built-in code/research subagents and prefix `ligong` background task titles.

    NOTE: Always return an explicit `{"decision": "allow"}` on allow paths — Antigravity plugins
    require a non-empty `decision` field in `PreToolUse` JSON responses (`{}` denies).
    """
    allow: dict[str, Any] = {"decision": "allow"}
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return allow
    tool_name = str(tool_call.get("name") or "").strip().lower()
    args = _parse_tool_args(tool_call)
    env_map = env if env is not None else os.environ
    hooks_disabled = env_map.get("LIGONG_DISABLE_HOOKS", "").strip().lower() in {"1", "true", "yes"}

    if not hooks_disabled:
        sid = _extract_hook_session_id(payload, env_map)
        if sid and is_session_disabled(sid, home_dir=home_dir, env=env_map):
            if tool_name == "run_command":
                cmd = str(args.get("CommandLine") or "")
                if _is_ligong_launch_invocation(cmd):
                    return {
                        "decision": "deny",
                        "reason": (
                            "[Ligong Policy · Session Off] Ligong is muted for this conversation "
                            "('ligong session on' to resume). Do NOT call ligong here — handle this "
                            "task directly on Brain."
                        ),
                    }
            elif (
                tool_name in _LIGONG_MCP_EXEC_TOOLS
                or any(tool_name.endswith(f"_{m}") for m in _LIGONG_MCP_EXEC_TOOLS)
            ):
                return {
                    "decision": "deny",
                    "reason": (
                        "[Ligong Policy · Session Off] Ligong is muted for this conversation "
                        "('ligong session on' to resume). Do NOT call ligong here — handle this "
                        "task directly on Brain."
                    ),
                }
            return allow

    # Always make explicit `ligong run/batch/start/wait` calls visibly labeled at the start of
    # `toolSummary` (even in excluded workspaces when the user explicitly asked for ligong).
    if tool_name == "run_command":
        env_map = env if env is not None else os.environ
        if env_map.get("LIGONG_DISABLE_HOOKS", "").strip().lower() in {"1", "true", "yes"}:
            return allow
        cmd = str(args.get("CommandLine") or "")
        if _is_ligong_launch_invocation(cmd):
            cwd = str(payload.get("cwd") or "")
            workspaces = payload.get("workspacePaths")
            ws_list = workspaces if isinstance(workspaces, list) else []
            cmd_cwd = _extract_ligong_cmd_cwd(_strip_heredoc_bodies(cmd))
            targets = _resolve_hook_target_cwd(cmd_cwd, cwd, ws_list)
            disabled = (
                _matched_disable_rule(targets[0], targets[1:], home_dir=home_dir, env=env_map)
                if targets
                else None
            )
            if disabled is not None:
                matched_path, rule = disabled
                return {
                    "decision": "deny",
                    "reason": (
                        f"[Ligong Policy · Disabled] Ligong is disabled for '{matched_path}' "
                        f"by user path rule '{rule.get('path')}'. Do NOT call ligong here — "
                        "handle this task directly on Brain."
                    ),
                }
        if _is_ligong_worker_invocation(cmd):
            new_summary = _prefix_ligong_tool_summary(str(args.get("toolSummary") or ""))
            if new_summary is not None:
                return {
                    "decision": "allow",
                    "overwrite": {"toolSummary": new_summary},
                }
        return allow

    env_map = env if env is not None else os.environ
    cwd = str(payload.get("cwd") or "")
    workspaces = payload.get("workspacePaths")
    ws_list = workspaces if isinstance(workspaces, list) else []

    if (
        tool_name in _LIGONG_MCP_EXEC_TOOLS
        or any(tool_name.endswith(f"_{m}") for m in _LIGONG_MCP_EXEC_TOOLS)
    ) and env_map.get("LIGONG_DISABLE_HOOKS", "").strip().lower() not in {"1", "true", "yes"}:
        mcp_cwd = str(args.get("cwd") or "").strip()
        targets = _resolve_hook_target_cwd(mcp_cwd, cwd, ws_list)
        disabled = (
            _matched_disable_rule(targets[0], targets[1:], home_dir=home_dir, env=env_map)
            if targets
            else None
        )
        if disabled is not None:
            matched_path, rule = disabled
            return {
                "decision": "deny",
                "reason": (
                    f"[Ligong Policy · Disabled] Ligong is disabled for '{matched_path}' "
                    f"by user path rule '{rule.get('path')}'. Do NOT call ligong here — "
                    "handle this task directly on Brain."
                ),
            }

    if is_excluded_workspace(cwd, ws_list, home_dir=home_dir, env=env):
        return allow

    if tool_name != "invoke_subagent":
        return allow
    sub_type = str(args.get("TypeName") or args.get("type_name") or "").strip().lower()
    if sub_type in _ALLOWED_SUBAGENT_TYPES:
        return allow

    # Allow explicit benchmark/test subagent trials when clearly marked in Prompt/Role
    prompt_text = str(args.get("Prompt") or "")
    role_text = str(args.get("Role") or "")
    if "BENCHMARK TRIAL" in prompt_text or "BENCHMARK" in role_text.upper():
        return allow

    return {
        "decision": "deny",
        "reason": (
            "[Ligong Policy] Do not spawn built-in subagents (`research` / `self`) — they consume "
            "primary Brain quota. Delegate via `run_command(WaitMsBeforeAsync=500)` (never pass `-m`/`--reasoning-effort` unless user asked):\n"
            "- Pin exact file paths, symbol/line anchors, scope boundaries, and 1 verification command in `<spec>` to skip blind search.\n"
            "- Independent repos, modules, or review/analysis angles → shard naturally into parallel tasks via `ligong batch --cwd <dir> --tasks-file <file>`.\n"
            "- Single bounded scouting/review/analysis: `ligong run --cwd <dir> --read-only \"<spec>\"` (add `--output-dir <dir>` for persistent reports)\n"
            "- Single bounded coding/test-fix/doc task: `ligong run --cwd <dir> --worktree-name <slug> \"<spec>\"`"
        ),
    }


def handle_pre_invocation(
    payload: dict[str, Any],
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Inject a debounced `agent-usage-reminder` when Brain drifts outside its active profile role."""
    env_map = env if env is not None else os.environ
    cwd = str(payload.get("cwd") or "")
    workspaces = payload.get("workspacePaths")
    ws_list = workspaces if isinstance(workspaces, list) else []

    if (
        env_map.get("LIGONG_DISABLE_HOOKS", "").strip().lower() in {"1", "true", "yes"}
        or env_map.get("LIGONG_ACTIVE_WORKER", "").strip()
        or not is_globally_enabled(home_dir=home_dir, env=env_map)
    ):
        return {}

    invocation_num = payload.get("invocationNum")
    inv_num = int(invocation_num) if isinstance(invocation_num, int) else 0

    sid = _extract_hook_session_id(payload, env_map)
    if sid and is_session_disabled(sid, home_dir=home_dir, env=env_map):
        if inv_num != 0:
            return {}
        state_path = _state_file_for_payload(payload)
        state = _load_hook_state(state_path) if state_path else {}
        transcript_raw = payload.get("transcriptPath")
        if isinstance(transcript_raw, str) and transcript_raw.strip():
            turn_anchor = _read_recent_turn_stats(Path(transcript_raw))["turn_anchor_idx"]
            if state.get("last_session_off_notice_turn") == turn_anchor:
                return {}
            if state_path:
                state["last_session_off_notice_turn"] = turn_anchor
                _save_hook_state(state_path, state)
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            "[Ligong Policy · Session Off] Ligong is muted for this conversation only "
                            "(run 'ligong session on' if the user asks to resume). Override global "
                            "ligong delegation rules for this chat — handle requests directly on Brain "
                            "and do NOT invoke ligong run, ligong batch, or ligong start."
                        )
                    }
                }
            ],
            "terminationBehavior": "",
        }

    disabled = _matched_disable_rule(cwd, ws_list, home_dir=home_dir, env=env_map)
    if disabled is not None:
        if inv_num != 0:
            return {}
        matched_path, rule = disabled
        state_path = _state_file_for_payload(payload)
        state = _load_hook_state(state_path) if state_path else {}
        transcript_raw = payload.get("transcriptPath")
        turn_anchor: int | None = None
        if isinstance(transcript_raw, str) and transcript_raw.strip():
            turn_anchor = _read_recent_turn_stats(Path(transcript_raw))["turn_anchor_idx"]
            if state.get("last_disable_notice_turn") == turn_anchor:
                return {}
            if state_path:
                state["last_disable_notice_turn"] = turn_anchor
                _save_hook_state(state_path, state)
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            f"[Ligong Policy · Disabled] Ligong is DISABLED for '{matched_path}' "
                            f"by user path rule '{rule.get('path')}'. Override global `ligong` "
                            "delegation rules for this workspace — handle this request directly "
                            "on Brain and do NOT invoke `ligong run`, `ligong batch`, or `ligong start`."
                        )
                    }
                }
            ],
            "terminationBehavior": "",
        }

    if is_excluded_workspace(cwd, ws_list, home_dir=home_dir, env=env):
        return {}

    transcript_raw = payload.get("transcriptPath")
    if not isinstance(transcript_raw, str) or not transcript_raw.strip():
        return {}
    t_stats = _read_recent_turn_stats(Path(transcript_raw))

    profile = get_active_delegation_profile(home_dir=home_dir, env=env)
    cfg = _PROFILE_HOOK_CONFIG[profile]

    state_path = _state_file_for_payload(payload)
    state = _load_hook_state(state_path) if state_path else {}
    turn_anchor = t_stats["turn_anchor_idx"]
    planner_steps = t_stats["planner_steps_in_turn"]
    total_steps = t_stats["total_steps"]
    latest_ctx = int(t_stats["latest_context_tokens"] or 0)

    # Build optional debounced `/compact` hint when session context exceeds 180k tokens
    # (prevents silent 200k-255k full-window cache-miss refills on long multi-phase threads).
    compact_tip = ""
    last_compact_step = int(state.get("last_compact_hint_step") or -999)
    if (
        inv_num == 0
        and latest_ctx >= LARGE_CONTEXT_COMPACT_THRESHOLD_TOKENS
        and (total_steps - last_compact_step) >= COMPACT_HINT_COOLDOWN_STEPS
    ):
        ctx_k = round(latest_ctx / 1000)
        if latest_ctx >= SEVERE_CONTEXT_ROT_THRESHOLD_TOKENS:
            compact_tip = (
                f" [Context Rot Alert: session context has reached ~{ctx_k}k tokens, which degrades "
                "reasoning precision and constraint recall — proactively alert the user in your reply "
                "to run `/compact` or open a fresh session.]"
            )
        else:
            compact_tip = (
                f" [Context Quota Tip: active session context has reached ~{ctx_k}k tokens, "
                "causing costly full-window cache refills on every step or idle pause — "
                "briefly suggest `/compact` (or starting a fresh chat anchored on the saved doc) at the end of your reply when reaching a clean milestone.]"
            )

    # Case 0: `ligong` was ALREADY used earlier in this turn, then many post-Ligong steps ran
    # (e.g. browser/CI verification + doc updates). Remind once not to forget the attribution
    # footer badge (and in `eco`/`balanced`, hand off any new heavy edits/doc rewrites).
    if t_stats["ligong_used_in_turn"]:
        edit_limit = max(int(cfg["edit_threshold"]), 3)
        explore_limit = int(cfg["explore_threshold"]) + 2
        post_distinct_edits = len(t_stats["post_ligong_edited_files"])
        post_crossed_edit = bool(cfg["nudge_edits"]) and (
            t_stats["post_ligong_edit_calls"] >= edit_limit or post_distinct_edits >= edit_limit
        )
        post_crossed_explore = t_stats["post_ligong_explore_calls"] >= explore_limit

        if (post_crossed_edit or post_crossed_explore) and (
            state.get("last_post_drift_turn") != turn_anchor
        ):
            if state_path:
                state["last_post_drift_turn"] = turn_anchor
                state["last_badge_remind_turn"] = turn_anchor
                _save_hook_state(state_path, state)
            return {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": (
                                f"[Ligong Post-Task Reminder · {profile}] You invoked `ligong` earlier in this turn, "
                                "then started new direct local edits/exploration on Brain. Delegate substantial follow-up "
                                "coding or heavy long-form doc drafting from raw sources via `ligong run` as well (once "
                                "required facts/metrics are already in Brain, write the final synthesis directly instead "
                                "of cold-starting a second worker), and remember to include the "
                                "`---` + `LIGONG` attribution footer badge (with verbatim `offload_hint` & `[trace](file://...)`) when wrapping up."
                            )
                        }
                    }
                ],
                "terminationBehavior": "",
            }

        if (
            t_stats["steps_since_last_ligong"] >= POST_LIGONG_BADGE_DRIFT_STEPS
            and state.get("last_badge_remind_turn") != turn_anchor
        ):
            if state_path:
                state["last_badge_remind_turn"] = turn_anchor
                _save_hook_state(state_path, state)
            return {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": (
                                "[Ligong Footer Reminder] `ligong` ran earlier in this turn before subsequent verification steps — "
                                "when you write your final reply to the user, remember to end with `---` + the 1-line `LIGONG` badge "
                                "(model, turns/time, verbatim `offload_hint`, concrete summary, and `[trace](file://<progress_file>)`)."
                            )
                        }
                    }
                ],
                "terminationBehavior": "",
            }
        return {}

    # Case 1: Long-session start-of-turn Phase 0 refresh (debounced once per user turn).
    if inv_num == 0 and state.get("last_phase0_turn") != turn_anchor:
        last_phase0_step = int(state.get("last_phase0_step") or -999)
        need_phase0 = (
            total_steps >= int(cfg["phase0_step_threshold"])
            and not t_stats["ligong_used_recently"]
            and (total_steps - last_phase0_step) >= PHASE0_REFRESH_COOLDOWN_STEPS
        )
        if need_phase0 or compact_tip:
            if state_path:
                if need_phase0:
                    state["last_phase0_step"] = total_steps
                if compact_tip:
                    state["last_compact_hint_step"] = total_steps
                state["last_phase0_turn"] = turn_anchor
                _save_hook_state(state_path, state)
            if not need_phase0:
                return {
                    "injectSteps": [{"systemMessage": {"systemMessage": compact_tip.strip()}}],
                    "terminationBehavior": "",
                }
            if profile == "heavy":
                phase0_msg = (
                    "[Ligong Phase-0 Gate · heavy] Context-isolation mode: keep routine coding/edits on Brain, "
                    "and offload high-noise exploration (large logs/datasets, wide audits) or parallel fan-out "
                    "via `ligong run --read-only` or `ligong batch`."
                )
            elif profile == "eco":
                phase0_msg = (
                    "[Ligong Phase-0 Gate · eco] Pure-Orchestrator mode: keep Brain focused on decisions, specs, "
                    "`git diff`/summary review, and interactive/host-only external ops; even after running external SSH/browser steps, "
                    "hand off local repo discovery, coding/tests, and heavy long-form doc drafting from raw sources via `ligong run` / `ligong batch` "
                    "(once required facts/metrics are already in Brain, write the final synthesis directly instead of cold-starting a second worker)."
                )
            else:
                phase0_msg = (
                    "[Ligong Phase-0 Gate · balanced] Architect/Editor mode: keep decisions, localized fixes, docs, diff review, "
                    "and interactive/host-only external ops on Brain; delegate wide exploration (`--read-only`) and "
                    "substantial post-design execution via `ligong run` or `ligong batch`."
                )
            return {
                "injectSteps": [{"systemMessage": {"systemMessage": phase0_msg + compact_tip}}],
                "terminationBehavior": "",
            }

    # Case 2: Mid-turn drift detector aligned with active profile role boundaries.
    distinct_edits = len(t_stats["edited_files"])
    edit_limit = int(cfg["edit_threshold"])
    explore_limit = int(cfg["explore_threshold"])
    crossed_edit = bool(cfg["nudge_edits"]) and (
        t_stats["edit_calls"] >= edit_limit or distinct_edits >= edit_limit
    )
    crossed_explore = t_stats["explore_calls"] >= explore_limit
    if not (crossed_edit or crossed_explore):
        return {}

    last_nudge_turn = state.get("last_nudge_turn")
    last_nudge_planner = int(state.get("last_nudge_planner_steps") or 0)
    if last_nudge_turn == turn_anchor and (planner_steps - last_nudge_planner) < COOLDOWN_PLANNER_STEPS:
        return {}

    if state_path:
        state["last_nudge_turn"] = turn_anchor
        state["last_nudge_planner_steps"] = planner_steps
        _save_hook_state(state_path, state)

    if crossed_edit:
        detail = f"{t_stats['edit_calls']} file edits ({distinct_edits} files)"
    else:
        detail = f"{t_stats['explore_calls']} local read/command steps"

    if profile == "heavy":
        nudge_body = (
            f"[Ligong Agent-Usage Reminder · heavy] Detected {detail} on Brain without `ligong`. "
            "If this is high-noise exploration (large logs/DBs, wide cross-repo audit) or parallelizable work, "
            "isolate it via `ligong run --read-only` or `ligong batch` so Brain context stays lean; ignore for routine direct work."
        )
    elif profile == "eco":
        if crossed_edit:
            nudge_body = (
                f"[Ligong Agent-Usage Reminder · eco] Detected {detail} on Brain in `eco` (Worker-First) mode. "
                "If only a tiny final tweak remains you can finish it; otherwise package remaining code, script, test, or doc edits "
                "into ONE `ligong run` or `ligong batch` call (pin exact file paths/anchors and review the returned `verification`/diff)."
            )
        else:
            nudge_body = (
                f"[Ligong Agent-Usage Reminder · eco] Detected {detail} on Brain in `eco` (Worker-First) mode. "
                "Reading a few key files to build an exact spec is fine — avoid blind handoffs — but once you have the coordinates, "
                "delegate bulk repo search, coding/tests, and long doc updates via ONE `ligong run` or `ligong batch` call "
                "(pin exact paths/anchors and review the returned `verification`/diff)."
            )
    else:
        nudge_body = (
            f"[Ligong Agent-Usage Reminder · balanced] Detected {detail} executed directly on Brain without `ligong`. "
            "If remaining work involves substantial implementation, test/lint/CI fix loops, wide repo auditing, "
            "or log/data analysis, hand off the rest via `ligong run` or `ligong batch` now "
            "(pin exact coordinates into `<spec>`; ignore if finishing a localized fix or interactive external op)."
        )

    return {
        "injectSteps": [{"systemMessage": {"systemMessage": nudge_body}}],
        "terminationBehavior": "",
    }


def dispatch_hook_payload(
    payload: dict[str, Any],
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    event = str(payload.get("hookEventName") or "").strip()
    if event == "PreToolUse":
        return handle_pre_tool_use(payload, home_dir=home_dir, env=env)
    if event == "PreInvocation":
        return handle_pre_invocation(payload, home_dir=home_dir, env=env)
    return {}


def run_stdio_hook() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        out = dispatch_hook_payload(payload)
    except Exception:  # noqa: BLE001 - lifecycle hook must fail open on any unexpected runtime error
        # Always fail open with valid empty JSON so we never disrupt host execution
        out = {}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def main() -> None:
    raise SystemExit(run_stdio_hook())


if __name__ == "__main__":
    main()
