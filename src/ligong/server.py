from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import Callable
from contextlib import AsyncExitStack
from functools import lru_cache
from pathlib import Path
from typing import Any

from .backends import get_backend, resolve_backend_name
from .config import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_RUNTIME_SECONDS,
    DEFAULT_MAX_TURNS,
    DEFAULT_MODEL_FALLBACK,
    DEFAULT_NO_EDIT_SPIN_TURNS,
    DEFAULT_REASONING_EFFORT_FALLBACK,
    VALID_PERMISSION_MODES,
    _build_qoder_command,
    _resolve_idle_timeout,
    _resolve_max_runtime,
    _resolve_max_turns,
    _resolve_model,
    _resolve_no_edit_turns,
    _resolve_qoder_bin,
    _resolve_reasoning_effort,
    check_recursion_guard,
    is_session_disabled,
    match_path_rule,
    resolve_current_session_id,
    trace_enabled,
)
from .engine import run_process
from .events import _ingest_stream_line, _parse_qoder_output, _summarize_assistant_event
from .git_ops import (
    capture_repo_baseline,
    claim_worktree,
    direct_baseline,
    finish_review,
    merge_worktree_branch,
    resolve_managed_repo_dir,
    review_worktree,
    snapshot,
)
from .git_ops import (
    collect_git_changes as _collect_git_changes,
)
from .git_ops import (
    create_worktree as _create_worktree,
)
from .git_ops import (
    get_git_toplevel as _get_git_toplevel,
)
from .git_ops import (
    remove_worktree as _remove_worktree,
)
from .git_ops import (
    run_simple_cmd as _run_simple_cmd,
)
from .git_ops import (
    sanitize_slug as _sanitize_slug,
)
from .git_ops import (
    try_auto_clean_empty_worktree as _try_auto_clean_empty_worktree,
)
from .jobs import (
    append_progress_footer,
    atomic_write_json,
    get_job_dir,
    init_progress_log,
    read_job_result,
)
from .stats import (
    estimate_tokens,
    format_offload_summary,
    read_antigravity_turn_info,
    record_batch_offload,
    record_task_stats,
)
from .tasks import (
    _TASKS,
    TaskRecord,
    _emit_task_event,
    _output_text,
    _write_task_meta,
    build_pending_worktrees_hint,
    build_worktree_next_action,
)

MCP_INSTRUCTIONS = (
    "Use ligong-qoder-mcp to delegate coding/review tasks to local qodercli in isolated git worktrees. "
    "Workflow: (1) Call dispatch_to_qoder with a clear, scoped spec (target files, interfaces, test command). "
    "It waits up to wait_seconds (default 120s) to avoid MCP client timeouts; if still running, it continues "
    "in the background with an activity-based idle watchdog (not a short wall-clock kill) and returns "
    "status='running' with live turns_completed and last_activity. "
    "(2) Call wait_qoder_task(task_id) until finished. "
    "(3) Review the returned result and git_diff. After manual edits or interruptions, use "
    "review_qoder_worktree(task_id) and inspect the updated diff. Call merge_qoder_worktree(repo_dir, task_id) to merge & clean up, "
    "or cleanup_qoder_worktree to discard."
)

# Preserve imports used by existing Python clients while the CLI stays independent of MCP.
__all__ = [
    "DEFAULT_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_MAX_RUNTIME_SECONDS",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_MODEL_FALLBACK",
    "DEFAULT_NO_EDIT_SPIN_TURNS",
    "DEFAULT_REASONING_EFFORT_FALLBACK",
    "TaskRecord",
    "_build_qoder_command",
    "_ingest_stream_line",
    "_parse_qoder_output",
    "_sanitize_slug",
    "_summarize_assistant_event",
    "cancel_qoder_task",
    "cleanup_qoder_worktree",
    "dispatch_to_qoder",
    "get_qoder_task",
    "list_qoder_models",
    "list_qoder_tasks",
    "main",
    "merge_qoder_worktree",
    "review_qoder_worktree",
    "run_qoder_batch",
    "start_qoder_task",
    "wait_qoder_task",
]

MAX_SAFE_WAIT_SECONDS = 150


def _publish(record: TaskRecord, status: str) -> None:
    record.finished_at = time.time()
    record.status = status
    full_payload = record.to_full_dict()
    result_path = Path(record.result_file) if record.result_file else None
    staged_path: Path | None = None
    if result_path is not None:
        staged_path = result_path.with_name(result_path.name + ".staged")
        try:
            atomic_write_json(staged_path, full_payload)
        except OSError as exc:
            staged_path = None
            record.status = "failed"
            record.error = f"Cannot persist task result: {exc}"
            record.result_file = None
            full_payload = record.to_full_dict()
    if record.progress_file:
        try:
            append_progress_footer(
                Path(record.progress_file),
                status=record.status,
                duration_seconds=round((record.finished_at or time.time()) - record.started_at, 2),
                turns_completed=record.turns_completed,
                error=record.error,
            )
        except OSError:
            pass
    _emit_task_event(
        record,
        {
            "kind": "done",
            "status": record.status,
            "turns_completed": record.turns_completed,
            "progress_file": record.progress_file,
            "error": record.error,
        },
    )
    _write_task_meta(record)
    usage = full_payload.get("usage") or {}
    try:
        record_task_stats(
            {
                "task_id": record.task_id,
                "status": record.status,
                "backend": record.backend,
                "model": record.model,
                "reasoning_effort": record.reasoning_effort,
                "turns_completed": record.turns_completed,
                "tool_calls_completed": record.tool_calls_completed,
                "last_activity": record.last_activity,
                "error": record.error,
                "duration_seconds": round((record.finished_at or time.time()) - record.started_at, 2),
                "duration_api_ms": record.duration_api_ms,
                "reported_input_tokens": record.reported_input_tokens,
                "reported_output_tokens": record.reported_output_tokens,
                "context_usage_ratio": record.context_usage_ratio,
                "estimated_prompt_tokens": estimate_tokens(record.prompt),
                "estimated_output_tokens": estimate_tokens(_output_text(record)),
                "repo_name": Path(record.repo_dir).name if record.repo_dir else "",
                "estimated_saved_tokens": int(usage.get("estimated_saved_tokens") or 0),
                "estimated_saving_pct": (
                    None
                    if usage.get("offload_scope") == "batch_subtask"
                    else usage.get("estimated_saving_pct")
                ),
                "worker_tokens_est": int(usage.get("worker_tokens_est") or 0),
                "boundary_tokens_est": int(usage.get("boundary_tokens_est") or 0),
                "brain_turn_tokens": int(usage.get("brain_turn_tokens") or 0),
                "brain_turn_est_tokens": int(usage.get("brain_turn_est_tokens") or 0),
                "offload_scope": usage.get("offload_scope") or "",
                "turn_anchor": usage.get("turn_anchor") or "",
            }
        )
    except OSError:
        pass
    if record.job_dir:
        try:
            (Path(record.job_dir).parent / ".active" / record.task_id).unlink(missing_ok=True)
        except OSError:
            pass
    if staged_path is not None and result_path is not None:
        try:
            os.replace(staged_path, result_path)
        except OSError as exc:
            try:
                staged_path.unlink(missing_ok=True)
            except OSError:
                pass
            record.status = "failed"
            record.error = f"Cannot persist task result: {exc}"
            record.result_file = None
            _write_task_meta(record)


async def _finalize_worktree_state(
    record: TaskRecord,
    status: str,
    managed: bool,
) -> None:
    if (
        status == "completed"
        and managed
        and not record.read_only
        and record.worktree_created_here
        and record.worktree_path
        and record.branch
        and not (record.git_status or "").strip()
    ):
        try:
            cleaned = await _try_auto_clean_empty_worktree(
                record.repo_dir,
                record.worktree_path,
                record.branch,
                record.task_id,
            )
        except Exception:  # noqa: BLE001 - cleanup failure must not fail the task
            cleaned = None
        if isinstance(cleaned, dict):
            if cleaned.get("worktree_removed"):
                record.worktree_auto_cleaned = True
                record.worktree_path = None
            if cleaned.get("branch_deleted"):
                record.branch = None
    if (
        record.worktree_path
        and not record.read_only
        and not record.next_action
    ):
        try:
            on_disk = await asyncio.to_thread(Path(record.worktree_path).is_dir)
        except OSError:
            on_disk = False
        if on_disk:
            record.next_action = build_worktree_next_action(record.task_id)


async def _execute_task(
    record: TaskRecord,
    *,
    reasoning_effort: str | None,
    permission_mode: str,
    resume_session_id: str | None,
    append_system_prompt: str | None,
    timeout_seconds: float | None = None,
    idle_timeout_seconds: float | None = None,
    max_turns: int | None = None,
    no_edit_turns: int | None = None,
    max_diff_chars: int = 25000,
    strict_mcp_config: bool = True,
    grace_sigint_seconds: float = 5.0,
    grace_sigterm_seconds: float = 5.0,
    label: str | None = None,
    summary: str | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    if record.status != "running":
        return
    record.idle_timeout_seconds = (
        idle_timeout_seconds if idle_timeout_seconds is not None else _resolve_idle_timeout(None)
    )
    record.max_runtime_seconds = (
        timeout_seconds if timeout_seconds is not None else _resolve_max_runtime(None)
    )
    record.max_turns = _resolve_max_turns(max_turns)
    record.no_edit_turns = _resolve_no_edit_turns(no_edit_turns)
    record.label = label or record.label
    record.summary = summary.strip() if summary and summary.strip() else record.summary
    record._on_event = on_event or record._on_event
    job_dir = Path(record.job_dir) if record.job_dir else get_job_dir(record.task_id)
    record.job_dir = str(job_dir)
    record.progress_file = record.progress_file or str(job_dir / "progress.md")
    record.events_file = record.events_file or str(job_dir / "events.jsonl")
    record.result_file = record.result_file or str(job_dir / "result.json")
    status = "failed"
    async with AsyncExitStack() as stack:
        managed = False
        start_tree: str | None = None
        incremental_diff = False
        baseline_ready = False
        cumulative_base: str | None = None
        try:
            job_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            backend_impl = get_backend(record.backend)
            record.permission_mode = permission_mode
            if reasoning_effort is not None:
                record.reasoning_effort = backend_impl.resolve_reasoning_effort(reasoning_effort)
            _write_task_meta(record)
            active = job_dir.parent / ".active"
            active.mkdir(mode=0o700, exist_ok=True)
            (active / record.task_id).touch()
            if max_diff_chars < 0:
                raise ValueError("Maximum diff length must be non-negative")
            if (job_dir / "stop.request").exists():
                raise asyncio.CancelledError
            if not record.read_only:
                owner = await stack.enter_async_context(
                    claim_worktree(record.exec_cwd, record.task_id, required=bool(record.worktree_path))
                )
                if owner:
                    managed = True
                    record.worktree_reused = not record.worktree_path
                    record.base_commit = owner["base"]
                    cumulative_base = owner.get("base_tree") or owner["base"]
                    record.repo_dir, record.worktree_path, record.branch = (
                        owner["repo"],
                        owner["path"],
                        owner["branch"],
                    )
                    start_snap = await snapshot(record.worktree_path)
                    start_tree = start_snap["tree"]
                    prev_reviewed_tree = owner.get("reviewed_tree")
                    if prev_reviewed_tree and start_tree == prev_reviewed_tree:
                        record.diff_scope = "turn_incremental"
                        incremental_diff = True
                    else:
                        record.diff_scope = "cumulative"
                    _write_task_meta(record)
                else:
                    record.base_commit, record.preexisting = await direct_baseline(record.exec_cwd)
            baseline_ready = not record.read_only
            init_progress_log(
                Path(record.progress_file),
                task_id=record.task_id,
                model=record.model,
                reasoning_effort=record.reasoning_effort,
                exec_cwd=record.exec_cwd,
                prompt=record.prompt if trace_enabled() else "[trace disabled]",
            )
            _emit_task_event(
                record,
                {
                    "kind": "start",
                    "backend": record.backend,
                    "model": record.model,
                    "reasoning_effort": record.reasoning_effort,
                    "progress_file": record.progress_file,
                },
            )
            status = await run_process(
                record,
                permission_mode=permission_mode,
                resume_session_id=resume_session_id,
                append_system_prompt=append_system_prompt,
                strict_mcp_config=strict_mcp_config,
                grace_sigint_seconds=grace_sigint_seconds,
                grace_sigterm_seconds=grace_sigterm_seconds,
            )
        except asyncio.CancelledError:
            status = "cancelled"
            record.error = "Task was cancelled"
        except Exception as exc:  # noqa: BLE001 - persist a terminal result on worker errors
            record.error = str(exc)

        # The exit code is provisional until the diff, snapshot and result are ready.
        record.finalizing = True
        try:
            if baseline_ready:
                review = await snapshot(record.worktree_path) if managed else None
                record.review_tree = review["tree"] if review else None
                diff_base = (
                    start_tree
                    if managed and incremental_diff
                    else (cumulative_base or record.base_commit)
                )
                record.git_status, record.git_diff_stat, record.git_diff = await _collect_git_changes(
                    record.exec_cwd,
                    max_diff_chars=max_diff_chars,
                    base=diff_base,
                    tree=record.review_tree,
                    exclude=record.preexisting,
                )
                if review and status == "completed":
                    await finish_review(record.worktree_path, record.task_id, review)
        except asyncio.CancelledError:
            status, record.error = "cancelled", "Task was cancelled during review"
        except Exception as exc:  # noqa: BLE001 - a failed review must block publication as success
            if status == "completed":
                status = "failed"
            record.error = f"{record.error or ''} Git review failed: {exc}".strip()
    await _finalize_worktree_state(record, status, managed)
    _publish(record, status)


async def _prepare_task_record(
    prompt: str,
    cwd: str,
    *,
    use_worktree: bool,
    worktree_name: str | None,
    model: str | None,
    reasoning_effort: str | None = None,
    permission_mode: str = "bypass_permissions",
    backend: str | None = None,
    task_id: str | None = None,
    read_only: bool = False,
    output_dir: str | None = None,
    detached: bool = False,
    summary: str | None = None,
    baseline: dict[str, Any] | None = None,
) -> TaskRecord:
    check_recursion_guard()
    if not isinstance(permission_mode, str) or permission_mode not in VALID_PERMISSION_MODES:
        raise ValueError(
            f"Invalid permission_mode '{permission_mode}'. "
            f"Must be one of: {', '.join(sorted(VALID_PERMISSION_MODES))}"
        )
    cwd_path = await asyncio.to_thread(lambda: Path(cwd).expanduser().resolve())
    if not await asyncio.to_thread(cwd_path.is_dir):
        raise ValueError(f"Working directory does not exist: {cwd_path}")

    if output_dir and not read_only:
        raise ValueError("--output-dir requires --read-only")
    if not os.environ.get("LIGONG_ACTIVE_WORKER"):
        sid = resolve_current_session_id()
        if sid and is_session_disabled(sid):
            raise ValueError(
                f"[Ligong Policy · Session Off] Ligong is muted for current session '{sid}' "
                "(run 'ligong session on' to resume). Handle directly on Brain."
            )
    routing_cwd = await asyncio.to_thread(resolve_managed_repo_dir, str(cwd_path))
    rule = match_path_rule(routing_cwd)
    if rule and rule.get("action") == "disable":
        raise ValueError(
            f"Ligong is disabled for '{routing_cwd}' by path rule '{rule.get('path')}'. "
            "Execute this task directly on Brain, or remove the rule via "
            f"`ligong rules remove {rule.get('path')}`."
        )
    selected_backend = backend
    if selected_backend is None and rule and rule.get("action") in ("codex", "qoder"):
        selected_backend = str(rule["action"])
    backend_name = resolve_backend_name(selected_backend)
    backend_impl = get_backend(backend_name)
    effective_model = backend_impl.resolve_model(model)
    effective_effort = backend_impl.resolve_reasoning_effort(reasoning_effort)
    resolved_task_id = task_id or f"q-{uuid.uuid4().hex[:8]}"
    exec_cwd = str(cwd_path)
    worktree_path: str | None = None
    branch: str | None = None
    worktree_created_here = False

    if use_worktree and not read_only:
        repo_root = await _get_git_toplevel(str(cwd_path))
        if not repo_root:
            raise ValueError(
                "Git worktree unavailable. Use --no-worktree explicitly for direct writes or --read-only for review."
            )
        worktree_path, branch = await _create_worktree(
            repo_root,
            resolved_task_id,
            worktree_name=worktree_name,
            require_review=True,
            baseline=baseline,
        )
        worktree_created_here = True
        exec_cwd = worktree_path

    job_dir = get_job_dir(resolved_task_id)
    record = TaskRecord(
        task_id=resolved_task_id,
        prompt=prompt,
        repo_dir=str(cwd_path),
        exec_cwd=exec_cwd,
        worktree_path=worktree_path,
        branch=branch,
        backend=backend_name,
        model=effective_model,
        reasoning_effort=effective_effort,
        permission_mode=permission_mode,
        read_only=read_only,
        output_dir=str(Path(output_dir).expanduser().resolve()) if output_dir else None,
        detached=detached,
        summary=summary.strip() if summary and summary.strip() else None,
        worktree_created_here=worktree_created_here,
        job_dir=str(job_dir),
        progress_file=str(job_dir / "progress.md"),
        events_file=str(job_dir / "events.jsonl"),
        result_file=str(job_dir / "result.json"),
    )
    if worktree_path:
        _write_task_meta(record)
    _TASKS[resolved_task_id] = record
    return record


async def list_qoder_models() -> dict[str, Any]:
    """List available models configured for the local qodercli account."""
    rc, out, err = await _run_simple_cmd([_resolve_qoder_bin(), "--list-models"], timeout=30.0)
    models = [
        line.strip() for line in out.splitlines() if line.strip() and line.strip().upper() != "MODEL"
    ]
    return {
        "ok": rc == 0,
        "models": models,
        "default_model": _resolve_model(None),
        "default_reasoning_effort": _resolve_reasoning_effort(None),
        "raw_output": out.strip(),
        "stderr": err.strip(),
    }


async def _await_task_safely(record: TaskRecord, wait_seconds: int) -> dict[str, Any]:
    """Wait up to min(wait_seconds, MAX_SAFE_WAIT_SECONDS) without cancelling the background task."""
    capped_wait = max(1, min(wait_seconds, MAX_SAFE_WAIT_SECONDS))
    bg = record._bg_task
    if bg and not bg.done():
        try:
            await asyncio.wait_for(asyncio.shield(bg), timeout=capped_wait)
        except asyncio.TimeoutError:
            summary = record.to_summary()
            summary["next_action"] = (
                f"Task is still running in the background after waiting {capped_wait}s "
                f"(turns={record.turns_completed}, last={record.last_activity}). "
                f"Call wait_qoder_task(task_id='{record.task_id}') to keep waiting."
            )
            return summary
        except asyncio.CancelledError:
            if not bg.cancelled():
                raise
    return record.to_full_dict()


async def dispatch_to_qoder(
    prompt: str,
    cwd: str,
    use_worktree: bool = True,
    worktree_name: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: str = "bypass_permissions",
    resume_session_id: str | None = None,
    append_system_prompt: str | None = None,
    timeout_seconds: int | None = None,
    idle_timeout_seconds: int | None = None,
    wait_seconds: int = 120,
    max_diff_chars: int = 20000,
    read_only: bool = False,
    output_dir: str | None = None,
    backend: str | None = None,
) -> dict[str, Any]:
    """Run a coding/review task via a Ligong worker backend (default: qoder; supports codex).

    With read_only, use output_dir to keep a report in a dedicated empty directory outside the project.
    Uses an activity-based idle watchdog (`idle_timeout_seconds`, default 300s) plus a generous
    max runtime ceiling (`timeout_seconds`, default 3600s; 0 = unlimited) so active long tasks finish cleanly.
    Waits up to `wait_seconds` (capped at 150s); if still running, returns status='running' cleanly.
    """
    record = await _prepare_task_record(
        prompt,
        cwd,
        use_worktree=use_worktree,
        worktree_name=worktree_name,
        model=model,
        reasoning_effort=reasoning_effort,
        permission_mode=permission_mode,
        backend=backend,
        read_only=read_only,
        output_dir=output_dir,
    )
    record._bg_task = asyncio.create_task(
        _execute_task(
            record,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            resume_session_id=resume_session_id,
            append_system_prompt=append_system_prompt,
            timeout_seconds=timeout_seconds,
            idle_timeout_seconds=idle_timeout_seconds,
            max_diff_chars=max_diff_chars,
        )
    )
    return await _await_task_safely(record, wait_seconds)


async def wait_qoder_task(task_id: str, wait_seconds: int = 120) -> dict[str, Any]:
    """Wait up to `wait_seconds` (max 150s) for a running Qoder task to finish and return its full result + git diff."""
    record = _TASKS.get(task_id)
    if not record:
        return {"error": f"Unknown task_id: {task_id}"}
    return await _await_task_safely(record, wait_seconds)


async def start_qoder_task(
    prompt: str,
    cwd: str,
    use_worktree: bool = True,
    worktree_name: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: str = "bypass_permissions",
    resume_session_id: str | None = None,
    append_system_prompt: str | None = None,
    timeout_seconds: int | None = None,
    idle_timeout_seconds: int | None = None,
    max_diff_chars: int = 20000,
    read_only: bool = False,
    output_dir: str | None = None,
    backend: str | None = None,
) -> dict[str, Any]:
    """Launch a task. With read_only, use output_dir for a persistent report outside the project."""
    record = await _prepare_task_record(
        prompt,
        cwd,
        use_worktree=use_worktree,
        worktree_name=worktree_name,
        model=model,
        reasoning_effort=reasoning_effort,
        permission_mode=permission_mode,
        backend=backend,
        read_only=read_only,
        output_dir=output_dir,
    )
    record._bg_task = asyncio.create_task(
        _execute_task(
            record,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            resume_session_id=resume_session_id,
            append_system_prompt=append_system_prompt,
            timeout_seconds=timeout_seconds,
            idle_timeout_seconds=idle_timeout_seconds,
            max_diff_chars=max_diff_chars,
        )
    )
    return record.to_summary()


async def capture_batch_baselines(
    items: list[Any],
    default_cwd: str,
    *,
    default_use_worktree: bool = True,
    force_read_only: bool = False,
) -> tuple[dict[int, str], dict[str, dict[str, Any]], dict[str, str]]:
    """Capture one immutable (H, B, S, target) baseline per unique target repo before spawning batch shards."""
    item_roots: dict[int, str] = {}
    baselines: dict[str, dict[str, Any]] = {}
    baseline_errors: dict[str, str] = {}
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if not str(item.get("prompt") or "").strip():
            continue
        if not bool(item.get("use_worktree", default_use_worktree)):
            continue
        if force_read_only or bool(item.get("read_only")):
            continue
        task_cwd = str(item.get("cwd") or default_cwd)
        try:
            cwd_path = await asyncio.to_thread(
                lambda path=task_cwd: Path(path).expanduser().resolve()
            )
            if not await asyncio.to_thread(cwd_path.is_dir):
                continue
            root = await _get_git_toplevel(str(cwd_path))
        except Exception:  # noqa: BLE001 - item preparation reports the real error
            root = None
        if not root:
            continue
        canonical = str(Path(root).resolve())
        item_roots[idx] = canonical
        if canonical in baselines or canonical in baseline_errors:
            continue
        try:
            baselines[canonical] = await capture_repo_baseline(canonical)
        except Exception as exc:  # noqa: BLE001 - surface at the item level
            baseline_errors[canonical] = str(exc)
    return item_roots, baselines, baseline_errors


async def run_qoder_batch(
    tasks: list[dict[str, Any]],
    cwd: str,
    concurrency: int = 0,
    model: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: int | None = None,
    idle_timeout_seconds: int | None = None,
    wait_seconds: int = 120,
    max_diff_chars: int = 20000,
    read_only: bool = False,
    backend: str | None = None,
) -> dict[str, Any]:
    """Run multiple worker tasks in parallel and wait up to wait_seconds for them.

    Each item may override `name`, `prompt`, `cwd`, `backend`, `use_worktree`, `worktree_name`,
    `read_only`, `output_dir`, `model`, `reasoning_effort`, `idle_timeout`, and `timeout`. Returns status='running' with a
    `next_action` hint if any task is still running after the safe wait window.
    """
    if not isinstance(tasks, list) or not tasks:
        return {"ok": False, "status": "error", "error": "tasks must be a non-empty list"}

    batch_started = time.time()
    baseline_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}

    async def _shared_baseline(canonical: str) -> dict[str, Any]:
        task = baseline_tasks.get(canonical)
        if task is None:
            task = asyncio.create_task(capture_repo_baseline(canonical))
            baseline_tasks[canonical] = task
        return await task

    async def _prepare_one(idx: int, item: Any) -> dict[str, Any]:
        if not isinstance(item, dict):
            return {"name": f"task-{idx + 1}", "record": None, "error": "task item must be an object"}
        name = str(item.get("name") or item.get("worktree_name") or f"task-{idx + 1}")
        prompt = str(item.get("prompt") or "").strip()
        if not prompt:
            return {"name": name, "record": None, "error": "Empty prompt in batch item"}
        task_cwd = str(item.get("cwd") or cwd)
        use_wt = bool(item.get("use_worktree", True))
        wt_name = item.get("worktree_name")
        rec_model = item.get("model") or model
        rec_effort = item.get("reasoning_effort") or reasoning_effort
        try:
            rec_timeout = int(
                item.get("timeout", item.get("max_runtime", _resolve_max_runtime(timeout_seconds)))
            )
            rec_idle_timeout = int(
                item.get("idle_timeout", _resolve_idle_timeout(idle_timeout_seconds))
            )
            rec_max_diff = int(item.get("max_diff_chars", max_diff_chars))
            if min(rec_timeout, rec_idle_timeout, rec_max_diff) < 0:
                raise ValueError("Timeout and diff limits must be non-negative")
            raw_perm = item.get("permission_mode")
            rec_permission_mode = "bypass_permissions" if raw_perm is None else raw_perm
            raw_backend = item.get("backend")
            rec_backend = backend if raw_backend is None else raw_backend
            baseline = None
            if use_wt and not (read_only or bool(item.get("read_only"))):
                cwd_path = await asyncio.to_thread(
                    lambda path=task_cwd: Path(path).expanduser().resolve()
                )
                if await asyncio.to_thread(cwd_path.is_dir):
                    root = await _get_git_toplevel(str(cwd_path))
                    if root:
                        canonical = str(Path(root).resolve())
                        baseline = await _shared_baseline(canonical)
            record = await _prepare_task_record(
                prompt,
                task_cwd,
                use_worktree=use_wt,
                worktree_name=wt_name,
                model=rec_model,
                reasoning_effort=rec_effort,
                permission_mode=rec_permission_mode,
                backend=rec_backend,
                read_only=read_only or bool(item.get("read_only")),
                output_dir=item.get("output_dir"),
                summary=item.get("summary"),
                baseline=baseline,
            )
        except Exception as exc:  # noqa: BLE001 - surface per-item failure without aborting the batch
            return {"name": name, "record": None, "error": str(exc)}
        record.is_batch = True
        record.label = name
        return {
            "name": name,
            "record": record,
            "reasoning_effort": rec_effort,
            "permission_mode": rec_permission_mode,
            "timeout_seconds": rec_timeout,
            "idle_timeout_seconds": rec_idle_timeout,
            "max_diff_chars": rec_max_diff,
        }

    prepared_by_idx: dict[int, dict[str, Any]] = {}
    fast_indices: list[int] = []
    worktree_indices: list[int] = []
    for idx, item in enumerate(tasks):
        if (
            isinstance(item, dict)
            and bool(item.get("use_worktree", True))
            and not (read_only or bool(item.get("read_only")))
        ):
            worktree_indices.append(idx)
        else:
            fast_indices.append(idx)

    if fast_indices:
        fast_entries = await asyncio.gather(
            *[_prepare_one(idx, tasks[idx]) for idx in fast_indices]
        )
        for idx, entry in zip(fast_indices, fast_entries):
            prepared_by_idx[idx] = entry

    if worktree_indices:
        wt_entries = await asyncio.gather(
            *[_prepare_one(idx, tasks[idx]) for idx in worktree_indices]
        )
        for idx, entry in zip(worktree_indices, wt_entries):
            prepared_by_idx[idx] = entry

    prepared = [prepared_by_idx[idx] for idx in range(len(tasks))]

    sem = asyncio.Semaphore(concurrency) if concurrency > 0 else asyncio.Semaphore(max(1, len(prepared)))

    async def _run_with_sem(entry: dict[str, Any]) -> None:
        record = entry["record"]
        if record.status != "running":
            return
        async with sem:
            if record.status != "running":
                return
            await _execute_task(
                record,
                reasoning_effort=entry["reasoning_effort"],
                permission_mode=entry["permission_mode"],
                resume_session_id=None,
                append_system_prompt=None,
                timeout_seconds=entry["timeout_seconds"],
                idle_timeout_seconds=entry["idle_timeout_seconds"],
                max_diff_chars=entry["max_diff_chars"],
                label=entry["name"],
            )

    for entry in prepared:
        record = entry.get("record")
        if record is not None and record.status == "running":
            record._bg_task = asyncio.create_task(_run_with_sem(entry))

    entries = prepared

    bg_tasks = [e["record"]._bg_task for e in entries if e.get("record") and e["record"]._bg_task]
    if bg_tasks:
        capped_wait = max(1, min(wait_seconds, MAX_SAFE_WAIT_SECONDS))
        gathered = asyncio.gather(*bg_tasks, return_exceptions=True)
        try:
            await asyncio.wait_for(asyncio.shield(gathered), timeout=capped_wait)
        except asyncio.TimeoutError:
            pass

    results: list[dict[str, Any]] = []
    task_ids: list[str] = []
    completed = 0
    running = 0
    failed = 0
    for e in entries:
        record = e.get("record")
        if record is None:
            failed += 1
            results.append({"name": e["name"], "status": "failed", "error": e.get("error")})
            continue
        task_ids.append(record.task_id)
        summary = record.to_summary()
        summary["name"] = e["name"]
        results.append(summary)
        if record.status == "completed":
            completed += 1
        elif record.status == "running":
            running += 1
        else:
            failed += 1

    if running:
        status = "running"
    elif failed:
        status = "partial"
    else:
        status = "completed"

    result: dict[str, Any] = {
        "ok": status == "completed",
        "status": status,
        "total": len(entries),
        "completed": completed,
        "task_ids": task_ids,
        "results": results,
    }
    pending_worktrees = [
        e["record"].task_id
        for e in entries
        if e.get("record")
        and e["record"].worktree_path
        and not e["record"].worktree_auto_cleaned
        and e["record"].status not in ("running", "queued")
    ]
    if pending_worktrees:
        result["pending_worktrees"] = pending_worktrees
        result["cleanup_hint"] = build_pending_worktrees_hint(pending_worktrees)
    if not running and task_ids:
        total_worker_est = 0
        total_boundary_est = 0
        for e in entries:
            rec = e.get("record")
            if rec is None:
                continue
            full = rec.to_full_dict()
            u = full.get("usage") if isinstance(full, dict) else None
            if isinstance(u, dict) and isinstance(u.get("worker_tokens_est"), int):
                total_worker_est += int(u["worker_tokens_est"])
                total_boundary_est += int(u.get("boundary_tokens_est") or 0)
        batch_brain_tokens, batch_turn_anchor = read_antigravity_turn_info(since_ts=batch_started)
        batch_offload = format_offload_summary(
            total_worker_est,
            total_boundary_est,
            source="batch_aggregate",
            brain_turn_tokens=batch_brain_tokens,
        )
        if batch_offload:
            result["offload_hint"] = batch_offload["offload_hint"]
            result["offload"] = batch_offload
            try:
                record_batch_offload(task_ids, batch_offload, turn_anchor=batch_turn_anchor)
            except OSError:
                pass
    if running:
        running_ids = [
            e["record"].task_id for e in entries if e.get("record") and e["record"].status == "running"
        ]
        result["next_action"] = (
            f"{len(running_ids)} task(s) still running in the background. "
            f"Call wait_qoder_task(task_id=<id>) for each of: {', '.join(running_ids)}"
        )
    return result


async def get_qoder_task(task_id: str) -> dict[str, Any]:
    """Get the current status (including live turns/activity) or full result of a Qoder task."""
    record = _TASKS.get(task_id)
    if not record:
        return {"error": f"Unknown task_id: {task_id}"}
    if record.status == "running":
        return record.to_summary()
    return record.to_full_dict()


async def list_qoder_tasks() -> dict[str, Any]:
    """List all Qoder tasks tracked during this MCP server session."""
    return {"tasks": [rec.to_summary() for rec in _TASKS.values()]}


async def cancel_qoder_task(task_id: str) -> dict[str, Any]:
    """Cancel a running background Qoder task and terminate its subprocess."""
    record = _TASKS.get(task_id)
    if not record:
        return {"error": f"Unknown task_id: {task_id}"}
    if record._bg_task and not record._bg_task.done():
        if not record.finalizing:
            record._bg_task.cancel()
        try:
            await record._bg_task
        except asyncio.CancelledError:
            pass
    if record.status == "running":
        record.error = "Task was cancelled before execution"
        _publish(record, "cancelled")
    return record.to_summary()


async def cleanup_qoder_worktree(
    repo_dir: str,
    task_id_or_path: str,
    delete_branch: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Remove a git worktree created for a Qoder task (and optionally delete its branch)."""
    branch_to_delete: str | None = None
    worktree_path = task_id_or_path
    record = _TASKS.get(task_id_or_path)
    if record and record.status == "running":
        return {"ok": False, "error": "Cancel this task before cleaning its worktree"}
    if record and record.worktree_path:
        worktree_path = record.worktree_path
        branch_to_delete = record.branch

    return await _remove_worktree(
        repo_dir,
        worktree_path,
        branch=branch_to_delete,
        delete_branch=delete_branch,
        force=force,
        task_id=record.task_id if record else None,
    )


async def review_qoder_worktree(task_id: str) -> dict[str, Any]:
    """Recompute the full diff and pin a new merge snapshot, including for interrupted jobs."""
    try:
        record = read_job_result(task_id)
        if not record or record.get("task_id") != task_id or record.get("status") == "running":
            raise ValueError("A finished task with a saved result is required")
        if not record.get("worktree_path") or not record.get("branch"):
            raise ValueError("This task has no managed worktree")
        out = await review_worktree(
            record["repo_dir"], record["worktree_path"], record["branch"], task_id
        )
        out["task_status"] = record["status"]
        return out
    except (ValueError, OSError, KeyError, RuntimeError) as exc:
        return {"ok": False, "task_id": task_id, "error": str(exc)}


async def merge_qoder_worktree(
    repo_dir: str,
    task_id: str,
    commit_message: str | None = None,
    cleanup: bool = True,
) -> dict[str, Any]:
    """Apply a Qoder task's worktree changes to the target repo; commit only when commit_message is given."""
    record = _TASKS.get(task_id)
    if not record:
        return {"ok": False, "conflict": False, "error": f"Unknown task_id: {task_id}"}
    if record.status == "running":
        return {"ok": False, "error": "Task is still running, cannot merge"}
    if not record.worktree_path or not record.branch:
        return {
            "ok": False,
            "conflict": False,
            "error": f"Task {task_id} has no worktree/branch to merge",
        }
    return await merge_worktree_branch(
        repo_dir,
        record.worktree_path,
        record.branch,
        commit_message=commit_message,
        cleanup=cleanup,
        task_id=record.task_id,
    )


@lru_cache(maxsize=1)
def _mcp_server() -> Any:
    from mcp.server.mcpserver import MCPServer

    app = MCPServer("ligong-qoder-mcp", instructions=MCP_INSTRUCTIONS)
    for handler in (
        list_qoder_models,
        dispatch_to_qoder,
        wait_qoder_task,
        start_qoder_task,
        run_qoder_batch,
        get_qoder_task,
        list_qoder_tasks,
        cancel_qoder_task,
        cleanup_qoder_worktree,
        review_qoder_worktree,
        merge_qoder_worktree,
    ):
        app.tool()(handler)
    return app


def __getattr__(name: str) -> Any:
    # Keep the public server.mcp import lazy for CLI commands.
    if name == "mcp":
        return _mcp_server()
    raise AttributeError(name)


def main() -> None:
    _mcp_server().run(transport="stdio")


if __name__ == "__main__":
    main()
