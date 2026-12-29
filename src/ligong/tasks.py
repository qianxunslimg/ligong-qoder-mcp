from __future__ import annotations

import asyncio
import os
import re
import shlex
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_RUNTIME_SECONDS,
    DEFAULT_MAX_TURNS,
    DEFAULT_NO_EDIT_SPIN_TURNS,
    trace_enabled,
)
from .jobs import append_job_event, atomic_write_json, task_icon
from .processes import process_token
from .stats import (
    compute_offload_summary,
    estimate_tokens,
    read_antigravity_turn_info,
    read_antigravity_turn_tokens,
)
from .stats import read_antigravity_turn_tokens as _default_read_antigravity_turn_tokens

_LOCKFILE_BASENAMES = frozenset(
    {
        "uv.lock",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "cargo.lock",
        "poetry.lock",
        "go.sum",
        "composer.lock",
    }
)
_DOC_OR_LOCK_EXTENSIONS = frozenset(
    {
        ".md",
        ".rst",
        ".txt",
        ".png",
        ".jpg",
        ".svg",
        ".json",
        ".yml",
        ".yaml",
        ".toml",
        ".lock",
    }
)
_TEST_DIR_NAMES = frozenset({"tests", "test", "__tests__"})
_SECRET_PATTERNS = (
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)
_GENERIC_SECRET_PATTERN = re.compile(
    r"(?:password|api_key|secret_key|access_token)\s*[:=]\s*['\"][^'\"]{8,}['\"]"
)
_GENERIC_SECRET_SKIP_WORDS = ("example", "dummy", "placeholder", "fake", "test")
_DEBUG_PATTERNS = (
    re.compile(r"\bbreakpoint\s*\("),
    re.compile(r"\bpdb\.set_trace\s*\("),
    re.compile(r"console\.log\s*\("),
    re.compile(r"\bdebugger\s*;"),
)
_TODO_PATTERN = re.compile(r"\b(?:TODO|FIXME|HACK|XXX)\b")
_STAT_INSERTIONS_RE = re.compile(r"(\d+)\s+insertions?\(\+\)")
_STAT_DELETIONS_RE = re.compile(r"(\d+)\s+deletions?\(-\)")
_FLAG_KIND_ORDER = {"possible_secret": 0, "debug_print": 1, "todo_added": 2}


def _unquote_git_path(path: str) -> str:
    path = path.strip()
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        inner = path[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\")
    return path


def _parse_status_paths(git_status: str) -> list[str]:
    paths: list[str] = []
    for raw in git_status.splitlines():
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        tab_parts = line.split("\t")
        if len(tab_parts) >= 2 and len(tab_parts[0]) <= 4 and " " not in tab_parts[0]:
            status = tab_parts[0]
            if status[:1] in ("R", "C") and len(tab_parts) >= 3:
                candidate = tab_parts[2]
            else:
                candidate = tab_parts[1]
        else:
            if len(line) < 3:
                continue
            rest = line[3:] if line[2] in (" ", "\t") else line[2:]
            rest = rest.strip()
            if not rest:
                continue
            if " -> " in rest:
                candidate = rest.split(" -> ")[-1].strip()
            else:
                candidate = rest
        candidate = _unquote_git_path(candidate)
        if candidate and candidate != "/dev/null":
            paths.append(candidate)
    return paths


def _parse_diff_header_path(line: str) -> str | None:
    rest = line[len("diff --git ") :].strip()
    if not rest:
        return None
    if rest.startswith('"'):
        try:
            tokens = shlex.split(rest)
        except ValueError:
            return None
        if len(tokens) < 2:
            return None
        candidate = tokens[1]
    else:
        marker = " b/"
        idx = rest.find(marker)
        if idx != -1:
            candidate = rest[idx + len(marker) :]
        else:
            parts = rest.split()
            if len(parts) < 2:
                return None
            candidate = parts[-1]
    candidate = _unquote_git_path(candidate).removeprefix("b/")
    if not candidate or candidate in ("/dev/null", "dev/null"):
        return None
    return candidate


def _is_test_file(path: str) -> bool:
    normalized = path.replace("\\", "/").strip("/")
    if not normalized:
        return False
    parts = [part for part in normalized.split("/") if part]
    if any(part in _TEST_DIR_NAMES for part in parts[:-1]):
        return True
    lower = parts[-1].lower()
    if lower.startswith("test_"):
        return True
    if re.search(r"_test\.[^./]+$", lower):
        return True
    lowered_path = normalized.lower()
    return ".test." in lowered_path or ".spec." in lowered_path


def _is_lockfile(path: str) -> bool:
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in _LOCKFILE_BASENAMES or name.endswith((".min.js", ".min.css"))


def _is_source_file(path: str) -> bool:
    if _is_lockfile(path):
        return False
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    ext = os.path.splitext(name)[1].lower()
    return ext not in _DOC_OR_LOCK_EXTENSIONS


def build_verification_summary(
    git_status: str,
    git_diff: str,
    git_diff_stat: str = "",
    *,
    read_only: bool = False,
) -> dict[str, Any] | None:
    if read_only:
        return None
    git_status = git_status or ""
    git_diff = git_diff or ""
    git_diff_stat = git_diff_stat or ""
    if not git_status.strip() and not git_diff.strip() and not git_diff_stat.strip():
        return None

    changed: set[str] = set(_parse_status_paths(git_status))
    insertions = 0
    deletions = 0
    insertions_by_file: dict[str, int] = {}
    flag_counts: dict[tuple[str, str], int] = defaultdict(int)
    current_file: str | None = None

    for raw_line in git_diff.splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("diff --git "):
            parsed = _parse_diff_header_path(line)
            current_file = parsed
            if parsed:
                changed.add(parsed)
            continue
        if line.startswith(("+++ ", "--- ")):
            continue
        if line.startswith("+"):
            insertions += 1
            file_key = current_file or "unknown"
            insertions_by_file[file_key] = insertions_by_file.get(file_key, 0) + 1
            content = line[1:]
            is_test = _is_test_file(file_key)
            if not is_test:
                secret_hits = sum(
                    len(pattern.findall(content)) for pattern in _SECRET_PATTERNS
                )
                lowered = content.lower()
                if not any(word in lowered for word in _GENERIC_SECRET_SKIP_WORDS):
                    secret_hits += len(_GENERIC_SECRET_PATTERN.findall(content))
                if secret_hits:
                    flag_counts[("possible_secret", file_key)] += secret_hits
                debug_hits = sum(
                    len(pattern.findall(content)) for pattern in _DEBUG_PATTERNS
                )
                if debug_hits:
                    flag_counts[("debug_print", file_key)] += debug_hits
            todo_hits = len(_TODO_PATTERN.findall(content))
            if todo_hits:
                flag_counts[("todo_added", file_key)] += todo_hits
            continue
        if line.startswith("-"):
            deletions += 1

    if not git_diff.strip():
        insertions_match = _STAT_INSERTIONS_RE.search(git_diff_stat)
        if insertions_match:
            insertions = int(insertions_match.group(1))
        deletions_match = _STAT_DELETIONS_RE.search(git_diff_stat)
        if deletions_match:
            deletions = int(deletions_match.group(1))

    if not changed:
        for raw in git_diff_stat.splitlines():
            if " | " not in raw:
                continue
            candidate = _unquote_git_path(raw.split(" | ", 1)[0].strip())
            if candidate:
                changed.add(candidate)

    sorted_files = sorted(changed)
    file_count = len(sorted_files)
    tests_touched = any(_is_test_file(path) for path in sorted_files)
    lockfiles_touched = [path for path in sorted_files if _is_lockfile(path)]

    flags: list[str] = []
    for (kind, file_path), count in sorted(
        flag_counts.items(),
        key=lambda item: (_FLAG_KIND_ORDER.get(item[0][0], 99), item[0][1]),
    ):
        if count > 0:
            flags.append(f"{kind} ({count} in {file_path})")

    total_lines = insertions + deletions
    if total_lines >= 400 or file_count >= 8:
        flags.append(f"large_diff ({total_lines}, {file_count} files)")

    if not tests_touched:
        source_files = [path for path in sorted_files if _is_source_file(path)]
        if source_files:
            if insertions_by_file:
                source_added = sum(
                    count
                    for path, count in insertions_by_file.items()
                    if _is_source_file(path)
                )
            else:
                source_added = insertions
            if source_added >= 20:
                flags.append("no_tests_with_code_change")

    result: dict[str, Any] = {
        "file_count": file_count,
        "files": sorted_files[:30],
    }
    if file_count > 30:
        result["files_truncated"] = True
    result.update(
        {
            "insertions": insertions,
            "deletions": deletions,
            "tests_touched": tests_touched,
        }
    )
    if lockfiles_touched:
        result["lockfiles_touched"] = lockfiles_touched
    if flags:
        result["flags"] = flags[:8]
    return result


@dataclass
class TaskRecord:
    task_id: str
    prompt: str
    repo_dir: str
    exec_cwd: str
    worktree_path: str | None = None
    branch: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    base_commit: str | None = None
    review_tree: str | None = None
    diff_scope: str | None = None
    read_only: bool = False
    output_dir: str | None = None
    detached: bool = False
    is_batch: bool = False
    preexisting: set[str] = field(default_factory=set)
    finalizing: bool = False
    status: str = "running"  # running | completed | failed | timeout | cancelled
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    exit_code: int | None = None
    turns_completed: int = 0
    tool_calls_completed: int = 0
    write_tool_calls: int = 0
    last_activity: str = "starting"
    last_assistant_text: str = ""
    progress_notes: list[str] = field(default_factory=list)
    tool_trace: list[str] = field(default_factory=list)
    in_tool_call: bool = False
    last_event_at: float = field(default_factory=time.monotonic)
    last_event_ts: float = field(default_factory=time.time)
    idle_timeout_seconds: float = DEFAULT_IDLE_TIMEOUT_SECONDS
    max_runtime_seconds: float = DEFAULT_MAX_RUNTIME_SECONDS
    max_turns: int = DEFAULT_MAX_TURNS
    no_edit_turns: int = DEFAULT_NO_EDIT_SPIN_TURNS
    timeout_reason: str | None = None  # None | idle_timeout | max_runtime | max_turns | no_edit_spin
    termination_method: str | None = None  # None | sigint | sigterm | sigkill | exited
    label: str | None = None
    summary: str | None = None
    job_dir: str | None = None
    progress_file: str | None = None
    events_file: str | None = None
    result_file: str | None = None
    result: Any = None
    session_id: str | None = None
    stderr: str = ""
    raw_stdout_tail: list[str] = field(default_factory=list)
    git_status: str = ""
    git_diff_stat: str = ""
    git_diff: str = ""
    error: str | None = None
    duration_api_ms: int = 0
    context_usage_ratio: float = 0.0
    reported_input_tokens: int = 0
    reported_output_tokens: int = 0
    _proc: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _bg_task: asyncio.Task[None] | None = field(default=None, repr=False)
    _on_event: Callable[[dict[str, Any]], None] | None = field(default=None, repr=False)
    backend: str = "qoder"
    permission_mode: str = "bypass_permissions"
    worktree_reused: bool = False
    worktree_created_here: bool = False
    worktree_auto_cleaned: bool = False
    next_action: str | None = None
    _active_tool_ids: set[str] = field(default_factory=set, repr=False)
    _brain_turn_tokens: int | None = field(default=None, repr=False)
    _turn_anchor: str | None = field(default=None, repr=False)
    _brain_turn_checked: bool = field(default=False, repr=False)

    def accumulated_partial_text(self, max_chars: int = 6000) -> str:
        if self.progress_notes:
            joined = "\n\n".join(self.progress_notes)
            if len(joined) > max_chars:
                return "...\n" + joined[-max_chars:]
            return joined
        return self.last_assistant_text

    def is_session_resumable(self) -> bool:
        if self.read_only or not self.session_id:
            return False
        if self.in_tool_call:
            return False
        return self.termination_method != "sigkill"

    def build_recovery_hint(self) -> str | None:
        args = [
            "ligong",
            "run",
            "--backend",
            self.backend,
            "--permission-mode",
            self.permission_mode,
        ]
        if self.model:
            args.extend(["--model", self.model])
        if self.reasoning_effort:
            args.extend(["--reasoning-effort", self.reasoning_effort])
        args.extend(
            [
                "--cwd",
                self.exec_cwd,
                "--read-only" if self.read_only else "--no-worktree",
            ]
        )
        if self.is_session_resumable() and not self.read_only:
            args.extend(["-r", str(self.session_id)])
            prompt = "Wrap up and output the final concise report now."
        elif self.progress_file:
            prompt = (
                f"Read prior progress from {self.progress_file} "
                f"(previous run interrupted at {self.last_activity}). "
                "Finish only the remaining steps without redoing completed work."
            )
        elif self.session_id or self.last_assistant_text:
            prompt = (
                f"Previous run interrupted ({self.last_activity}). Inspect and finish remaining work."
            )
        else:
            return None
        return shlex.join([*args, prompt])

    def to_summary(self) -> dict[str, Any]:
        end = self.finished_at or time.time()
        idle_s = (
            round(max(0.0, time.monotonic() - self.last_event_at), 2)
            if self.status == "running"
            else 0.0
        )
        summary: dict[str, Any] = {
            "task_id": self.task_id,
            "status": self.status,
            "backend": self.backend,
            "permission_mode": self.permission_mode,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "repo_dir": self.repo_dir,
            "exec_cwd": self.exec_cwd,
            "worktree_path": self.worktree_path,
            "branch": self.branch,
            "base_commit": self.base_commit,
            "review_tree": self.review_tree,
            "read_only": self.read_only,
            "preexisting_files_excluded": len(self.preexisting),
            "session_id": self.session_id,
            "exit_code": self.exit_code,
            "turns_completed": self.turns_completed,
            "last_activity": self.last_activity,
            "duration_seconds": round(end - self.started_at, 2),
            "idle_seconds": idle_s,
            "error": self.error,
        }
        if self.label and self.label != self.task_id:
            summary["label"] = self.label
        if self.output_dir:
            summary["output_dir"] = self.output_dir
        if self.progress_file:
            summary["progress_file"] = self.progress_file
        if self.job_dir:
            summary["job_dir"] = self.job_dir
        if self.worktree_auto_cleaned:
            summary["worktree_auto_cleaned"] = True
        if self.next_action:
            summary["next_action"] = self.next_action
        return summary

    def to_full_dict(self) -> dict[str, Any]:
        data = self.to_summary()
        est_prompt = estimate_tokens(self.prompt)
        est_output = estimate_tokens(_output_text(self))
        usage: dict[str, Any] = {
            "reported_input_tokens": self.reported_input_tokens,
            "reported_output_tokens": self.reported_output_tokens,
            "context_usage_ratio": self.context_usage_ratio,
            "duration_api_ms": self.duration_api_ms,
            "estimated_prompt_tokens": est_prompt,
            "estimated_output_tokens": est_output,
        }
        if self.tool_calls_completed > 0:
            usage["tool_calls_completed"] = self.tool_calls_completed
        if self.status != "running" and not self._brain_turn_checked:
            # For individual subtasks inside a `ligong batch`, whole-turn Brain ratio is computed
            # once at the batch aggregate level so individual subtasks don't each compare against
            # the entire Brain turn independently; still record `turn_anchor` for deduplication.
            if read_antigravity_turn_tokens is not _default_read_antigravity_turn_tokens:
                tokens = None if self.is_batch else read_antigravity_turn_tokens(since_ts=self.started_at)
                anchor = None
            else:
                tokens, anchor = read_antigravity_turn_info(since_ts=self.started_at)
            self._brain_turn_tokens = None if self.is_batch else tokens
            self._turn_anchor = anchor
            self._brain_turn_checked = True
        offload = compute_offload_summary(
            reported_input_tokens=self.reported_input_tokens,
            reported_output_tokens=self.reported_output_tokens,
            context_usage_ratio=self.context_usage_ratio,
            estimated_prompt_tokens=est_prompt,
            estimated_output_tokens=est_output,
            diff_tokens=estimate_tokens(self.git_diff),
            tool_calls_completed=self.tool_calls_completed,
            brain_turn_tokens=self._brain_turn_tokens,
            is_batch_subtask=self.is_batch,
        )
        if offload:
            usage.update(offload)
        if self._turn_anchor:
            usage["turn_anchor"] = self._turn_anchor
        data.update(
            {
                "result": self.result,
                "stderr": self.stderr,
                "git_status": self.git_status,
                "git_diff_stat": self.git_diff_stat,
                "git_diff": self.git_diff,
                "idle_timeout_seconds": self.idle_timeout_seconds,
                "max_runtime_seconds": self.max_runtime_seconds,
                "usage": usage,
            }
        )
        if self.result_file:
            data["result_file"] = self.result_file
        if self.diff_scope:
            data["diff_scope"] = self.diff_scope
        verification = build_verification_summary(
            self.git_status,
            self.git_diff,
            self.git_diff_stat,
            read_only=self.read_only,
        )
        if verification is not None:
            data["verification"] = verification
        if self.status in ("timeout", "failed", "cancelled"):
            partial = self.accumulated_partial_text()
            if partial and not self.result:
                data["partial_text"] = partial
            if self.raw_stdout_tail:
                data["raw_stdout_tail"] = self.raw_stdout_tail[-20:]
            if self.tool_trace:
                data["tool_trace_tail"] = self.tool_trace[-10:]
            if self.timeout_reason:
                data["timeout_reason"] = self.timeout_reason
            if self.termination_method:
                data["termination_method"] = self.termination_method
            resumable = self.is_session_resumable()
            data["session_resumable"] = resumable
            hint = self.build_recovery_hint()
            if hint:
                data["resume_hint"] = hint
        return data


_TASKS: dict[str, TaskRecord] = {}


def build_worktree_next_action(task_id: str) -> str:
    return (
        f"Worktree pending: run `ligong merge {task_id}` to land "
        f"or `ligong clean {task_id} --force` to discard."
    )


def build_pending_worktrees_hint(task_ids: list[str]) -> str:
    joined = ", ".join(task_ids)
    return (
        f"Pending worktrees ({len(task_ids)}): {joined}. "
        "Run `ligong merge <task_id>` to land or `ligong clean <task_id> --force` to discard."
    )


def _output_text(record: TaskRecord) -> str:
    if record.last_assistant_text:
        return record.last_assistant_text
    if isinstance(record.result, str):
        return record.result
    return ""


def _emit_task_event(record: TaskRecord, event: dict[str, Any]) -> None:
    payload = dict(event)
    payload.setdefault("task_id", record.task_id)
    payload.setdefault("label", record.label or record.task_id)
    payload.setdefault(
        "icon",
        task_icon(
            read_only=record.read_only,
            output_dir=record.output_dir,
            batch=record.is_batch,
        ),
    )
    payload.setdefault("elapsed_seconds", round(max(0.0, time.time() - record.started_at), 2))
    payload.setdefault("time", time.strftime("%H:%M:%S"))
    payload.setdefault("ts", time.time())
    if record.events_file:
        try:
            append_job_event(Path(record.events_file), payload)
        except OSError:
            pass
    if record._on_event is not None:
        try:
            record._on_event(payload)
        except (OSError, ValueError):
            pass


def _write_task_meta(record: TaskRecord) -> None:
    if not record.job_dir:
        return
    meta_path = Path(record.job_dir) / "meta.json"
    meta: dict[str, Any] = {
        "task_id": record.task_id,
        "label": record.label or record.task_id,
        "summary": record.summary,
        "prompt_preview": (
            record.prompt.strip()[:400] if trace_enabled() and record.prompt else None
        ),
        "status": record.status,
        "backend": record.backend,
        "permission_mode": record.permission_mode,
        "model": record.model,
        "reasoning_effort": record.reasoning_effort,
        "repo_dir": record.repo_dir,
        "exec_cwd": record.exec_cwd,
        "worktree_path": record.worktree_path,
        "branch": record.branch,
        "session_id": record.session_id,
        "turns_completed": record.turns_completed,
        "last_activity": record.last_activity,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "last_event_ts": record.last_event_ts,
        "idle_timeout_seconds": record.idle_timeout_seconds,
        "max_runtime_seconds": record.max_runtime_seconds,
        "in_tool_call": record.in_tool_call,
        "job_dir": record.job_dir,
        "progress_file": record.progress_file,
        "events_file": record.events_file,
        "result_file": record.result_file,
        "error": record.error,
        "pid": os.getpid(),
        "worker_pid": os.getpid() if record.detached else None,
        "worker_token": process_token(os.getpid()) if record.detached else None,
        "detached": record.detached,
        "read_only": record.read_only,
        "output_dir": record.output_dir,
        "batch": record.is_batch,
        "base_commit": record.base_commit,
        "child_pid": record._proc.pid if record._proc is not None else None,
    }
    if record.worktree_auto_cleaned:
        meta["worktree_auto_cleaned"] = True
    if record.next_action:
        meta["next_action"] = record.next_action
    try:
        atomic_write_json(meta_path, meta)
    except OSError:
        pass
