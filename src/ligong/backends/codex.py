from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

from ..config import (
    DEFAULT_EFFICIENCY_PROMPT,
    VALID_PERMISSION_MODES,
    read_persisted_preferences,
    trace_enabled,
)
from ..events import is_mutating_shell_command
from ..jobs import append_progress_entry
from ..tasks import _emit_task_event, _write_task_meta

if TYPE_CHECKING:
    from ..tasks import TaskRecord

_CODEX_RO_FILES = (
    "auth.json",
    ".cockpit_codex_auth.json",
    "config.toml",
    "installation_id",
    "version.json",
    "models_cache.json",
)

_CODEX_EVENT_TYPES = frozenset(
    {
        "thread.started",
        "turn.started",
        "turn.completed",
        "turn.failed",
        "item.started",
        "item.updated",
        "item.completed",
        "error",
    }
)

def resolve_codex_bin() -> str:
    env_bin = os.environ.get("CODEX_BIN", "").strip()
    if env_bin:
        return env_bin
    found = shutil.which("codex")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "codex"
    if local_bin.exists():
        return str(local_bin)
    return "codex"


def _codex_home() -> Path:
    env_home = os.environ.get("CODEX_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".codex"


def _load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _resolve_git_worktree_common_root(git_entry: Path) -> Path | None:
    """If `.git` is a gitdir pointer file (e.g. a worktree), return the main repository root."""
    if not git_entry.is_file():
        return None
    try:
        first_line = git_entry.read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    if not first_line.startswith("gitdir:"):
        return None
    raw_gitdir = first_line[len("gitdir:") :].strip()
    if not raw_gitdir:
        return None
    gitdir = Path(raw_gitdir)
    if not gitdir.is_absolute():
        gitdir = (git_entry.parent / gitdir).resolve()
    else:
        gitdir = gitdir.resolve()
    commondir_file = gitdir / "commondir"
    if commondir_file.is_file():
        try:
            rel_common = commondir_file.read_text(encoding="utf-8").strip()
            common_git = (gitdir / rel_common).resolve()
            return common_git.parent
        except OSError:
            return None
    return gitdir.parent


def _project_is_trusted(work: Path, projects_cfg: Any) -> bool:
    """Mirror Codex's project trust lookup (including git repo root and worktree common root)."""
    if not isinstance(projects_cfg, dict) or not projects_cfg:
        return False
    trust_by_path: dict[Path, str] = {}
    for raw_key, entry in projects_cfg.items():
        if not isinstance(raw_key, str) or not isinstance(entry, dict):
            continue
        level = entry.get("trust_level")
        if not isinstance(level, str):
            continue
        try:
            trust_by_path[Path(raw_key).expanduser().resolve()] = level
        except OSError:
            continue

    candidates: list[Path] = []
    for parent in (work, *work.parents):
        candidates.append(parent)
        git_entry = parent / ".git"
        if git_entry.exists():
            common_root = _resolve_git_worktree_common_root(git_entry)
            if common_root is not None and common_root not in candidates:
                candidates.append(common_root)
            break

    for path in candidates:
        level = trust_by_path.get(path)
        if level is not None:
            return level == "trusted"
    return False


def _kill_process_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _parse_mcp_list_json(raw_stdout: str) -> list[str] | None:
    if not raw_stdout.strip():
        return None
    try:
        parsed = json.loads(raw_stdout)
    except ValueError:
        return None
    if not isinstance(parsed, list):
        return None
    names: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            return None
        if name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _query_codex_mcp_names(
    codex_bin: str, exec_cwd: str, *, timeout: float = 3.0
) -> list[str] | None:
    """Ask the real Codex CLI which MCP servers are active for (CODEX_HOME, exec_cwd)."""
    if Path(codex_bin).name != "codex":
        return None
    cwd_path = Path(exec_cwd).expanduser()
    if not cwd_path.is_dir():
        return None
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            [codex_bin, "mcp", "list", "--json"],
            cwd=str(cwd_path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        stdout, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if proc is not None:
            _kill_process_group(proc.pid)
            try:
                proc.wait(timeout=1.0)
            except (OSError, subprocess.SubprocessError):
                pass
        return None
    except (OSError, subprocess.SubprocessError):
        if proc is not None and proc.poll() is None:
            _kill_process_group(proc.pid)
        return None
    if proc.returncode != 0:
        return None
    return _parse_mcp_list_json(stdout)


async def _cleanup_async_probe(proc: asyncio.subprocess.Process) -> None:
    _kill_process_group(proc.pid)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None and not stream.at_eof():
            stream.feed_eof()
    wait_task = asyncio.create_task(proc.wait())
    try:
        _done, pending = await asyncio.wait({wait_task}, timeout=1.0)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    except asyncio.CancelledError:
        wait_task.cancel()
        await asyncio.gather(wait_task, return_exceptions=True)
        raise


async def _query_codex_mcp_names_async(
    codex_bin: str,
    exec_cwd: str,
    *,
    timeout: float = 3.0,
    deadline: float | None = None,
) -> list[str] | None:
    """Non-blocking asyncio variant of `_query_codex_mcp_names` with process-group cleanup."""

    def _remaining() -> float:
        rem = timeout
        if deadline is not None:
            rem = min(rem, deadline - time.monotonic())
        return rem

    if _remaining() <= 0 or Path(codex_bin).name != "codex":
        return None
    cwd_path = Path(exec_cwd).expanduser()
    if not await asyncio.to_thread(cwd_path.is_dir):
        return None
    if _remaining() <= 0:
        return None
    proc: asyncio.subprocess.Process | None = None
    comm_task: asyncio.Task[tuple[bytes, bytes]] | None = None
    try:
        spawn_task = asyncio.create_task(
            asyncio.create_subprocess_exec(
                codex_bin,
                "mcp",
                "list",
                "--json",
                cwd=str(cwd_path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        )
        try:
            proc = await asyncio.shield(spawn_task)
        except asyncio.CancelledError:
            def _kill_late_spawn(fut: asyncio.Task[asyncio.subprocess.Process]) -> None:
                if not fut.cancelled() and fut.exception() is None:
                    _kill_process_group(fut.result().pid)

            spawn_task.add_done_callback(_kill_late_spawn)
            if spawn_task.done() and not spawn_task.cancelled() and spawn_task.exception() is None:
                await _cleanup_async_probe(spawn_task.result())
            else:
                try:
                    _done, _pending = await asyncio.wait({spawn_task}, timeout=1.0)
                    if spawn_task.done() and not spawn_task.cancelled() and spawn_task.exception() is None:
                        await _cleanup_async_probe(spawn_task.result())
                except asyncio.CancelledError:
                    pass
            raise

        comm_timeout = _remaining()
        if comm_timeout <= 0:
            await _cleanup_async_probe(proc)
            return None

        comm_task = asyncio.create_task(proc.communicate())
        _done, pending = await asyncio.wait({comm_task}, timeout=comm_timeout)
        if pending:
            comm_task.cancel()
            await _cleanup_async_probe(proc)
            await asyncio.gather(comm_task, return_exceptions=True)
            return None
        stdout_bytes, _ = comm_task.result()
    except asyncio.CancelledError:
        if comm_task is not None and not comm_task.done():
            comm_task.cancel()
        if proc is not None:
            try:
                await _cleanup_async_probe(proc)
            except asyncio.CancelledError:
                _kill_process_group(proc.pid)
        if comm_task is not None:
            await asyncio.gather(comm_task, return_exceptions=True)
        raise
    except OSError:
        if proc is not None:
            await _cleanup_async_probe(proc)
        return None
    if proc.returncode != 0:
        return None
    return _parse_mcp_list_json(stdout_bytes.decode("utf-8", errors="replace"))


def _collect_static_mcp_context(exec_cwd: str) -> tuple[dict[str, Any], list[Path], Path | None, bool]:
    user_cfg_path = _codex_home() / "config.toml"
    user_data = _load_toml(user_cfg_path)
    system_cfg_path = Path("/etc/codex/config.toml")
    project_cfg_paths: list[Path] = []
    work: Path | None = None
    try:
        work = Path(exec_cwd).expanduser().resolve()
        for parent in (work, *work.parents):
            cfg = parent / ".codex" / "config.toml"
            if cfg.is_file():
                project_cfg_paths.append(cfg)
            if (parent / ".git").exists():
                break
    except OSError:
        work = None
    should_probe = (
        bool(project_cfg_paths)
        or system_cfg_path.is_file()
        or isinstance(user_data.get("mcp_servers"), dict)
    )
    return user_data, project_cfg_paths, work, should_probe


def _extract_static_mcp_names(
    user_data: dict[str, Any], project_cfg_paths: list[Path], work: Path | None
) -> list[str]:
    system_cfg_path = Path("/etc/codex/config.toml")
    configs_to_scan: list[dict[str, Any]] = [user_data]
    if system_cfg_path.is_file():
        configs_to_scan.append(_load_toml(system_cfg_path))
    if project_cfg_paths and work is not None and _project_is_trusted(work, user_data.get("projects")):
        for cfg in project_cfg_paths:
            configs_to_scan.append(_load_toml(cfg))

    names: list[str] = []
    seen: set[str] = set()
    for data in configs_to_scan:
        servers = data.get("mcp_servers")
        if not isinstance(servers, dict):
            continue
        for key in servers:
            if isinstance(key, str) and key and key not in seen:
                seen.add(key)
                names.append(key)
    return names


def _discover_mcp_server_names(
    exec_cwd: str,
    *,
    codex_bin: str | None = None,
    allow_runtime_probe: bool = True,
    probe_timeout: float = 3.0,
) -> list[str]:
    """Collect active MCP server names that Codex would actually load for exec_cwd."""
    user_data, project_cfg_paths, work, should_probe = _collect_static_mcp_context(exec_cwd)
    if allow_runtime_probe and codex_bin and should_probe:
        runtime_names = _query_codex_mcp_names(codex_bin, exec_cwd, timeout=probe_timeout)
        if runtime_names is not None:
            return runtime_names
    return _extract_static_mcp_names(user_data, project_cfg_paths, work)


async def _discover_mcp_server_names_async(
    exec_cwd: str,
    *,
    codex_bin: str | None = None,
    allow_runtime_probe: bool = True,
    probe_timeout: float = 3.0,
    deadline: float | None = None,
) -> list[str]:
    """Async non-blocking variant of `_discover_mcp_server_names`."""
    user_data, project_cfg_paths, work, should_probe = await asyncio.to_thread(
        _collect_static_mcp_context, exec_cwd
    )
    if allow_runtime_probe and codex_bin and should_probe:
        effective_timeout = probe_timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return await asyncio.to_thread(
                    _extract_static_mcp_names, user_data, project_cfg_paths, work
                )
            effective_timeout = min(effective_timeout, remaining)
        runtime_names = await _query_codex_mcp_names_async(
            codex_bin, exec_cwd, timeout=effective_timeout, deadline=deadline
        )
        if runtime_names is not None:
            return runtime_names
    return await asyncio.to_thread(_extract_static_mcp_names, user_data, project_cfg_paths, work)


def _format_mcp_disable_override(server_names: list[str]) -> str:
    """Format an inline TOML table override that disables every named MCP server (including dotted names)."""
    entries = ", ".join(f"{json.dumps(name)}={{enabled=false}}" for name in server_names)
    return f"mcp_servers={{{entries}}}"


def _compose_codex_prompt(prompt: str, append_system_prompt: str | None) -> str:
    preamble_parts = [
        DEFAULT_EFFICIENCY_PROMPT,
        "You are running inside a Ligong worker subprocess. Execute the task directly and do NOT invoke `ligong` or spawn nested Ligong workers.",
    ]
    if append_system_prompt and append_system_prompt.strip():
        preamble_parts.append(append_system_prompt.strip())
    preamble = "\n".join(preamble_parts)
    return f"[Worker Constraints]\n{preamble}\n\n[Task]\n{prompt}"


def _compose_resume_prompt(prompt: str, append_system_prompt: str | None) -> str:
    if append_system_prompt and append_system_prompt.strip():
        return f"[Additional Constraints]\n{append_system_prompt.strip()}\n\n{prompt}"
    return prompt


class CodexBackend:
    """Backend adapter for local `codex exec --json`."""

    name = "codex"

    def resolve_bin(self) -> str:
        return resolve_codex_bin()

    def resolve_model(self, model: str | None) -> str | None:
        if model and model.strip():
            return model.strip()
        env_model = os.environ.get("LIGONG_CODEX_MODEL")
        if env_model is not None:
            return env_model.strip() or None
        saved = read_persisted_preferences().get("codex_model")
        if isinstance(saved, str) and saved.strip():
            return saved.strip()
        return None

    def resolve_reasoning_effort(self, effort: str | None) -> str | None:
        if effort and effort.strip():
            return effort.strip()
        env_effort = os.environ.get("LIGONG_CODEX_REASONING_EFFORT")
        if env_effort is not None:
            return env_effort.strip() or None
        saved = read_persisted_preferences().get("codex_reasoning_effort")
        if isinstance(saved, str) and saved.strip():
            val = saved.strip()
            return None if val.lower() in ("none", "off", "default") else val
        return None

    def _assemble_command(
        self,
        codex_bin: str,
        prompt: str,
        exec_cwd: str,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: str = "bypass_permissions",
        resume_session_id: str | None = None,
        append_system_prompt: str | None = None,
        mcp_names: list[str] | None = None,
        read_only: bool = False,
    ) -> list[str]:
        mcp_disable_args: list[str] = []
        if mcp_names:
            mcp_disable_args.extend(["-c", _format_mcp_disable_override(mcp_names)])

        if resume_session_id:
            full_prompt = _compose_resume_prompt(prompt, append_system_prompt)
            cmd = [codex_bin, "exec", "resume", "--json", "--skip-git-repo-check"]
            if read_only:
                cmd.extend(["--ephemeral", "--dangerously-bypass-approvals-and-sandbox"])
            elif permission_mode == "bypass_permissions":
                cmd.append("--dangerously-bypass-approvals-and-sandbox")
            elif permission_mode in ("accept_edits", "auto", "dont_ask"):
                cmd.extend(["-c", 'sandbox_mode="workspace-write"'])
            else:
                cmd.extend(["-c", 'sandbox_mode="read-only"'])
            cmd.extend(mcp_disable_args)
            if model:
                cmd.extend(["-m", model])
            if reasoning_effort and reasoning_effort.strip().lower() not in ("auto", "default"):
                cmd.extend(["-c", f"model_reasoning_effort={json.dumps(reasoning_effort.strip())}"])
            cmd.extend(["--", resume_session_id, full_prompt])
            return cmd

        full_prompt = _compose_codex_prompt(prompt, append_system_prompt)
        cmd = [codex_bin, "exec", "--json", "--skip-git-repo-check", "-C", exec_cwd]
        if read_only:
            # Outer bwrap enforces kernel read-only; disable inner sandbox to avoid nested namespace errors.
            cmd.extend(["--ephemeral", "--dangerously-bypass-approvals-and-sandbox"])
        elif permission_mode == "bypass_permissions":
            cmd.append("--dangerously-bypass-approvals-and-sandbox")
        elif permission_mode in ("accept_edits", "auto", "dont_ask"):
            cmd.extend(["--sandbox", "workspace-write"])
        else:
            cmd.extend(["--sandbox", "read-only"])

        cmd.extend(mcp_disable_args)
        if model:
            cmd.extend(["-m", model])
        if reasoning_effort and reasoning_effort.strip().lower() not in ("auto", "default"):
            cmd.extend(["-c", f"model_reasoning_effort={json.dumps(reasoning_effort.strip())}"])

        cmd.extend(["--", full_prompt])
        return cmd

    def build_command(
        self,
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
    ) -> list[str]:
        if permission_mode not in VALID_PERMISSION_MODES:
            raise ValueError(
                f"Invalid permission_mode '{permission_mode}'. "
                f"Must be one of: {', '.join(sorted(VALID_PERMISSION_MODES))}"
            )
        codex_bin = self.resolve_bin()
        mcp_names = (
            _discover_mcp_server_names(
                exec_cwd,
                codex_bin=codex_bin,
                allow_runtime_probe=not read_only,
            )
            if strict_mcp_config
            else None
        )
        return self._assemble_command(
            codex_bin,
            prompt,
            exec_cwd,
            model=model,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            resume_session_id=resume_session_id,
            append_system_prompt=append_system_prompt,
            mcp_names=mcp_names,
            read_only=read_only,
        )

    async def build_command_async(
        self,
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
        probe_timeout: float = 3.0,
        deadline: float | None = None,
    ) -> list[str]:
        if permission_mode not in VALID_PERMISSION_MODES:
            raise ValueError(
                f"Invalid permission_mode '{permission_mode}'. "
                f"Must be one of: {', '.join(sorted(VALID_PERMISSION_MODES))}"
            )
        codex_bin = await asyncio.to_thread(self.resolve_bin)
        mcp_names = (
            await _discover_mcp_server_names_async(
                exec_cwd,
                codex_bin=codex_bin,
                allow_runtime_probe=not read_only,
                probe_timeout=probe_timeout,
                deadline=deadline,
            )
            if strict_mcp_config
            else None
        )
        return self._assemble_command(
            codex_bin,
            prompt,
            exec_cwd,
            model=model,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            resume_session_id=resume_session_id,
            append_system_prompt=append_system_prompt,
            mcp_names=mcp_names,
            read_only=read_only,
        )

    def readonly_home_binds(self, private_home: Path) -> list[str]:
        target_dir = private_home / ".codex"
        args: list[str] = [
            "--dir",
            str(target_dir),
            "--setenv",
            "CODEX_HOME",
            str(target_dir),
        ]
        # Mount ONLY auth/config files read-only; omit sessions, logs, plugins, and AGENTS.md
        # so the worker neither leaks history nor triggers recursive delegation rules.
        src_dir = _codex_home()
        for name in _CODEX_RO_FILES:
            source = src_dir / name
            if source.exists():
                args += ["--ro-bind", str(source), str(target_dir / name)]
        return args

    def ingest_event(self, record: TaskRecord, obj: dict[str, Any]) -> bool:
        etype = obj.get("type")
        if etype not in _CODEX_EVENT_TYPES:
            return False

        record.last_event_at = time.monotonic()
        record.last_event_ts = time.time()

        if etype == "thread.started":
            tid = obj.get("thread_id")
            if isinstance(tid, str) and tid and not record.session_id:
                record.session_id = tid
            record.last_activity = "initialized"
            _write_task_meta(record)
            return True

        if etype == "turn.started":
            _write_task_meta(record)
            return True

        if etype in ("item.started", "item.updated"):
            item = obj.get("item")
            if isinstance(item, dict):
                itype = item.get("type")
                if itype in ("command_execution", "mcp_tool_call", "file_change"):
                    raw_id = item.get("id")
                    item_id = (
                        str(raw_id)
                        if raw_id is not None
                        else f"__anon__:{itype}:{record.turns_completed}"
                    )
                    record._active_tool_ids.add(item_id)
                    record.in_tool_call = True
                    if trace_enabled():
                        detail = str(item.get("command") or item.get("tool") or itype)[:60]
                        if itype == "command_execution":
                            label = f"Bash({detail})"
                        elif itype == "file_change":
                            label = "Edit"
                        else:
                            label = f"MCP({detail})"
                    else:
                        label = "tool call"
                    record.last_activity = f"turn {record.turns_completed + 1}: tool:{label}"
                    _write_task_meta(record)
            return True

        if etype == "item.completed":
            item = obj.get("item")
            if not isinstance(item, dict):
                return True
            itype = item.get("type")
            thinking: str | None = None
            text: str | None = None
            tools: list[str] = []
            activity: str | None = None

            def _finish_tool_item() -> None:
                raw_id = item.get("id")
                if raw_id is not None:
                    record._active_tool_ids.discard(str(raw_id))
                elif record._active_tool_ids:
                    match = next(
                        (tid for tid in record._active_tool_ids if tid.startswith(f"__anon__:{itype}:")),
                        None,
                    )
                    if match is not None:
                        record._active_tool_ids.discard(match)
                record.in_tool_call = bool(record._active_tool_ids)

            if itype == "reasoning":
                raw_t = item.get("text")
                if isinstance(raw_t, str) and raw_t.strip():
                    thinking = raw_t.strip()
                    activity = f"thinking:{thinking.replace(chr(10), ' ')[:100]}"
            elif itype == "command_execution":
                _finish_tool_item()
                raw_cmd = str(item.get("command") or "")
                if is_mutating_shell_command(raw_cmd):
                    record.write_tool_calls += 1
                cmd = raw_cmd[:60]
                tool_lbl = f"Bash({cmd})" if cmd else "Bash"
                tools = [tool_lbl]
                activity = f"tool:{tool_lbl}"
            elif itype == "file_change":
                _finish_tool_item()
                record.write_tool_calls += 1
                changes = item.get("changes")
                paths: list[str] = []
                if isinstance(changes, list):
                    for ch in changes[:3]:
                        if isinstance(ch, dict) and ch.get("path"):
                            paths.append(str(ch["path"]))
                tool_lbl = f"Edit({', '.join(paths)})" if paths else "Edit"
                tools = [tool_lbl]
                activity = f"tool:{tool_lbl}"
            elif itype == "mcp_tool_call":
                _finish_tool_item()
                tool_name = str(item.get("tool") or "mcp")
                tools = [tool_name]
                activity = f"tool:{tool_name}"
            elif itype == "agent_message":
                record.in_tool_call = bool(record._active_tool_ids)
                raw_msg = item.get("text")
                if isinstance(raw_msg, str) and raw_msg.strip():
                    text = raw_msg.strip()
                    activity = f"text:{text.replace(chr(10), ' ')[:100]}"
            else:
                return True

            is_pure_thinking = bool(thinking) and not bool(tools) and not bool(text)
            if not is_pure_thinking:
                record.turns_completed += 1
            if tools:
                record.tool_calls_completed += len(tools)
            if not trace_enabled():
                activity = "tool call" if tools else ("thinking" if is_pure_thinking else "assistant")
                tools, thinking, text_for_trace = [], None, None
            else:
                text_for_trace = text

            if activity:
                record.last_activity = (
                    f"turn {record.turns_completed}: {activity}"
                    if record.turns_completed > 0
                    else activity
                )
                if tools:
                    record.tool_trace.append(record.last_activity)
                    if len(record.tool_trace) > 100:
                        record.tool_trace = record.tool_trace[-100:]
            if text:
                record.last_assistant_text = text
                if trace_enabled():
                    record.progress_notes.append(text[-6000:])
                    if len(record.progress_notes) > 40:
                        record.progress_notes = record.progress_notes[-40:]
            if record.progress_file:
                try:
                    append_progress_entry(
                        Path(record.progress_file),
                        turn=record.turns_completed,
                        activity=activity or "assistant",
                        text=text_for_trace,
                        thinking=thinking,
                    )
                except OSError:
                    pass
            _emit_task_event(
                record,
                {
                    "kind": "turn",
                    "turn": record.turns_completed,
                    "activity": activity or "assistant",
                    "thinking": thinking,
                    "text": text_for_trace,
                    "tools": tools,
                },
            )
            _write_task_meta(record)
            return True

        if etype == "turn.completed":
            record._active_tool_ids.clear()
            record.in_tool_call = False
            usage = obj.get("usage")
            if isinstance(usage, dict):
                inp = usage.get("input_tokens")
                out = usage.get("output_tokens")
                if isinstance(inp, (int, float)):
                    record.reported_input_tokens += int(inp)
                if isinstance(out, (int, float)):
                    record.reported_output_tokens += int(out)
            if not record.timeout_reason:
                if record.last_assistant_text:
                    # A completed turn with a valid assistant message supersedes transient reconnect warnings.
                    record.error = None
                    record.result = record.last_assistant_text
                record.last_activity = "finished (completed)"
            _write_task_meta(record)
            return True

        if etype == "error":
            # Transient reconnect / stream warnings (e.g. "Reconnecting... 1/2"):
            # preserve as error if the process never reaches a clean turn.completed.
            if record.timeout_reason:
                return True
            err_obj = obj.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                msg = str(err_obj["message"])
            else:
                msg = str(obj.get("message") or err_obj or "codex stream warning")
            record.error = msg
            record.last_activity = f"warning: {msg[:80]}"
            _write_task_meta(record)
            return True

        if etype == "turn.failed":
            record._active_tool_ids.clear()
            record.in_tool_call = False
            if record.timeout_reason:
                _write_task_meta(record)
                return True
            err_obj = obj.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                msg = str(err_obj["message"])
            else:
                msg = str(obj.get("message") or err_obj or "codex turn failed")
            record.error = msg
            record.result = None
            record.last_activity = "finished (failed)"
            _write_task_meta(record)
            return True

        return False
