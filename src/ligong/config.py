from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys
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


@functools.lru_cache(maxsize=8)
def _qoder_supports_no_session_persistence(qbin: str) -> bool:
    """Probe `qodercli --help` once per binary path to check flag support."""
    try:
        proc = subprocess.run(
            [qbin, "--help"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "--no-session-persistence" in (proc.stdout + proc.stderr)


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
    if read_only and not resume_session_id and _qoder_supports_no_session_persistence(qbin):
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
