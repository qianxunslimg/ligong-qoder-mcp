from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from . import __version__
from .backends import (
    DEFAULT_BACKEND_FALLBACK,
    SUPPORTED_BACKENDS,
    get_backend,
    resolve_backend_name,
)
from .backends.codex import resolve_codex_bin
from .config import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_RUNTIME_SECONDS,
    DEFAULT_MAX_TURNS,
    DEFAULT_MODEL_FALLBACK,
    DEFAULT_NO_EDIT_SPIN_TURNS,
    DEFAULT_REASONING_EFFORT_FALLBACK,
    RECOMMENDED_QODER_VERSION,
    VALID_PATH_RULE_ACTIONS,
    _resolve_idle_timeout,
    _resolve_max_runtime,
    _resolve_max_turns,
    _resolve_no_edit_turns,
    _resolve_qoder_bin,
    check_recursion_guard,
    get_state_file_path,
    match_path_rule,
    qoder_version_warning,
    read_path_rules,
    remove_path_rule,
    trace_enabled,
    upsert_path_rule,
)
from .git_ops import (
    capture_repo_baseline,
    get_git_toplevel,
    merge_worktree_branch,
    remove_worktree,
    resolve_managed_repo_dir,
    run_simple_cmd,
)
from .hooks import run_stdio_hook
from .jobs import (
    active_jobs,
    atomic_write_json,
    format_event_line,
    get_job_dir,
    inspect_job,
    is_pid_alive,
    list_jobs,
    prune_jobs,
    read_job_events,
    read_job_meta,
    read_job_result,
    stop_job,
    task_icon,
)
from .processes import process_token
from .server import (
    _execute_task,
    _prepare_task_record,
    list_qoder_models,
    review_qoder_worktree,
)
from .setup import (
    get_global_mode,
    set_global_mode,
    set_worker_preferences,
    setup_brain,
    setup_vscode_extension,
)
from .stats import (
    format_offload_summary,
    format_stats_report,
    load_stats,
    read_antigravity_turn_tokens,
    summarize_brain_transcripts,
    summarize_codex_sessions,
    summarize_ligong_stats,
)
from .tasks import build_pending_worktrees_hint

_EMPTY_STR_DROP_KEYS = frozenset({"stderr", "git_status", "git_diff_stat", "git_diff"})
_ZERO_NOISE_DROP_KEYS = frozenset({"idle_seconds", "preexisting_files_excluded"})
_USAGE_ZERO_DROP_KEYS = frozenset(
    {"reported_input_tokens", "reported_output_tokens", "context_usage_ratio", "duration_api_ms"}
)


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


DEFAULT_COMPACT_RESULT_CHARS = 16000


def _compact_result_chars_limit() -> int:
    raw = os.environ.get("LIGONG_MAX_RESULT_CHARS", "").strip()
    if not raw:
        return DEFAULT_COMPACT_RESULT_CHARS
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_COMPACT_RESULT_CHARS


def _compact_task_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Drop null/empty noise fields from CLI stdout payloads without touching disk result.json."""
    out: dict[str, Any] = {}
    result_limit = _compact_result_chars_limit()
    result_truncated = False
    raw_result_file = data.get("result_file")
    has_result_file = (
        isinstance(raw_result_file, str)
        and bool(raw_result_file)
        and Path(raw_result_file).is_file()
    )
    for key, val in data.items():
        if val is None:
            continue
        if key in _EMPTY_STR_DROP_KEYS and val == "":
            continue
        if key in _ZERO_NOISE_DROP_KEYS and not isinstance(val, bool) and val == 0:
            continue
        if key == "read_only" and val is False:
            continue
        if key == "result_file":
            if has_result_file:
                out[key] = val
            continue
        if key == "result" and result_limit > 0:
            serialized: str | None = None
            orig_len = 0
            if isinstance(val, str):
                orig_len = len(val)
                if orig_len > result_limit:
                    serialized = val
            elif isinstance(val, (dict, list)):
                try:
                    encoded = json.dumps(val, ensure_ascii=False)
                except (TypeError, ValueError):
                    encoded = None
                if encoded is not None and len(encoded) > result_limit:
                    orig_len = len(encoded)
                    serialized = encoded
            if serialized is not None:
                if has_result_file:
                    location = f"full output ({orig_len} chars) saved in {raw_result_file}"
                else:
                    location = f"full output ({orig_len} chars) (not persisted to disk)"
                out[key] = serialized[:result_limit] + (
                    f"\n\n... [result truncated at {result_limit} chars; {location}]"
                )
                result_truncated = True
                continue
        if key == "usage" and isinstance(val, dict):
            usage = {
                uk: uv
                for uk, uv in val.items()
                if uv is not None
                and not (uk in _USAGE_ZERO_DROP_KEYS and not isinstance(uv, bool) and uv == 0)
            }
            if usage:
                out[key] = usage
            continue
        out[key] = val
    if result_truncated:
        out["result_truncated"] = True
    if (
        result_limit > 0
        and isinstance(out.get("error"), str)
        and len(out["error"]) > result_limit
    ):
        out["error"] = out["error"][:result_limit] + (
            f"... [error truncated at {result_limit} chars]"
        )
    return out


def _print_task_json(data: dict[str, Any], *, full_json: bool = False) -> None:
    if full_json:
        _print_json(data)
        return
    if "results" in data and isinstance(data["results"], list):
        compact = dict(data)
        compact["results"] = [
            _compact_task_payload(item) if isinstance(item, dict) else item
            for item in data["results"]
        ]
        print(json.dumps(compact, ensure_ascii=False, separators=(",", ":")))
        return
    print(json.dumps(_compact_task_payload(data), ensure_ascii=False, separators=(",", ":")))


def _is_quiet(args: argparse.Namespace) -> bool:
    if getattr(args, "quiet", False):
        return True
    return os.environ.get("LIGONG_QUIET", "").strip().lower() in ("1", "true", "yes")


def _resolve_rule_backend(backend: str | None, cwd: str | Path | None) -> str | None:
    """Apply directory-level policy only when `-b/--backend` was not explicitly passed."""
    if backend is not None:
        return backend
    routing_cwd = resolve_managed_repo_dir(str(cwd)) if cwd is not None else None
    rule = match_path_rule(routing_cwd)
    if rule and rule.get("action") in ("codex", "qoder"):
        return str(rule["action"])
    return None


def _stderr_event_printer(event: dict[str, Any]) -> None:
    print(format_event_line(event), file=sys.stderr, flush=True)


def _read_prompt_from_args(args: argparse.Namespace) -> tuple[str | None, str | None]:
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    elif args.prompt:
        prompt = " ".join(args.prompt)
    elif not sys.stdin.isatty():
        prompt = sys.stdin.read()
    else:
        return None, "No prompt provided (pass positional prompt, --prompt-file, or stdin)."

    prompt = prompt.strip()
    if not prompt:
        return None, "Prompt is empty."
    return prompt, None


async def _cmd_run(args: argparse.Namespace) -> int:
    try:
        check_recursion_guard()
    except RuntimeError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 2

    prompt, err = _read_prompt_from_args(args)
    if err or prompt is None:
        _print_json({"ok": False, "error": err or "Prompt is empty."})
        return 2

    record = await _prepare_task_record(
        prompt,
        args.cwd,
        use_worktree=not args.no_worktree,
        read_only=args.read_only,
        output_dir=args.output_dir,
        worktree_name=args.worktree_name,
        model=args.model,
        reasoning_effort=args.reasoning_effort,
        permission_mode=args.permission_mode,
        backend=_resolve_rule_backend(args.backend, args.cwd),
        summary=args.summary,
    )
    await _execute_task(
        record,
        reasoning_effort=args.reasoning_effort,
        permission_mode=args.permission_mode,
        resume_session_id=args.resume,
        append_system_prompt=args.append_system_prompt,
        timeout_seconds=args.timeout,
        idle_timeout_seconds=args.idle_timeout,
        max_turns=args.max_turns,
        no_edit_turns=args.no_edit_turns,
        max_diff_chars=args.max_diff_chars,
        strict_mcp_config=not args.allow_external_mcp,
        label=args.name or args.worktree_name or record.task_id,
        summary=args.summary,
        on_event=None if _is_quiet(args) else _stderr_event_printer,
    )
    _print_task_json(record.to_full_dict(), full_json=bool(getattr(args, "full_json", False)))
    return 0 if record.status == "completed" else 1


async def _cmd_start(args: argparse.Namespace) -> int:
    try:
        check_recursion_guard()
    except RuntimeError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 2

    prompt, err = _read_prompt_from_args(args)
    if err or prompt is None:
        _print_json({"ok": False, "error": err or "Prompt is empty."})
        return 2

    cwd_path = Path(args.cwd).expanduser().resolve()
    if not cwd_path.is_dir():
        _print_json({"ok": False, "error": f"Working directory does not exist: {cwd_path}"})
        return 2

    task_id = f"q-{uuid.uuid4().hex[:8]}"
    job_dir = get_job_dir(task_id).resolve()
    job_dir.mkdir(mode=0o700, parents=True, exist_ok=False)

    backend_name = resolve_backend_name(_resolve_rule_backend(args.backend, args.cwd))
    backend_impl = get_backend(backend_name)
    effective_model = backend_impl.resolve_model(args.model)
    effective_effort = backend_impl.resolve_reasoning_effort(args.reasoning_effort)
    effective_idle = _resolve_idle_timeout(args.idle_timeout)
    effective_max = _resolve_max_runtime(args.timeout)
    effective_max_turns = _resolve_max_turns(args.max_turns)
    effective_no_edit_turns = _resolve_no_edit_turns(args.no_edit_turns)

    request_payload = {
        "task_id": task_id,
        "backend": backend_name,
        "prompt": prompt,
        "summary": args.summary,
        "cwd": str(cwd_path),
        "use_worktree": not args.no_worktree,
        "read_only": args.read_only,
        "output_dir": args.output_dir,
        "worktree_name": args.worktree_name,
        "name": args.name,
        "model": effective_model,
        "reasoning_effort": effective_effort,
        "permission_mode": args.permission_mode,
        "resume_session_id": args.resume,
        "append_system_prompt": args.append_system_prompt,
        "timeout_seconds": effective_max,
        "idle_timeout_seconds": effective_idle,
        "max_turns": effective_max_turns,
        "no_edit_turns": effective_no_edit_turns,
        "max_diff_chars": args.max_diff_chars,
        "strict_mcp_config": not args.allow_external_mcp,
    }
    atomic_write_json(job_dir / "request.json", request_payload)

    now = time.time()
    meta_payload = {
        "detached": True,
        "task_id": task_id,
        "summary": args.summary,
        "backend": backend_name,
        "status": "running",
        "model": effective_model,
        "reasoning_effort": effective_effort,
        "permission_mode": args.permission_mode,
        "repo_dir": str(cwd_path),
        "exec_cwd": str(cwd_path),
        "started_at": now,
        "last_event_ts": now,
        "turns_completed": 0,
        "last_activity": "starting detached worker",
        "idle_timeout_seconds": effective_idle,
        "max_runtime_seconds": effective_max,
        "job_dir": str(job_dir),
        "progress_file": str(job_dir / "progress.md"),
        "result_file": str(job_dir / "result.json"),
    }
    worker_log = job_dir / "worker.log"
    with worker_log.open("ab") as log_fh:
        proc = subprocess.Popen(  # noqa: ASYNC220 - intentionally outlives this CLI process
            [sys.executable, "-m", "ligong.cli", "_worker", "--job-dir", str(job_dir)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )

    meta_payload["worker_pid"] = proc.pid
    meta_payload["worker_token"] = process_token(proc.pid)
    meta_payload["pid"] = proc.pid
    atomic_write_json(job_dir / "meta.json", meta_payload, create_only=True)

    _print_json(
        {
            "ok": True,
            "task_id": task_id,
            "backend": backend_name,
            "status": "running",
            "worker_pid": proc.pid,
            "model": effective_model,
            "reasoning_effort": effective_effort,
            "idle_timeout_seconds": effective_idle,
            "max_runtime_seconds": effective_max,
            "job_dir": str(job_dir),
            "progress_file": str(job_dir / "progress.md"),
            "result_file": str(job_dir / "result.json"),
            "next_action": f"Run `ligong wait {task_id}` (or `ligong status {task_id}` for live progress).",
        }
    )
    return 0


async def _cmd_worker(args: argparse.Namespace) -> int:
    job_dir = Path(args.job_dir).expanduser().resolve()
    req = json.loads((job_dir / "request.json").read_text(encoding="utf-8"))
    task_id = str(req["task_id"])
    if not trace_enabled():
        (job_dir / "request.json").unlink(missing_ok=True)

    record = None
    try:
        record = await _prepare_task_record(
            req["prompt"],
            req["cwd"],
            use_worktree=bool(req.get("use_worktree", True)),
            worktree_name=req.get("worktree_name"),
            model=req.get("model"),
            reasoning_effort=req.get("reasoning_effort"),
            permission_mode=str(req.get("permission_mode", "bypass_permissions")),
            backend=req.get("backend"),
            task_id=task_id,
            read_only=bool(req.get("read_only")),
            output_dir=req.get("output_dir"),
            detached=True,
            summary=req.get("summary"),
        )
        record.job_dir = str(job_dir)
        record.progress_file = str(job_dir / "progress.md")
        record.result_file = str(job_dir / "result.json")

        loop = asyncio.get_running_loop()
        exec_task = asyncio.create_task(
            _execute_task(
                record,
                reasoning_effort=req.get("reasoning_effort"),
                permission_mode=str(req.get("permission_mode", "bypass_permissions")),
                resume_session_id=req.get("resume_session_id"),
                append_system_prompt=req.get("append_system_prompt"),
                timeout_seconds=req.get("timeout_seconds"),
                idle_timeout_seconds=req.get("idle_timeout_seconds"),
                max_turns=req.get("max_turns"),
                no_edit_turns=req.get("no_edit_turns"),
                max_diff_chars=int(req.get("max_diff_chars", 25000)),
                strict_mcp_config=bool(req.get("strict_mcp_config", True)),
                label=req.get("name") or req.get("worktree_name") or task_id,
                summary=req.get("summary"),
            )
        )

        stop_sent = False

        def _handle_stop() -> None:
            nonlocal stop_sent
            if not exec_task.done() and not record.finalizing and not stop_sent:
                stop_sent = True
                exec_task.cancel()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _handle_stop)
            except (NotImplementedError, RuntimeError):
                pass

        try:
            await exec_task
        except asyncio.CancelledError:
            pass
        return 0 if record.status == "completed" else 1
    except Exception as exc:  # noqa: BLE001 - ensure detached worker always writes result.json
        err_result = {
            "task_id": task_id,
            "status": "failed",
            "error": str(exc),
            "job_dir": str(job_dir),
            "progress_file": str(job_dir / "progress.md"),
            "result_file": str(job_dir / "result.json"),
        }
        try:
            atomic_write_json(job_dir / "result.json", err_result)
        except OSError:
            pass
        return 1


async def _cmd_status(args: argparse.Namespace) -> int:
    info = inspect_job(args.task_id)
    _print_json(info)
    return 0 if info.get("ok") else 1


_TERMINAL_JOB_STATUSES = ("completed", "failed", "timeout", "cancelled")


def _meta_terminal_without_result(meta: dict[str, Any]) -> bool:
    status = meta.get("status")
    if status not in _TERMINAL_JOB_STATUSES:
        return False
    pid = meta.get("worker_pid") or meta.get("pid")
    if not is_pid_alive(pid):
        return True
    return bool(meta.get("finished_at")) and status in ("failed", "timeout", "cancelled")


def _meta_failure_payload(task_id: str, meta: dict[str, Any]) -> dict[str, Any]:
    payload = dict(meta)
    payload["task_id"] = str(payload.get("task_id") or task_id)
    status = payload.get("status") or "failed"
    payload["status"] = status
    payload["ok"] = False
    payload["turns_completed"] = payload.get("turns_completed", 0)
    if not payload.get("error"):
        payload["error"] = f"Task ended with status={status} but result.json was not persisted"
    payload.pop("result_file", None)
    return payload


async def _cmd_wait(args: argparse.Namespace) -> int:
    task_id = args.task_id
    wait_seconds = max(0, int(args.wait_seconds))
    poll_interval = max(0.1, float(args.poll_interval))
    quiet = _is_quiet(args)
    events_path = get_job_dir(task_id) / "events.jsonl"
    events_offset = 0
    start = time.monotonic()

    def _drain_events() -> None:
        nonlocal events_offset
        if quiet:
            return
        evs, events_offset = read_job_events(events_path, events_offset)
        for ev in evs:
            _stderr_event_printer(ev)

    while True:
        _drain_events()
        result = read_job_result(task_id)
        if result is not None:
            _drain_events()
            _print_task_json(result, full_json=bool(getattr(args, "full_json", False)))
            return 0 if result.get("status") == "completed" else 1

        meta = read_job_meta(task_id)
        if meta is None:
            _print_json({"ok": False, "error": f"Unknown job task_id: {task_id}"})
            return 2

        if _meta_terminal_without_result(meta):
            _drain_events()
            result = read_job_result(task_id)
            if result is not None:
                _print_task_json(result, full_json=bool(getattr(args, "full_json", False)))
                return 0 if result.get("status") == "completed" else 1
            _print_task_json(
                _meta_failure_payload(task_id, meta),
                full_json=bool(getattr(args, "full_json", False)),
            )
            return 1

        pid = meta.get("worker_pid") or meta.get("pid")
        if pid and not is_pid_alive(pid):
            _drain_events()
            # Re-check result.json once in case worker finished just before exiting
            result = read_job_result(task_id)
            if result is not None:
                _print_task_json(result, full_json=bool(getattr(args, "full_json", False)))
                return 0 if result.get("status") == "completed" else 1
            info = inspect_job(task_id)
            _print_task_json(info, full_json=bool(getattr(args, "full_json", False)))
            return 1

        if wait_seconds > 0 and (time.monotonic() - start) >= wait_seconds:
            info = inspect_job(task_id)
            _print_task_json(info, full_json=bool(getattr(args, "full_json", False)))
            return 0

        await asyncio.sleep(poll_interval)


async def _cmd_watch(args: argparse.Namespace) -> int:
    poll_interval = max(0.1, float(args.poll_interval))
    follow = not bool(args.no_follow)

    if args.task_id:
        meta = read_job_meta(args.task_id)
        result = read_job_result(args.task_id)
        if meta is None and result is None:
            print(f"Unknown job task_id: {args.task_id}", file=sys.stderr)
            return 2
        watched_ids = [args.task_id]
        discover_new = False
    else:
        recent = list_jobs(limit=30)
        running_ids = active_jobs() or [j["task_id"] for j in recent if j.get("status") == "running"]
        if running_ids:
            watched_ids = running_ids
            discover_new = True
        elif recent:
            watched_ids = [recent[0]["task_id"]]
            discover_new = False
        else:
            print("No ligong runs found yet.", file=sys.stderr)
            return 0

    offsets: dict[str, int] = {tid: 0 for tid in watched_ids}
    finished: set[str] = set()
    failure_payloads: list[dict[str, Any]] = []
    printed_any = False

    def _job_done(tid: str) -> bool:
        if read_job_result(tid) is not None:
            return True
        meta = read_job_meta(tid)
        if meta is None:
            return True
        if _meta_terminal_without_result(meta):
            return True
        pid = meta.get("worker_pid") or meta.get("pid")
        return bool(pid and not is_pid_alive(pid))

    try:
        while True:
            if discover_new:
                for tid in active_jobs():
                    if tid not in offsets:
                        offsets[tid] = 0
                        watched_ids.append(tid)

            for tid in watched_ids:
                if tid in finished:
                    continue
                ev_path = get_job_dir(tid) / "events.jsonl"
                evs, new_off = read_job_events(ev_path, offsets.get(tid, 0))
                offsets[tid] = new_off
                for ev in evs:
                    print(format_event_line(ev), flush=True)
                    printed_any = True
                if tid not in finished and _job_done(tid):
                    # Drain any trailing events written right before exit
                    evs2, new_off2 = read_job_events(ev_path, offsets.get(tid, 0))
                    offsets[tid] = new_off2
                    for ev in evs2:
                        print(format_event_line(ev), flush=True)
                        printed_any = True
                    if read_job_result(tid) is None:
                        meta = read_job_meta(tid)
                        if meta is not None and _meta_terminal_without_result(meta):
                            failure_payloads.append(_meta_failure_payload(tid, meta))
                    finished.add(tid)

            if not follow or len(finished) >= len(watched_ids):
                break
            await asyncio.sleep(poll_interval)
    except KeyboardInterrupt:
        return 0

    if failure_payloads:
        for payload in failure_payloads:
            _print_task_json(payload, full_json=False)
        return 1
    if not printed_any:
        for tid in watched_ids:
            info = inspect_job(tid)
            badge = task_icon(
                read_only=bool(info.get("read_only")),
                output_dir=info.get("output_dir"),
                batch=bool(info.get("batch")),
            )
            print(
                f"{badge} {tid} | status={info.get('status')} | turns={info.get('turns_completed', 0)} "
                f"| trace={info.get('progress_file', '')}",
                flush=True,
            )
    return 0


async def _cmd_jobs(args: argparse.Namespace) -> int:
    jobs = list_jobs(limit=args.limit)
    _print_json({"ok": True, "count": len(jobs), "jobs": jobs})
    return 0


async def _cmd_prune(args: argparse.Namespace) -> int:
    _print_json(prune_jobs(args.days, apply=args.apply))
    return 0


async def _cmd_stop(args: argparse.Namespace) -> int:
    res = stop_job(args.task_id, force=args.force)
    _print_json(res)
    return 0 if res.get("ok") else 1


async def _run_one_batch_item(
    item: Any, idx: int, default_cwd: str, args: argparse.Namespace, sem: asyncio.Semaphore
) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {
            "name": f"task-{idx + 1}",
            "status": "failed",
            "error": f"Batch item at index {idx} must be a JSON object, got {type(item).__name__}",
        }
    async with sem:
        name = str(item.get("name") or item.get("worktree_name") or f"part-{idx + 1}")
        prompt = str(item.get("prompt") or "").strip()
        if not prompt:
            return {"name": name, "status": "failed", "error": "Empty prompt in batch item"}
        cwd = str(item.get("cwd") or default_cwd)
        use_wt = bool(item.get("use_worktree", not args.no_worktree))
        wt_name = item.get("worktree_name") or (name if use_wt else None)
        model = item.get("model") if item.get("model") is not None else args.model
        effort = (
            item.get("reasoning_effort")
            if item.get("reasoning_effort") is not None
            else args.reasoning_effort
        )
        timeout = int(item.get("timeout", item.get("max_runtime", args.timeout)))
        idle_timeout = int(item.get("idle_timeout", args.idle_timeout))
        max_turns = int(item.get("max_turns", args.max_turns))
        no_edit_turns = int(item.get("no_edit_turns", args.no_edit_turns))
        max_diff = int(item.get("max_diff_chars", args.max_diff_chars))

        raw_perm = item.get("permission_mode")
        perm_mode = args.permission_mode if raw_perm is None else raw_perm
        raw_backend = item.get("backend")
        item_backend = args.backend if raw_backend is None else raw_backend
        if item_backend is None:
            item_backend = _resolve_rule_backend(None, cwd)
        baseline = None
        if use_wt and not (args.read_only or bool(item.get("read_only"))):
            item_root = getattr(args, "_worktree_item_roots", {}).get(idx)
            if item_root:
                baseline_errors = getattr(args, "_worktree_baseline_errors", {})
                if item_root in baseline_errors:
                    raise ValueError(baseline_errors[item_root])
                baseline = getattr(args, "_worktree_baselines", {}).get(item_root)
        prepare_kwargs: dict[str, Any] = {
            "use_worktree": use_wt,
            "read_only": args.read_only or bool(item.get("read_only")),
            "output_dir": item.get("output_dir"),
            "worktree_name": wt_name,
            "model": model,
            "reasoning_effort": effort,
            "permission_mode": perm_mode,
            "backend": item_backend,
            "summary": item.get("summary"),
        }
        if baseline is not None:
            prepare_kwargs["baseline"] = baseline
        record = await _prepare_task_record(prompt, cwd, **prepare_kwargs)
        record.is_batch = True
        await _execute_task(
            record,
            reasoning_effort=effort,
            permission_mode=perm_mode,
            resume_session_id=item.get("resume"),
            append_system_prompt=item.get("append_system_prompt", args.append_system_prompt),
            timeout_seconds=timeout,
            idle_timeout_seconds=idle_timeout,
            max_turns=max_turns,
            no_edit_turns=no_edit_turns,
            max_diff_chars=max_diff,
            strict_mcp_config=not args.allow_external_mcp,
            label=name,
            summary=item.get("summary"),
            on_event=None if _is_quiet(args) else _stderr_event_printer,
        )
        out = record.to_full_dict()
        out["name"] = name
        return out


async def _cmd_batch(args: argparse.Namespace) -> int:
    try:
        check_recursion_guard()
    except RuntimeError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 2

    raw = Path(args.tasks_file).read_text(encoding="utf-8")
    spec = json.loads(raw)
    items = spec.get("tasks") if isinstance(spec, dict) else spec
    if not isinstance(items, list) or not items:
        _print_json({"ok": False, "error": "tasks-file must be a non-empty JSON array or {'tasks': [...]}"})
        return 2

    started = time.time()
    limit = int(args.concurrency)
    sem = asyncio.Semaphore(limit) if limit > 0 else asyncio.Semaphore(len(items))

    item_roots: dict[int, str] = {}
    baselines: dict[str, dict[str, Any]] = {}
    baseline_errors: dict[str, str] = {}
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if not str(item.get("prompt") or "").strip():
            continue
        if not bool(item.get("use_worktree", not args.no_worktree)):
            continue
        if args.read_only or bool(item.get("read_only")):
            continue
        task_cwd = str(item.get("cwd") or args.cwd)
        try:
            cwd_path = await asyncio.to_thread(
                lambda path=task_cwd: Path(path).expanduser().resolve()
            )
            if not await asyncio.to_thread(cwd_path.is_dir):
                continue
            root = await get_git_toplevel(str(cwd_path))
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
    args._worktree_item_roots = item_roots
    args._worktree_baselines = baselines
    args._worktree_baseline_errors = baseline_errors

    results = await asyncio.gather(
        *[_run_one_batch_item(item, idx, args.cwd, args, sem) for idx, item in enumerate(items)],
        return_exceptions=True,
    )

    formatted: list[dict[str, Any]] = []
    all_ok = True
    for idx, res in enumerate(results):
        if isinstance(res, Exception):
            all_ok = False
            raw_item = items[idx]
            name = (
                raw_item.get("name", f"task-{idx + 1}")
                if isinstance(raw_item, dict)
                else f"task-{idx + 1}"
            )
            formatted.append({"name": name, "status": "failed", "error": str(res)})
        else:
            if res.get("status") != "completed":
                all_ok = False
            formatted.append(res)

    total_worker_est = 0
    total_boundary_est = 0
    for item_res in formatted:
        usage = item_res.get("usage") if isinstance(item_res, dict) else None
        if isinstance(usage, dict) and isinstance(usage.get("worker_tokens_est"), int):
            total_worker_est += int(usage["worker_tokens_est"])
            total_boundary_est += int(usage.get("boundary_tokens_est") or 0)
    batch_payload: dict[str, Any] = {
        "ok": all_ok,
        "total": len(formatted),
        "completed": sum(1 for r in formatted if r.get("status") == "completed"),
        "duration_seconds": round(time.time() - started, 2),
        "results": formatted,
    }
    batch_offload = format_offload_summary(
        total_worker_est,
        total_boundary_est,
        source="batch_aggregate",
        brain_turn_tokens=read_antigravity_turn_tokens(since_ts=started),
    )
    if batch_offload:
        batch_payload["offload_hint"] = batch_offload["offload_hint"]
        batch_payload["offload"] = batch_offload

    pending_worktrees = [
        str(item["task_id"])
        for item in formatted
        if isinstance(item, dict)
        and item.get("task_id")
        and item.get("worktree_path")
        and not item.get("worktree_auto_cleaned")
        and item.get("status") not in ("running", "queued")
    ]
    if pending_worktrees:
        batch_payload["pending_worktrees"] = pending_worktrees
        batch_payload["cleanup_hint"] = build_pending_worktrees_hint(pending_worktrees)

    _print_task_json(
        batch_payload,
        full_json=bool(getattr(args, "full_json", False)),
    )
    return 0 if all_ok else 1


def _resolve_worktree_target(
    args: argparse.Namespace, *, require_branch: bool
) -> tuple[str | None, str | None, str | None, str | None, str | None, int]:
    """Resolve (repo, worktree, branch, task_id, error, exit_code) from task_id or explicit flags."""
    task_id = getattr(args, "task_id", None)
    has_explicit = any(getattr(args, attr, None) for attr in ("repo", "worktree", "branch"))

    if task_id and has_explicit:
        return (
            None,
            None,
            None,
            None,
            "Pass either <task_id> or explicit --repo/--worktree/--branch flags, not both.",
            2,
        )

    if task_id:
        try:
            job_dir = get_job_dir(task_id)
            meta = read_job_meta(task_id)
        except ValueError as exc:
            return None, None, None, None, str(exc), 2
        if job_dir.is_symlink() or not meta or meta.get("task_id") != task_id:
            return None, None, None, None, f"Unknown job task_id: {task_id}", 1
        repo = meta.get("repo_dir")
        worktree = meta.get("worktree_path")
        branch = meta.get("branch")
        if not repo or not worktree or (require_branch and not branch):
            return (
                None,
                None,
                None,
                None,
                f"Task {task_id} has no worktree/branch recorded.",
                1,
            )
        return str(repo), str(worktree), str(branch) if branch else None, task_id, None, 0

    if not args.repo or not args.worktree or (require_branch and not args.branch):
        needed = "--repo, --worktree, and --branch" if require_branch else "--repo and --worktree"
        return (
            None,
            None,
            None,
            None,
            f"Pass <task_id> or explicit {needed}.",
            2,
        )
    return args.repo, args.worktree, args.branch, None, None, 0


async def _cmd_review(args: argparse.Namespace) -> int:
    result = await review_qoder_worktree(args.task_id)
    _print_json(result)
    return 0 if result["ok"] else 1


async def _cmd_merge(args: argparse.Namespace) -> int:
    repo, worktree, branch, task_id, err, code = _resolve_worktree_target(
        args, require_branch=True
    )
    if err or repo is None or worktree is None or branch is None:
        _print_json({"ok": False, "conflict": False, "error": err or "Invalid merge target"})
        return code
    res = await merge_worktree_branch(
        repo,
        worktree,
        branch,
        commit_message=args.message,
        cleanup=not args.no_cleanup,
        task_id=task_id,
    )
    _print_json(res)
    return 0 if res.get("ok") else 1


async def _cmd_clean(args: argparse.Namespace) -> int:
    repo, worktree, branch, task_id, err, code = _resolve_worktree_target(
        args, require_branch=False
    )
    if err or repo is None or worktree is None:
        _print_json({"ok": False, "error": err or "Invalid clean target"})
        return code
    res = await remove_worktree(
        repo,
        worktree,
        branch=branch,
        delete_branch=bool(branch),
        force=args.force,
        task_id=task_id,
    )
    _print_json(res)
    return 0 if res.get("ok") else 1


async def _cmd_models(_args: argparse.Namespace) -> int:
    res = await list_qoder_models()
    _print_json(res)
    return 0 if res.get("ok") else 1


async def _probe_cmd(cmd: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    try:
        return await run_simple_cmd(cmd, timeout=timeout)
    except OSError as exc:
        return -1, "", str(exc)


async def _cmd_doctor(_args: argparse.Namespace) -> int:
    qbin = _resolve_qoder_bin()
    q_rc, q_out, q_err = await _probe_cmd([qbin, "--version"], timeout=10.0)

    cbin = resolve_codex_bin()
    c_rc, c_out, c_err = await _probe_cmd([cbin, "--version"], timeout=10.0)

    git_bin = shutil.which("git")
    if git_bin:
        g_rc, g_out, g_err = await _probe_cmd([git_bin, "--version"], timeout=10.0)
    else:
        g_rc, g_out, g_err = -1, "", "git not found on PATH"

    bwrap_bin = shutil.which("bwrap")
    read_only_ready = False
    read_only_error: str | None = None
    if not bwrap_bin:
        read_only_error = "bubblewrap (bwrap) not found on PATH"
    else:
        true_bin = shutil.which("true") or "/bin/true"
        b_rc, _, b_err = await _probe_cmd(
            [
                bwrap_bin,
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
                "--",
                true_bin,
            ],
            timeout=5.0,
        )
        read_only_ready = b_rc == 0
        if not read_only_ready:
            read_only_error = b_err.strip() or f"bwrap probe exited with code {b_rc}"

    default_backend = resolve_backend_name(None)
    qoder_impl = get_backend("qoder")
    codex_impl = get_backend("codex")
    default_backend_impl = get_backend(default_backend)
    primary_ok = q_rc == 0 if default_backend == "qoder" else c_rc == 0
    primary_err = q_err.strip() if default_backend == "qoder" and q_rc != 0 else (
        c_err.strip() if default_backend == "codex" and c_rc != 0 else ""
    )
    qoder_ver = q_out.strip() or None
    qoder_warning = qoder_version_warning(qoder_ver) if q_rc == 0 else None
    warnings = [w for w in (qoder_warning,) if w]
    errors = [e for e in (primary_err, g_err.strip() if g_rc != 0 else "") if e]
    ok = primary_ok and g_rc == 0
    _print_json(
        {
            "ok": ok,
            "default_backend": default_backend,
            "backends": {
                "qoder": {
                    "ok": q_rc == 0,
                    "bin": qbin,
                    "version": qoder_ver,
                    "recommended_min_version": ".".join(
                        str(x) for x in RECOMMENDED_QODER_VERSION
                    ),
                    "default_model": qoder_impl.resolve_model(None),
                    "default_reasoning_effort": qoder_impl.resolve_reasoning_effort(None),
                    "warning": qoder_warning,
                    "error": q_err.strip() if q_rc != 0 else None,
                },
                "codex": {
                    "ok": c_rc == 0,
                    "bin": cbin,
                    "version": c_out.strip() or None,
                    "default_model": codex_impl.resolve_model(None),
                    "default_reasoning_effort": codex_impl.resolve_reasoning_effort(None),
                    "error": c_err.strip() if c_rc != 0 else None,
                },
            },
            "qodercli_bin": qbin,
            "qodercli_version": qoder_ver,
            "git_bin": git_bin,
            "git_version": g_out.strip() or None,
            "bwrap_bin": bwrap_bin,
            "read_only_ready": read_only_ready,
            "read_only_error": read_only_error,
            "default_model": default_backend_impl.resolve_model(None),
            "default_reasoning_effort": default_backend_impl.resolve_reasoning_effort(None),
            "default_idle_timeout_seconds": _resolve_idle_timeout(None),
            "default_max_runtime_seconds": _resolve_max_runtime(None),
            "default_max_turns": _resolve_max_turns(None),
            "default_no_edit_turns": _resolve_no_edit_turns(None),
            "auto_delegation_mode": get_global_mode()["mode"],
            "delegation_profile": get_global_mode()["effective_profile"],
            "warnings": warnings,
            "error": "; ".join(errors) or None,
        }
    )
    return 0 if ok else 1


async def _cmd_stats(args: argparse.Namespace) -> int:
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
        _print_json(data)
    else:
        print(format_stats_report(ligong_summary, brain_summary, codex_summary))
    return 0


async def _cmd_rules(args: argparse.Namespace) -> int:
    action = getattr(args, "rules_action", None) or "list"
    state_file = get_state_file_path()
    if action == "add":
        rules = upsert_path_rule(args.path, args.action)
    elif action == "remove":
        _removed, rules = remove_path_rule(args.path)
    else:
        rules = read_path_rules()
    _print_json({"ok": True, "state_file": str(state_file), "path_rules": rules})
    return 0


def _callable_accepts_kwarg(func: Any, name: str) -> bool:
    try:
        return name in inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False


async def _cmd_setup(args: argparse.Namespace) -> int:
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
        _print_json({"ok": False, "error": str(exc)})
        return 2
    _print_json(result)
    return 0 if result.get("ok") else 1


async def _cmd_hook(_args: argparse.Namespace) -> int:
    return run_stdio_hook()


async def _cmd_on(args: argparse.Namespace) -> int:
    res = set_global_mode(True, dry_run=args.dry_run)
    _print_json(res)
    return 0


async def _cmd_off(args: argparse.Namespace) -> int:
    res = set_global_mode(False, dry_run=args.dry_run)
    _print_json(res)
    return 0


async def _cmd_mode(args: argparse.Namespace) -> int:
    target = getattr(args, "target", None)
    if target is None or target == "status":
        _print_json(get_global_mode())
        return 0
    if target == "toggle":
        current = get_global_mode()["enabled"]
        _print_json(set_global_mode(not current, dry_run=args.dry_run))
        return 0
    if target in ("heavy", "balanced", "eco"):
        _print_json(set_global_mode(True, profile=target, dry_run=args.dry_run))
        return 0
    _print_json(set_global_mode(target == "on", dry_run=args.dry_run))
    return 0


async def _cmd_model(args: argparse.Namespace) -> int:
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
        _print_json(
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
    _print_json(res)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ligong",
        description=(
            "Ligong (力工) — Activity-watched, zero-polling CLI wrapper for qodercli with git worktree isolation. "
            f"Defaults: model={DEFAULT_MODEL_FALLBACK}, reasoning_effort={DEFAULT_REASONING_EFFORT_FALLBACK}, "
            f"idle_timeout={DEFAULT_IDLE_TIMEOUT_SECONDS}s, max_runtime={DEFAULT_MAX_RUNTIME_SECONDS}s."
        ),
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common_exec_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--cwd", required=True, help="Target repository or working directory.")
        p.add_argument(
            "-b",
            "--backend",
            choices=list(SUPPORTED_BACKENDS),
            default=None,
            help=f"Worker CLI backend (default: LIGONG_DEFAULT_BACKEND or {DEFAULT_BACKEND_FALLBACK}).",
        )
        p.add_argument("-m", "--model", default=None, help=f"Worker model override (qoder default: {DEFAULT_MODEL_FALLBACK}).")
        p.add_argument("--no-worktree", action="store_true", help="Allow direct writes to --cwd without isolation.")
        p.add_argument("--read-only", action="store_true", help="Expose host files read-only via Linux bubblewrap. No worktree.")
        p.add_argument(
            "--summary",
            default=None,
            help="Short Chinese description shown on hover in the VS Code console.",
        )
        p.add_argument("--reasoning-effort", default=None, help=f"Reasoning effort (default: {DEFAULT_REASONING_EFFORT_FALLBACK}).")
        p.add_argument("--permission-mode", default="bypass_permissions", help="qodercli permission mode.")
        p.add_argument("--append-system-prompt", default=None, help="Extra system prompt constraints.")
        p.add_argument("--allow-external-mcp", action="store_true", help="Do not pass --strict-mcp-config (slower startup).")
        p.add_argument(
            "--idle-timeout",
            type=int,
            default=_resolve_idle_timeout(None),
            help=(
                "Stall watchdog in seconds: only interrupts if qodercli emits zero events for this long "
                f"(default: {DEFAULT_IDLE_TIMEOUT_SECONDS}, 0 = disabled)."
            ),
        )
        p.add_argument(
            "--max-runtime",
            "--timeout",
            dest="timeout",
            type=int,
            default=_resolve_max_runtime(None),
            help=(
                "Overall safety ceiling in seconds per task "
                f"(default: {DEFAULT_MAX_RUNTIME_SECONDS}, 0 = unlimited; active tasks are NOT cut off early)."
            ),
        )
        p.add_argument(
            "--max-turns",
            type=int,
            default=_resolve_max_turns(None),
            help=(
                "Safety ceiling on worker turns per task "
                f"(default: {DEFAULT_MAX_TURNS}, 0 = unlimited)."
            ),
        )
        p.add_argument(
            "--no-edit-turns",
            type=int,
            default=_resolve_no_edit_turns(None),
            help=(
                "Anti-spin guardrail for write tasks: stop and escalate to Brain if this many turns pass "
                f"with zero file edits (default: {DEFAULT_NO_EDIT_SPIN_TURNS}, 0 = disabled; ignored for --read-only)."
            ),
        )
        p.add_argument("--max-diff-chars", type=int, default=25000, help="Max git diff chars in output (default: 25000).")
        p.add_argument("-q", "--quiet", action="store_true", help="Suppress live 1-line progress heartbeats on stderr.")
        p.add_argument(
            "--full-json",
            action="store_true",
            help="Emit full indented JSON including null/empty fields (disk result.json is always full).",
        )

    def add_single_task_flags(p: argparse.ArgumentParser) -> None:
        add_common_exec_flags(p)
        p.add_argument("--output-dir", help="Dedicated empty report directory outside the project (requires --read-only).")
        p.add_argument("--worktree-name", default=None, help="Custom suffix for worktree dir and branch.")
        p.add_argument("--name", default=None, help="Short English slug label for --read-only / --no-worktree runs (e.g. review-pr1).")
        p.add_argument("-r", "--resume", default=None, help="Resume a previous qodercli session_id.")
        p.add_argument("-f", "--prompt-file", default=None, help="Read task prompt from a file.")
        p.add_argument("prompt", nargs="*", help="Task prompt (or pipe via stdin / --prompt-file).")

    # ligong run
    p_run = sub.add_parser("run", help="Run one task via qodercli and emit structured JSON + git diff.")
    add_single_task_flags(p_run)

    # ligong start (detached persistent background job)
    p_start = sub.add_parser(
        "start",
        help="Launch a detached persistent job that survives shell disconnects; check with `ligong wait` / `ligong status`.",
    )
    add_single_task_flags(p_start)

    # ligong status / wait / jobs / stop
    p_status = sub.add_parser("status", help="Inspect live progress or final result of a job by task_id.")
    p_status.add_argument("task_id", help="Job task_id (e.g. q-1a2b3c4d).")

    p_wait = sub.add_parser("wait", help="Wait for a detached job to finish and emit its full JSON result.")
    p_wait.add_argument("task_id", help="Job task_id (e.g. q-1a2b3c4d).")
    p_wait.add_argument(
        "--wait-seconds",
        type=int,
        default=0,
        help="Optional wait window in seconds (0 = wait until finished; never kills the job).",
    )
    p_wait.add_argument("-q", "--quiet", action="store_true", help="Suppress live progress lines on stderr while waiting.")
    p_wait.add_argument("--full-json", action="store_true", help="Emit full indented JSON including null/empty fields.")
    p_wait.add_argument("--poll-interval", type=float, default=0.5, help=argparse.SUPPRESS)

    p_watch = sub.add_parser(
        "watch",
        help="Live-stream thinking & tool-call progress for active or recent ligong runs in your terminal.",
    )
    p_watch.add_argument("task_id", nargs="?", default=None, help="Optional task_id (defaults to all running jobs, or latest run).")
    p_watch.add_argument("--no-follow", action="store_true", help="Print recorded trace and exit immediately.")
    p_watch.add_argument("--poll-interval", type=float, default=0.5, help=argparse.SUPPRESS)

    p_jobs = sub.add_parser("jobs", help="List recent ligong runs and detached jobs.")
    p_jobs.add_argument("--limit", type=int, default=20, help="Max jobs to list (default: 20).")

    prune = sub.add_parser("prune", help="Preview or remove old, completed local job records.")
    prune.add_argument("--days", type=int, required=True, help="Minimum age in days (at least 1).")
    prune.add_argument("--apply", action="store_true", help="Delete the listed records. Default is a preview.")

    p_stop = sub.add_parser("stop", help="Gracefully stop a running detached job (SIGINT -> SIGTERM -> SIGKILL).")
    p_stop.add_argument("task_id", help="Job task_id to stop.")
    p_stop.add_argument("--force", action="store_true", help="After 5s stop only a verified detached worker and its children (Linux).")

    # internal detached worker / lifecycle hook entrypoints
    p_worker = sub.add_parser("_worker", help=argparse.SUPPRESS)
    p_worker.add_argument("--job-dir", required=True)
    sub.add_parser("_hook", help=argparse.SUPPRESS)

    # ligong batch
    p_batch = sub.add_parser(
        "batch",
        help="Run multiple subtasks in parallel inside one process (1 single wakeup when all finish).",
    )
    add_common_exec_flags(p_batch)
    p_batch.add_argument("--tasks-file", required=True, help="JSON file containing a list of {name, prompt, ...} tasks.")
    p_batch.add_argument(
        "--concurrency",
        type=int,
        default=0,
        help="Max parallel workers (default: 0 = unlimited; pass N > 0 to cap concurrency).",
    )

    # ligong merge
    review = sub.add_parser("review", help="Refresh the merge snapshot and show the full diff without a model call.")
    review.add_argument("task_id", help="Finished task that owns the worktree.")

    p_merge = sub.add_parser(
        "merge",
        help="Apply worktree changes into the target working tree (no commit unless -m) and clean up.",
    )
    p_merge.add_argument("task_id", nargs="?", default=None, help="Task ID (e.g. q-1a2b3c4d) to resolve repo/worktree/branch automatically.")
    p_merge.add_argument("--repo", default=None, help="Path to main git repository (legacy explicit mode).")
    p_merge.add_argument("--worktree", default=None, help="Path to the task worktree (legacy explicit mode).")
    p_merge.add_argument("--branch", default=None, help="Branch name created for the task (legacy explicit mode).")
    p_merge.add_argument(
        "-m",
        "--message",
        default=None,
        help="Create one explicit commit with this message (default: land into working tree without auto-commit).",
    )
    p_merge.add_argument("--no-cleanup", action="store_true", help="Keep worktree and branch after merge.")

    # ligong clean
    p_clean = sub.add_parser("clean", help="Remove a task worktree (and optionally delete its branch).")
    p_clean.add_argument("task_id", nargs="?", default=None, help="Task ID (e.g. q-1a2b3c4d) to resolve repo/worktree/branch automatically.")
    p_clean.add_argument("--repo", default=None, help="Path to main git repository (legacy explicit mode).")
    p_clean.add_argument("--worktree", default=None, help="Path to the task worktree (legacy explicit mode).")
    p_clean.add_argument("--branch", default=None, help="Optional branch name to delete (legacy explicit mode).")
    p_clean.add_argument("--force", action="store_true", help="Force removal even with uncommitted changes.")

    # ligong models / model / doctor
    sub.add_parser("models", help="List available Qoder CLI models.")
    p_model = sub.add_parser(
        "model",
        help="Inspect or switch the default Ligong worker model, reasoning effort, and backend.",
    )
    p_model.add_argument(
        "model",
        nargs="?",
        default=None,
        help="New default worker model (e.g. Auto, Fast, DeepSeek-Flash, Qwen4-Max, Ultimate).",
    )
    p_model.add_argument(
        "-b",
        "--backend",
        choices=list(SUPPORTED_BACKENDS),
        default=None,
        help="Switch or target default worker backend (qoder / codex).",
    )
    p_model.add_argument(
        "-e",
        "--effort",
        default=None,
        help="Default reasoning effort (auto / max / xhigh / high / medium / low / none).",
    )
    p_model.add_argument(
        "--reset",
        action="store_true",
        help="Reset persisted worker model/backend/effort preferences to built-in defaults.",
    )
    p_model.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without writing state.json.",
    )
    sub.add_parser("doctor", help="Quick health check for qodercli and ligong defaults.")

    # ligong setup
    p_setup = sub.add_parser(
        "setup",
        help="Install/refresh Ligong rules, runtime hooks, or the VS Code status bar extension (antigravity/codex/claude/vscode).",
    )
    p_setup.add_argument(
        "brain",
        choices=["antigravity", "codex", "claude", "vscode"],
        help="Target brain or editor integration to configure.",
    )
    p_setup.add_argument("--with-mcp", action="store_true", help="Also configure the ligong MCP server (codex).")
    p_setup.add_argument(
        "--no-hooks",
        action="store_true",
        help="Skip installing runtime lifecycle hooks (antigravity).",
    )
    p_setup.add_argument("--dry-run", action="store_true", help="Preview changes without writing any files.")
    p_setup.add_argument(
        "--dev",
        action="store_true",
        help="Symlink local vscode-ligong/ directly for dev hot-reload (vscode target only).",
    )

    # ligong rules (per-directory routing policy)
    p_rules = sub.add_parser(
        "rules",
        help="Inspect or edit directory-level routing rules (`disable` / `codex` / `qoder`).",
    )
    rules_sub = p_rules.add_subparsers(dest="rules_action")
    rules_sub.add_parser("list", help="List configured directory routing rules.")
    p_rules_add = rules_sub.add_parser("add", help="Add or update a directory routing rule.")
    p_rules_add.add_argument("path", help="Directory path prefix or plain directory name (e.g. personal).")
    p_rules_add.add_argument("action", choices=list(VALID_PATH_RULE_ACTIONS), help="Rule action.")
    p_rules_remove = rules_sub.add_parser("remove", help="Remove a directory routing rule.")
    p_rules_remove.add_argument("path", help="Rule path or directory name to remove.")

    # ligong on / off / mode (global switch)
    p_on = sub.add_parser(
        "on",
        help="Enable global Ligong auto-delegation across all configured Brains and runtime hooks.",
    )
    p_on.add_argument("--dry-run", action="store_true", help="Preview changes without writing any files.")

    p_off = sub.add_parser(
        "off",
        help="Pause global Ligong auto-delegation (Brain-direct mode for max speed; explicit `ligong` CLI still works).",
    )
    p_off.add_argument("--dry-run", action="store_true", help="Preview changes without writing any files.")

    p_mode = sub.add_parser(
        "mode",
        help="Inspect or switch global Ligong delegation mode (`heavy` / `balanced` / `eco` / `on` / `off` / `toggle` / `status`).",
    )
    p_mode.add_argument(
        "target",
        nargs="?",
        choices=["on", "off", "toggle", "status", "heavy", "balanced", "eco"],
        default=None,
        help="Optional mode or delegation profile (`status` when omitted).",
    )
    p_mode.add_argument("--dry-run", action="store_true", help="Preview changes without writing any files.")

    # ligong stats
    p_stats = sub.add_parser(
        "stats",
        help="Show token & workload telemetry for ligong tasks and Brain transcripts.",
    )
    p_stats.add_argument("--days", type=int, default=None, help="Only include entries from the last N days.")
    p_stats.add_argument("--json", action="store_true", help="Emit JSON instead of a human-readable report.")
    p_stats.add_argument("--brain", choices=["all", "antigravity", "codex", "none"], default="all", help="Which brain(s) to include (default: all).")
    p_stats.add_argument("--no-brain", action="store_true", help="Skip Brain transcript comparison (alias for --brain none).")
    p_stats.add_argument("--stats-file", default=None, help="Override the stats ledger JSONL file.")

    return parser


def main(argv: list[str] | None = None) -> None:
    raw_argv = argv if argv is not None else sys.argv[1:]
    if raw_argv == ["_hook"]:
        raise SystemExit(run_stdio_hook())
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "run": _cmd_run,
        "start": _cmd_start,
        "status": _cmd_status,
        "wait": _cmd_wait,
        "watch": _cmd_watch,
        "jobs": _cmd_jobs,
        "prune": _cmd_prune,
        "stop": _cmd_stop,
        "_worker": _cmd_worker,
        "_hook": _cmd_hook,
        "batch": _cmd_batch,
        "review": _cmd_review,
        "merge": _cmd_merge,
        "clean": _cmd_clean,
        "models": _cmd_models,
        "model": _cmd_model,
        "doctor": _cmd_doctor,
        "stats": _cmd_stats,
        "setup": _cmd_setup,
        "rules": _cmd_rules,
        "on": _cmd_on,
        "off": _cmd_off,
        "mode": _cmd_mode,
    }
    try:
        rc = asyncio.run(handlers[args.command](args))
    except (ValueError, OSError, RuntimeError) as exc:
        _print_json({"ok": False, "status": "failed", "error": str(exc)})
        rc = 2
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
