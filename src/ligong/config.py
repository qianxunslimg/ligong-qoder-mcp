from __future__ import annotations

import functools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

RECOMMENDED_QODER_VERSION = (1, 0, 47)
DEFAULT_MODEL_FALLBACK = "Auto"
DEFAULT_REASONING_EFFORT_FALLBACK = "auto"
DEFAULT_IDLE_TIMEOUT_SECONDS = 300
DEFAULT_MAX_RUNTIME_SECONDS = 3600
DEFAULT_MAX_TURNS = 240
DEFAULT_NO_EDIT_SPIN_TURNS = 160
DEFAULT_EFFICIENCY_PROMPT = (
    "Work efficiently, minimize round-trip turns, and stay strictly within the requested scope:\n"
    "1. Parallelize tool calls: whenever reading, searching, or inspecting multiple independent files or symbols, "
    "issue multiple Read/Grep tool calls together in a SINGLE turn (5-10 at once) instead of one per turn.\n"
    "2. Script bulk checks in ONE Bash call: whenever inspecting, comparing, or querying >3 files, directories, "
    "git branches/repos, URLs, SQL tables, or log files, NEVER issue separate Bash/Read calls one by one across many turns — "
    "write ONE inline `python3 -c` script or shell loop to gather all facts in a single turn.\n"
    "3. Keep stdout concise and stay in workspace: filter or aggregate command output in-script (`head`/`tail` or Python summary) "
    "so large raw output never bloats subsequent context prefill; never run recursive grep over binary, database, or archive dirs, "
    "and NEVER run filesystem-wide searches (`find /`) or scan unrelated host directories outside the target workspace unless explicitly requested.\n"
    "4. Execute directly without nested subagents or improvised builds: do NOT spawn internal Agent/Skill tools or run `git add`; "
    "start editing or writing deliverables early once target locations are confirmed, persist incremental report findings early, "
    "NEVER improvise Docker/container/cross-workspace native builds (`docker run`, full CMake/colcon/bazel builds) or hunt external "
    "directories for build toolchains unless the prompt explicitly gives that exact build command, "
    "if you encounter a genuine design ambiguity or conflicting spec/test intent after initial investigation do NOT spin endlessly in git history — finish clear items and report the exact conflict concisely for the orchestrator to decide, "
    "and stop promptly once deliverables are verified."
)

VALID_PERMISSION_MODES = {
    "default",
    "accept_edits",
    "bypass_permissions",
    "dont_ask",
    "auto",
}

VALID_PATH_RULE_ACTIONS = ("disable", "codex", "qoder")

SESSION_MUTE_TTL_SECONDS = 30 * 86400
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SESSION_ENV_VARS = (
    "ANTIGRAVITY_CONVERSATION_ID",
    "CLAUDE_SESSION_ID",
    "CODEX_THREAD_ID",
    "LIGONG_SESSION_ID",
)


def _resolve_qoder_bin() -> str:
    env_bin = os.environ.get("QODERCLI_BIN")
    if env_bin:
        return env_bin
    found = shutil.which("qodercli")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "qodercli"
    if local_bin.exists():
        return str(local_bin)
    return "qodercli"


def get_state_file_path(
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    env_map = env if env is not None else os.environ
    explicit = env_map.get("LIGONG_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    xdg = env_map.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else home / ".config"
    return base / "ligong" / "state.json"


def read_persisted_preferences(
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read user-persisted defaults (`default_backend`, `default_model`, `default_reasoning_effort`, ...)."""
    path = get_state_file_path(home_dir=home_dir, env=env)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def read_path_rules(
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Return validated per-directory routing rules from `state.json`."""
    prefs = read_persisted_preferences(home_dir=home_dir, env=env)
    raw = prefs.get("path_rules")
    if not isinstance(raw, list):
        return []
    rules: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        raw_path = item.get("path")
        raw_action = item.get("action")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        if not isinstance(raw_action, str):
            continue
        action = raw_action.strip().lower()
        if action not in VALID_PATH_RULE_ACTIONS:
            continue
        rules.append({"path": raw_path.strip(), "action": action})
    return rules


def _normalize_session_id(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    clean = raw.strip()
    if not clean or not _SESSION_ID_RE.match(clean):
        return ""
    return clean


def resolve_current_session_id(
    explicit_id: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the active conversation/session ID from an explicit value or env vars."""
    env_map = env if env is not None else os.environ
    candidates: list[Any] = [explicit_id]
    candidates.extend(env_map.get(key) for key in _SESSION_ENV_VARS)
    for raw in candidates:
        sid = _normalize_session_id(raw)
        if sid:
            return sid
    return ""


def read_disabled_sessions(
    *,
    home_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    now_ts: float | None = None,
) -> dict[str, float]:
    """Return active per-session mutes `{session_id: muted_at}` from `state.json`."""
    prefs = read_persisted_preferences(home_dir=home_dir, env=env)
    raw = prefs.get("disabled_sessions")
    if not isinstance(raw, dict):
        return {}
    now = time.time() if now_ts is None else float(now_ts)
    sessions: dict[str, float] = {}
    for key, value in raw.items():
        sid = _normalize_session_id(key)
        if not sid:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        ts = float(value)
        if not math.isfinite(ts):
            continue
        if now - ts > SESSION_MUTE_TTL_SECONDS:
            continue
        sessions[sid] = ts
    return sessions


def is_session_disabled(
    session_id: str | None,
    *,
    home_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    sid = _normalize_session_id(session_id)
    if not sid:
        return False
    return sid in read_disabled_sessions(home_dir=home_dir, env=env)


def set_session_disabled(
    session_id: str | None,
    disabled: bool,
    *,
    clear_all: bool = False,
    home_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Mute/unmute a conversation session in `state.json`, preserving all other keys."""
    state_path = get_state_file_path(home_dir=home_dir, env=env)
    state = dict(read_persisted_preferences(home_dir=home_dir, env=env))
    sid = _normalize_session_id(session_id)
    if clear_all and not disabled:
        updated: dict[str, float] = {}
    else:
        if not sid:
            raise ValueError("session_id must be 1-128 chars of [A-Za-z0-9._:-]")
        updated = read_disabled_sessions(home_dir=home_dir, env=env)
        if disabled:
            updated[sid] = time.time()
        else:
            updated.pop(sid, None)
    state["disabled_sessions"] = updated
    _atomic_write_state_json(state_path, state)
    return {
        "session_id": sid,
        "session_enabled": not (bool(sid) and sid in updated),
        "disabled_sessions": sorted(updated.keys()),
        "disabled_sessions_count": len(updated),
        "state_file": str(state_path),
    }


def _is_path_like_pattern(pattern: str) -> bool:
    return "/" in pattern or pattern.startswith("~")


def _normalize_path_pattern(pattern: str) -> str:
    clean = pattern.strip()
    if len(clean) > 1:
        stripped = clean.rstrip("/")
        clean = stripped or "/"
    return clean


def _path_patterns_equal(left: str, right: str) -> bool:
    norm_left = _normalize_path_pattern(left)
    norm_right = _normalize_path_pattern(right)
    if _is_path_like_pattern(norm_left) and _is_path_like_pattern(norm_right):
        return norm_left == norm_right
    return norm_left.casefold() == norm_right.casefold()


def match_path_rule(
    cwd: str | Path | None,
    rules: list[dict[str, str]] | None = None,
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, str] | None:
    """Return the best matching path rule for `cwd` (longest path prefix, else component name)."""
    if cwd is None or not str(cwd).strip():
        return None
    try:
        cwd_path = Path(cwd).expanduser().resolve()
    except (OSError, RuntimeError):
        return None
    if rules is None:
        rules = read_path_rules(home_dir=home_dir, env=env)
    cwd_components = {part.casefold() for part in cwd_path.parts if part not in ("", "/")}
    best_rule: dict[str, str] | None = None
    best_score: tuple[int, int] | None = None
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        raw_path = rule.get("path")
        raw_action = rule.get("action")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        if not isinstance(raw_action, str):
            continue
        action = raw_action.strip().lower()
        if action not in VALID_PATH_RULE_ACTIONS:
            continue
        pattern = _normalize_path_pattern(raw_path)
        if _is_path_like_pattern(pattern):
            try:
                rule_path = Path(pattern).expanduser().resolve()
            except (OSError, RuntimeError):
                continue
            if not (cwd_path == rule_path or cwd_path.is_relative_to(rule_path)):
                continue
            score = (1, len(str(rule_path)))
        else:
            if pattern.casefold() not in cwd_components:
                continue
            score = (0, len(pattern))
        if best_score is None or score > best_score:
            best_score = score
            best_rule = dict(rule)
            best_rule["path"] = pattern
            best_rule["action"] = action
    return best_rule


def _atomic_write_state_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as fh:
            tmp_path = Path(fh.name)
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
        tmp_path.replace(path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def upsert_path_rule(
    path_pattern: str,
    action: str,
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Add or update a per-directory routing rule while preserving all other state keys."""
    if not isinstance(path_pattern, str) or not path_pattern.strip():
        raise ValueError("path_pattern must be a non-empty string")
    if not isinstance(action, str):
        raise TypeError(
            f"Invalid path rule action {action!r}; expected one of: {', '.join(VALID_PATH_RULE_ACTIONS)}"
        )
    action_norm = action.strip().lower()
    if action_norm not in VALID_PATH_RULE_ACTIONS:
        raise ValueError(
            f"Invalid path rule action {action!r}; expected one of: {', '.join(VALID_PATH_RULE_ACTIONS)}"
        )
    normalized_path = _normalize_path_pattern(path_pattern)
    state = dict(read_persisted_preferences(home_dir=home_dir, env=env))
    existing = read_path_rules(home_dir=home_dir, env=env)
    updated: list[dict[str, str]] = []
    replaced = False
    for rule in existing:
        if not replaced and _path_patterns_equal(rule["path"], normalized_path):
            updated.append({"path": normalized_path, "action": action_norm})
            replaced = True
        else:
            updated.append(rule)
    if not replaced:
        updated.append({"path": normalized_path, "action": action_norm})
    state["path_rules"] = updated
    state_path = get_state_file_path(home_dir=home_dir, env=env)
    _atomic_write_state_json(state_path, state)
    return updated


def remove_path_rule(
    path_pattern: str,
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[bool, list[dict[str, str]]]:
    """Remove a per-directory routing rule; returns (removed, remaining_rules)."""
    if not isinstance(path_pattern, str) or not path_pattern.strip():
        raise ValueError("path_pattern must be a non-empty string")
    existing = read_path_rules(home_dir=home_dir, env=env)
    remaining = [r for r in existing if not _path_patterns_equal(r["path"], path_pattern)]
    if len(remaining) == len(existing):
        return False, existing
    state = dict(read_persisted_preferences(home_dir=home_dir, env=env))
    state["path_rules"] = remaining
    state_path = get_state_file_path(home_dir=home_dir, env=env)
    _atomic_write_state_json(state_path, state)
    return True, remaining


def _resolve_model(model: str | None) -> str | None:
    if model and model.strip():
        return model.strip()
    env_model = os.environ.get("QODER_DEFAULT_MODEL")
    if env_model is not None:
        return env_model.strip() or None
    saved = read_persisted_preferences().get("default_model")
    if isinstance(saved, str) and saved.strip():
        return saved.strip()
    return DEFAULT_MODEL_FALLBACK


def _resolve_reasoning_effort(reasoning_effort: str | None) -> str | None:
    if reasoning_effort and reasoning_effort.strip():
        return reasoning_effort.strip()
    env_effort = os.environ.get("QODER_DEFAULT_REASONING_EFFORT")
    if env_effort is not None:
        return env_effort.strip() or None
    saved = read_persisted_preferences().get("default_reasoning_effort")
    if saved is not None and isinstance(saved, str):
        val = saved.strip()
        if val.lower() in ("none", "off", "default", ""):
            return None
        return val
    return DEFAULT_REASONING_EFFORT_FALLBACK


def _resolve_int_setting(value: float | None, env_var: str, fallback: int) -> int:
    if value is not None:
        if value < 0:
            raise ValueError(f"{env_var} must be non-negative")
        return int(value)
    raw = os.environ.get(env_var, "").strip()
    if raw:
        try:
            if int(raw) >= 0:
                return int(raw)
        except ValueError:
            pass
    return fallback


def _resolve_idle_timeout(idle_timeout_seconds: float | None) -> int:
    return _resolve_int_setting(
        idle_timeout_seconds, "LIGONG_IDLE_TIMEOUT", DEFAULT_IDLE_TIMEOUT_SECONDS
    )


def _resolve_max_runtime(timeout_seconds: float | None) -> int:
    return _resolve_int_setting(timeout_seconds, "LIGONG_MAX_RUNTIME", DEFAULT_MAX_RUNTIME_SECONDS)


def _resolve_max_turns(max_turns: int | None) -> int:
    return _resolve_int_setting(max_turns, "LIGONG_MAX_TURNS", DEFAULT_MAX_TURNS)


def _resolve_no_edit_turns(no_edit_turns: int | None) -> int:
    return _resolve_int_setting(no_edit_turns, "LIGONG_NO_EDIT_TURNS", DEFAULT_NO_EDIT_SPIN_TURNS)


def parse_semver(raw: str | None) -> tuple[int, int, int] | None:
    """Extract the first major.minor.patch tuple from a CLI version string."""
    if not raw:
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", raw)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def qoder_version_warning(raw_version: str | None) -> str | None:
    """Return an upgrade warning when qodercli is older than RECOMMENDED_QODER_VERSION."""
    parsed = parse_semver(raw_version)
    if parsed is None or parsed >= RECOMMENDED_QODER_VERSION:
        return None
    min_ver = ".".join(str(x) for x in RECOMMENDED_QODER_VERSION)
    cur_ver = ".".join(str(x) for x in parsed)
    return (
        f"qodercli {cur_ver} is below recommended >= {min_ver}; "
        "unsupported flags (e.g. --no-session-persistence) will be skipped"
    )


def _qoder_supports_no_session_persistence(qbin: str, *, read_only: bool = False) -> bool:
    """Probe `qodercli --help` with a stat-keyed cache so upgrades invalidate it."""
    if os.sep not in qbin and (os.altsep is None or os.altsep not in qbin):
        resolved = shutil.which(qbin) or qbin
    else:
        resolved = qbin
    resolved_real = os.path.realpath(resolved)
    try:
        st = os.stat(resolved_real)
        dev: int | None = st.st_dev
        ino: int | None = st.st_ino
        mtime_ns: int | None = st.st_mtime_ns
        ctime_ns: int | None = st.st_ctime_ns
        size: int | None = st.st_size
    except OSError:
        dev = ino = mtime_ns = ctime_ns = size = None
    return _probe_no_session_persistence(
        resolved_real, dev, ino, mtime_ns, ctime_ns, size, read_only=read_only
    )


@functools.lru_cache(maxsize=16)
def _probe_no_session_persistence(
    qbin: str,
    dev: int | None,
    ino: int | None,
    mtime_ns: int | None,
    ctime_ns: int | None,
    size: int | None,
    *,
    read_only: bool = False,
) -> bool:
    """Probe `qodercli --help` once per binary identity to check flag support."""
    _ = (dev, ino, mtime_ns, ctime_ns, size)
    cmd = [qbin, "--help"]
    if read_only:
        bwrap = shutil.which("bwrap")
        if not bwrap:
            return False
        cmd = [
            bwrap,
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--",
            qbin,
            "--help",
        ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=False,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    output = (proc.stdout or b"") + (proc.stderr or b"")
    return re.search(rb"(?:^|[\s,])--no-session-persistence(?:\s|$|,)", output) is not None


def _build_qoder_command(
    prompt: str,
    exec_cwd: str,
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: str = "bypass_permissions",
    resume_session_id: str | None = None,
    append_system_prompt: str | None = None,
    strict_mcp_config: bool = True,
    read_only: bool = False,
    output_format: str = "stream-json",
) -> list[str]:
    if permission_mode not in VALID_PERMISSION_MODES:
        raise ValueError(
            f"Invalid permission_mode '{permission_mode}'. "
            f"Must be one of: {', '.join(sorted(VALID_PERMISSION_MODES))}"
        )

    qbin = _resolve_qoder_bin()
    cmd = [
        qbin,
        "-p",
        "-o",
        output_format,
        "-w",
        exec_cwd,
        "--permission-mode",
        permission_mode,
    ]
    if strict_mcp_config:
        cmd.append("--strict-mcp-config")
    if os.environ.get("LIGONG_ALLOW_NESTED") != "1":
        cmd.extend(["--disallowed-tools", "Agent,Skill"])
    if read_only and not resume_session_id and _qoder_supports_no_session_persistence(
        qbin, read_only=read_only
    ):
        cmd.append("--no-session-persistence")
    if model:
        cmd.extend(["-m", model])
    if reasoning_effort and reasoning_effort.strip().lower() not in ("auto", "default"):
        cmd.extend(["--reasoning-effort", reasoning_effort.strip()])
    if resume_session_id:
        cmd.extend(["-r", resume_session_id])

    combined_sys = DEFAULT_EFFICIENCY_PROMPT
    if append_system_prompt and append_system_prompt.strip():
        combined_sys = f"{DEFAULT_EFFICIENCY_PROMPT}\n\n{append_system_prompt.strip()}"
    cmd.extend(["--append-system-prompt", combined_sys])

    cmd.extend(["--", prompt])
    return cmd


def trace_enabled() -> bool:
    return os.environ.get("LIGONG_TRACE", "1").strip().lower() not in ("0", "no", "false")


def check_recursion_guard() -> None:
    """Prevent accidental nested Ligong worker recursion unless explicitly opted in."""
    if os.environ.get("LIGONG_WORKER") == "1" and os.environ.get("LIGONG_ALLOW_NESTED") != "1":
        parent = os.environ.get("LIGONG_WORKER_BACKEND", "worker")
        raise RuntimeError(
            f"Refusing nested ligong invocation inside an active Ligong {parent} worker "
            "(set LIGONG_ALLOW_NESTED=1 to override)."
        )


def read_only_command(
    cmd: list[str],
    *,
    cwd: str | None = None,
    output_dir: str | None = None,
    backend_binds: list[str] | None = None,
) -> list[str]:
    """Give the worker a private home and /tmp. Only a dedicated report directory persists."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("--read-only requires bubblewrap (bwrap). Refusing an unprotected run.")
    work = Path(cwd or os.getcwd()).resolve()
    root = next((d for d in (work, *work.parents) if (d / ".git").exists()), work)
    private = Path("/dev/shm/ligong-home")
    tmp = Path("/tmp")
    if root == tmp or root.is_relative_to("/dev/shm"):
        raise ValueError("Choose a specific project directory outside the private runtime mounts")
    args = [
        bwrap,
        "--die-with-parent",
        "--unshare-pid",
        "--new-session",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/dev/shm",
        "--tmpfs",
        "/tmp",
        "--perms",
        "0700",
        "--dir",
        str(private),
        "--dir",
        str(private / ".config"),
        "--dir",
        str(private / ".cache"),
        "--dir",
        str(private / ".local/share"),
        "--dir",
        str(private / ".local/state"),
        "--dir",
        str(private / "runtime"),
        "--setenv",
        "HOME",
        str(private),
        "--setenv",
        "XDG_CONFIG_HOME",
        str(private / ".config"),
        "--setenv",
        "XDG_CACHE_HOME",
        str(private / ".cache"),
        "--setenv",
        "XDG_DATA_HOME",
        str(private / ".local/share"),
        "--setenv",
        "XDG_STATE_HOME",
        str(private / ".local/state"),
        "--setenv",
        "XDG_RUNTIME_DIR",
        str(private / "runtime"),
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "TMP",
        "/tmp",
        "--setenv",
        "TEMP",
        "/tmp",
        "--setenv",
        "GIT_OPTIONAL_LOCKS",
        "0",
        "--unsetenv",
        "LIGONG_OUTPUT_DIR",
    ]
    # Re-expose inputs hidden by the private /tmp, including a test/venv executable.
    executable = Path(shutil.which(cmd[0]) or cmd[0]).absolute()
    inputs = [root, Path(sys.prefix), executable]
    if (root / ".git").is_file():
        gitdir = (root / ".git").read_text().removeprefix("gitdir: ").strip()
        admin = (root / gitdir).resolve()
        common = admin / "commondir"
        if common.is_file():
            inputs.append((admin / common.read_text().strip()).resolve())
        else:
            inputs.append(admin)
    for source in inputs:
        if source != tmp and source.is_relative_to(tmp) and source.exists():
            args += ["--ro-bind", str(source), str(source)]
    if backend_binds is None:
        from .backends.qoder import QoderBackend

        backend_binds = QoderBackend().readonly_home_binds(private)
    args += backend_binds
    if output_dir:
        output = Path(output_dir).expanduser().resolve()
        if (
            output.is_relative_to(root)
            or root.is_relative_to(output)
            or output.is_relative_to("/dev/shm")
            or output.is_relative_to(Path.home() / ".qoder")
            or output.is_relative_to(Path.home() / ".codex")
        ):
            raise ValueError(
                "--output-dir must be a dedicated directory outside the project and runtime"
            )
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(output.iterdir()):
            raise ValueError("--output-dir must be empty")
        args += ["--bind", str(output), str(output), "--setenv", "LIGONG_OUTPUT_DIR", str(output)]
    return [*args, "--chdir", str(work), "--", *cmd]
