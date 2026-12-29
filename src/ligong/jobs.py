from __future__ import annotations

import heapq
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from .processes import force_stop_worker

DEFAULT_RUNS_DIR = Path.home() / ".cache" / "ligong" / "runs"


def get_runs_dir(runs_dir: Path | None = None) -> Path:
    if runs_dir is not None:
        return Path(runs_dir)
    env = os.environ.get("LIGONG_RUNS_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return DEFAULT_RUNS_DIR


def get_job_dir(task_id: str, runs_dir: Path | None = None) -> Path:
    if not task_id or Path(task_id).name != task_id or task_id in (".", ".."):
        raise ValueError("Expected a task ID, not a filesystem path")
    return get_runs_dir(runs_dir) / task_id


def atomic_write_json(path: Path, data: dict[str, Any], *, create_only: bool = False) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as fh:
        tmp = Path(fh.name)
        try:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            if not create_only:
                tmp.replace(path)
            else:
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass  # A fast worker has already published newer state.
        finally:
            tmp.unlink(missing_ok=True)


def init_progress_log(
    progress_path: Path,
    *,
    task_id: str,
    model: str | None,
    reasoning_effort: str | None,
    exec_cwd: str,
    prompt: str,
) -> None:
    progress_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    header = (
        f"# Ligong Run `{task_id}`\n\n"
        f"- **Model**: `{model or 'default'}` (`{reasoning_effort or 'default'}`)\n"
        f"- **Working dir**: `{exec_cwd}`\n"
        f"- **Started**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
        f"## Prompt\n\n{prompt[:2000]}\n\n"
        f"## Live Progress\n\n"
    )
    progress_path.write_text(header, encoding="utf-8")


def append_progress_entry(
    progress_path: Path,
    *,
    turn: int,
    activity: str,
    text: str | None = None,
    thinking: str | None = None,
) -> None:
    progress_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    ts = time.strftime("%H:%M:%S")
    lines = [f"### Turn {turn} ({ts}) — `{activity}`\n"]
    if thinking and thinking.strip():
        quoted = "\n".join(f"> {ln}" if ln.strip() else ">" for ln in thinking.strip().splitlines())
        lines.append(f"\n> 💭 **Thinking**:\n{quoted}\n")
    if text and text.strip():
        lines.append(f"\n{text.strip()}\n")
    lines.append("\n")
    with progress_path.open("a", encoding="utf-8") as fh:
        fh.write("".join(lines))


def _compact_snippet(text: str | None, max_chars: int = 90) -> str:
    if not text:
        return ""
    flat = " ".join(text.split())
    if len(flat) <= max_chars:
        return flat
    return flat[: max_chars - 1].rstrip() + "…"


def append_job_event(events_path: Path, event: dict[str, Any]) -> None:
    events_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = dict(event)
    payload.setdefault("ts", time.time())
    payload.setdefault("time", time.strftime("%H:%M:%S"))
    with events_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")


def read_job_events(events_path: Path, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    if not events_path.exists():
        return [], offset
    events: list[dict[str, Any]] = []
    try:
        with events_path.open("rb") as fh:
            fh.seek(offset)
            while True:
                line_start = fh.tell()
                raw = fh.readline()
                if not raw:
                    break
                if not raw.endswith(b"\n"):
                    # Wait for complete line write before advancing offset
                    fh.seek(line_start)
                    break
                offset = fh.tell()
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                    if isinstance(obj, dict):
                        events.append(obj)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return events, offset
    return events, offset


def task_icon(
    *,
    read_only: bool = False,
    output_dir: str | None = None,
    batch: bool = False,
) -> str:
    """Return a semantic icon matching the task mode (analysis/review/batch/coding)."""
    if read_only and output_dir:
        return "📊"
    if read_only:
        return "🔍"
    if batch:
        return "⚡"
    return "🛠️"


def format_event_line(event: dict[str, Any]) -> str:
    ts = str(event.get("time") or time.strftime("%H:%M:%S"))
    label = str(event.get("label") or event.get("task_id") or "ligong")
    kind = str(event.get("kind") or "info")
    badge = str(
        event.get("icon")
        or task_icon(
            read_only=bool(event.get("read_only")),
            output_dir=event.get("output_dir"),
            batch=bool(event.get("batch")),
        )
    )
    elapsed = event.get("elapsed_seconds")
    elapsed_str = f" ({round(float(elapsed))}s)" if isinstance(elapsed, (int, float)) else ""

    if kind == "start":
        model = event.get("model") or "default"
        effort = event.get("reasoning_effort") or "default"
        pf = event.get("progress_file") or ""
        tail = f" | trace: {pf}" if pf else ""
        return f"[{ts}] {badge} {label} | start  | {model} ({effort}){tail}"

    if kind == "turn":
        turn = event.get("turn", "?")
        thought = _compact_snippet(event.get("thinking"), 80)
        text = _compact_snippet(event.get("text"), 80)
        tools = event.get("tools") or []
        parts: list[str] = []
        if thought:
            parts.append(f"💭 {thought}")
        elif text and tools:
            parts.append(f"💭 {text}")
        if tools:
            tool_str = ", ".join(str(t) for t in tools[:2])
            if len(tools) > 2:
                tool_str += f" (+{len(tools) - 2})"
            parts.append(f"🔧 {tool_str}")
        elif text:
            parts.append(f"📝 {text}")
        if not parts:
            parts.append(str(event.get("activity") or "working"))
        body = " → ".join(parts)
        return f"[{ts}] {badge} {label} | turn {turn}{elapsed_str} | {body}"

    if kind == "done":
        status = str(event.get("status") or "done")
        icon = {"completed": "✅", "timeout": "⏱️", "cancelled": "🛑"}.get(status, "❌")
        turns = event.get("turns_completed", 0)
        pf = event.get("progress_file") or ""
        err = _compact_snippet(event.get("error"), 120) if status != "completed" else ""
        err_part = f" | {err}" if err else ""
        tail = f" | trace: {pf}" if pf else ""
        return f"[{ts}] {badge} {label} | done{elapsed_str} | {icon} {status} ({turns} turns){err_part}{tail}"

    msg = _compact_snippet(str(event.get("message") or event.get("activity") or ""), 100)
    return f"[{ts}] {badge} {label} | {kind}{elapsed_str} | {msg}"


def append_progress_footer(
    progress_path: Path,
    *,
    status: str,
    duration_seconds: float,
    turns_completed: int,
    error: str | None = None,
) -> None:
    progress_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    ts = time.strftime("%H:%M:%S")
    lines = [
        (
            f"---\n\n**Finished ({ts})**: status=`{status}`, "
            f"turns=`{turns_completed}`, duration=`{duration_seconds}s`\n"
        )
    ]
    if error:
        lines.append(f"\n**Error**: {error}\n")
    with progress_path.open("a", encoding="utf-8") as fh:
        fh.write("".join(lines))


def is_pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_job_meta(task_id: str, runs_dir: Path | None = None) -> dict[str, Any] | None:
    meta_path = get_job_dir(task_id, runs_dir) / "meta.json"
    if not meta_path.exists():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def read_job_result(task_id: str, runs_dir: Path | None = None) -> dict[str, Any] | None:
    result_path = get_job_dir(task_id, runs_dir) / "result.json"
    if not result_path.exists():
        return None
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _mark_job_crashed(job_dir: Path, meta: dict[str, Any], pid: int | None) -> dict[str, Any]:
    """Persist a dead `running` job's meta.json as `crashed` without overwriting a late result.json."""
    if (job_dir / "result.json").exists():
        return meta
    now = time.time()
    updated = dict(meta)
    updated["status"] = "crashed"
    updated["finished_at"] = float(
        meta.get("finished_at") or meta.get("last_event_ts") or meta.get("started_at") or now
    )
    if not updated.get("error"):
        updated["error"] = (
            f"Worker process (pid={pid}) exited unexpectedly before writing result.json."
        )
    try:
        atomic_write_json(job_dir / "meta.json", updated)
    except OSError:
        pass
    return updated


def reconcile_zombie_jobs(
    runs_dir: Path | None = None, *, limit: int = 200, apply: bool = True
) -> list[str]:
    """Self-heal dead `running` jobs whose PIDs exited before writing result.json."""
    root = get_runs_dir(runs_dir)
    if not root.is_dir():
        return []
    reconciled: list[str] = []
    seen: set[str] = set()
    active = root / ".active"

    candidates: list[Path] = []
    if active.is_dir():
        try:
            for marker in active.iterdir():
                if not marker.is_symlink() and marker.is_file():
                    candidates.append(root / marker.name)
        except OSError:
            pass
    if limit > 0:
        try:
            candidates.extend(_recent_dirs(root, limit))
        except OSError:
            pass

    for job_dir in candidates:
        name = job_dir.name
        if name in seen or name.startswith("."):
            continue
        seen.add(name)
        marker = active / name
        if not job_dir.is_dir() or job_dir.is_symlink():
            if apply and marker.is_file() and not marker.is_symlink():
                marker.unlink(missing_ok=True)
            continue
        if (job_dir / "result.json").exists():
            if apply and marker.is_file() and not marker.is_symlink():
                marker.unlink(missing_ok=True)
            continue
        meta = read_job_meta(name, root)
        if not meta:
            if apply and marker.is_file() and not marker.is_symlink():
                marker.unlink(missing_ok=True)
            continue
        if meta.get("status") != "running":
            if apply and marker.is_file() and not marker.is_symlink():
                marker.unlink(missing_ok=True)
            continue
        pid = meta.get("worker_pid") or meta.get("pid")
        if is_pid_alive(pid):
            continue
        if apply:
            _mark_job_crashed(job_dir, meta, pid)
            if marker.is_file() and not marker.is_symlink():
                marker.unlink(missing_ok=True)
        reconciled.append(name)
    return reconciled


def prune_stale_active_markers(runs_dir: Path | None = None) -> int:
    root = get_runs_dir(runs_dir)
    active = root / ".active"
    if not active.is_dir():
        return 0
    try:
        markers = list(active.iterdir())
    except OSError:
        return 0
    removed = 0
    for marker in markers:
        try:
            if marker.is_symlink() or not marker.is_file():
                continue
        except OSError:
            continue
        job_dir = root / marker.name
        meta = read_job_meta(marker.name, root)
        has_result = (job_dir / "result.json").exists()
        dead_running = False
        stale = has_result or meta is None or meta.get("status") != "running"
        if not stale and meta is not None:
            pid = meta.get("worker_pid") or meta.get("pid")
            if not is_pid_alive(pid):
                stale = True
                dead_running = True
        if stale:
            if dead_running and meta is not None and job_dir.is_dir() and not job_dir.is_symlink():
                _mark_job_crashed(job_dir, meta, meta.get("worker_pid") or meta.get("pid"))
            try:
                marker.unlink()
            except OSError:
                continue
            removed += 1
    return removed


def read_progress_tail(progress_path: Path, max_chars: int = 2000) -> str:
    if not progress_path.exists():
        return ""
    try:
        with progress_path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - 4 * max_chars))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    if len(text) <= max_chars:
        return text.strip()
    return "...\n" + text[-max_chars:].strip()


def inspect_job(task_id: str, runs_dir: Path | None = None) -> dict[str, Any]:
    try:
        prune_stale_active_markers(runs_dir)
    except OSError:
        pass
    job_dir = get_job_dir(task_id, runs_dir)
    result = read_job_result(task_id, runs_dir)
    meta = read_job_meta(task_id, runs_dir)
    if result is None and meta is None:
        return {"ok": False, "error": f"Unknown job task_id: {task_id}"}

    if result is not None:
        out = dict(result)
        out["ok"] = out.get("status") == "completed"
        out.setdefault("job_dir", str(job_dir))
        return out

    assert meta is not None
    now = time.time()
    pid = meta.get("worker_pid") or meta.get("pid")
    alive = is_pid_alive(pid)
    status = meta.get("status", "running")
    if status == "running" and pid and not alive:
        meta = _mark_job_crashed(job_dir, meta, pid)
        status = "crashed"

    started_at = float(meta.get("started_at") or now)
    last_event_ts = float(meta.get("last_event_ts") or started_at)
    progress_file = Path(meta.get("progress_file") or (job_dir / "progress.md"))

    end_ts = now if status == "running" else float(meta.get("finished_at") or last_event_ts or started_at)
    out = dict(meta)
    out["ok"] = status in ("running", "completed")
    out["status"] = status
    out["pid_alive"] = alive
    out["elapsed_seconds"] = round(max(0.0, end_ts - started_at), 2)
    out["idle_seconds"] = round(max(0.0, now - last_event_ts), 2)
    out["progress_tail"] = read_progress_tail(progress_file, max_chars=1500)
    if status == "running":
        out["next_action"] = f"Run `ligong wait {task_id}` to block until completion."
    elif status == "crashed":
        out["error"] = (
            f"Detached worker process (pid={pid}) exited unexpectedly before writing result.json. "
            f"Inspect progress_file: {progress_file}"
        )
    return out


def _recent_dirs(root: Path, limit: int) -> list[Path]:
    def entries():
        with os.scandir(root) as children:
            for child in children:
                if child.name.startswith(".") or not child.is_dir(follow_symlinks=False):
                    continue
                try:
                    yield (child.stat(follow_symlinks=False).st_mtime_ns, Path(child.path))
                except FileNotFoundError:
                    continue

    return [item[1] for item in heapq.nlargest(limit, entries())]


def list_jobs(limit: int = 20, runs_dir: Path | None = None) -> list[dict[str, Any]]:
    try:
        prune_stale_active_markers(runs_dir)
    except OSError:
        pass
    root = get_runs_dir(runs_dir)
    if not root.is_dir():
        return []
    rows = []
    for child in _recent_dirs(root, limit):
        meta = read_job_meta(child.name, runs_dir)
        if not meta or meta.get("status") == "running" and (child / "result.json").exists():
            meta = read_job_result(child.name, runs_dir)
        if not meta:
            continue
        status = meta.get("status", "running")
        pid = meta.get("worker_pid") or meta.get("pid")
        if status == "running" and pid and not is_pid_alive(pid):
            meta = _mark_job_crashed(child, meta, pid)
            status = "crashed"
        duration = meta.get("duration_seconds")
        if duration is None:
            if status == "running":
                end = meta.get("finished_at") or time.time()
            else:
                end = meta.get("finished_at") or meta.get("last_event_ts") or meta.get("started_at") or time.time()
            duration = round(max(0.0, end - (meta.get("started_at") or end)), 2)
        rows.append(
            {
                "task_id": child.name,
                "status": status,
                "model": meta.get("model"),
                "turns_completed": meta.get("turns_completed", 0),
                "duration_seconds": duration,
                "last_activity": meta.get("last_activity"),
                "progress_file": meta.get("progress_file") or str(child / "progress.md"),
                "job_dir": str(child),
            }
        )
    return rows


def active_jobs(runs_dir: Path | None = None) -> list[str]:
    active = get_runs_dir(runs_dir) / ".active"
    if not active.is_dir():
        return []
    ids = []
    for marker in active.iterdir():
        meta = read_job_meta(marker.name, runs_dir)
        if meta and meta.get("status") == "running" and is_pid_alive(meta.get("pid")):
            ids.append(marker.name)
    return ids


def stop_job(
    task_id: str, runs_dir: Path | None = None, grace_seconds: float = 5.0, *, force: bool = False
) -> dict[str, Any]:
    """Cooperate first. Escalation requires explicit opt-in and a verified detached worker."""
    job_dir = get_job_dir(task_id, runs_dir)
    meta = read_job_meta(task_id, runs_dir)
    if job_dir.is_symlink() or not meta or meta.get("task_id") != task_id:
        return {"ok": False, "error": f"Unknown job task_id: {task_id}"}
    result = read_job_result(task_id, runs_dir)
    if result is not None:
        return {
            "ok": True,
            "task_id": task_id,
            "status": result.get("status"),
            "message": "Job has already finished.",
        }
    pid = meta.get("worker_pid") or meta.get("pid")
    if force and (meta.get("detached") is not True or not meta.get("worker_pid")):
        return {"ok": False, "error": "--force is only available for a detached start job"}
    if pid and not is_pid_alive(pid):
        return {"ok": True, "task_id": task_id, "status": "stopped"}
    if "detached" not in meta:
        return {"ok": False, "error": "Legacy job. Stop it from its original session."}
    atomic_write_json(job_dir / "stop.request", {"task_id": task_id})
    if meta.get("detached"):
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline:
            result = read_job_result(task_id, runs_dir)
            if result is not None:
                return {"ok": True, "task_id": task_id, "status": result.get("status")}
            if pid and not is_pid_alive(pid):
                return {"ok": True, "task_id": task_id, "status": "stopped"}
            time.sleep(0.05)
        if force:
            try:
                killed = force_stop_worker(pid, meta.get("worker_token"), job_dir)
            except (ValueError, RuntimeError, OSError) as exc:
                return {"ok": False, "task_id": task_id, "error": str(exc)}
            if killed:
                latest = read_job_meta(task_id, runs_dir) or meta
                latest.update(
                    status="cancelled",
                    finished_at=time.time(),
                    termination_method="sigkill",
                    error="Detached worker stopped by explicit --force",
                    session_resumable=False,
                )
                atomic_write_json(job_dir / "meta.json", latest)
                atomic_write_json(job_dir / "result.json", latest, create_only=True)
                (job_dir.parent / ".active" / task_id).unlink(missing_ok=True)
                return {"ok": True, "task_id": task_id, "status": "cancelled", "forced": True}
            result = read_job_result(task_id, runs_dir)
            if result:
                return {"ok": True, "task_id": task_id, "status": result.get("status")}
    return {"ok": True, "task_id": task_id, "status": "stopping"}


_PRUNABLE_FAILED_STATUSES = frozenset({"failed", "timeout", "cancelled", "crashed"})


def prune_jobs(
    days: int,
    *,
    apply: bool = False,
    include_failed: bool = False,
    runs_dir: Path | None = None,
) -> dict[str, Any]:
    """Expire only recognized files from finished runs, never source worktrees or the stats ledger."""
    if days < 1:
        raise ValueError("--days must be at least 1")
    cutoff = time.time() - days * 86400
    root = get_runs_dir(runs_dir)
    known = {
        "meta.json",
        "result.json",
        "request.json",
        "events.jsonl",
        "progress.md",
        "worker.log",
        "stop.request",
    }
    allowed_statuses = (
        {"completed", *_PRUNABLE_FAILED_STATUSES} if include_failed else {"completed"}
    )
    selected = []
    for job in root.glob("q-????????"):
        if job.is_symlink() or not job.is_dir() or (root / ".active" / job.name).exists():
            continue
        meta = read_job_meta(job.name, root)
        if not meta or meta.get("task_id") != job.name:
            continue
        status = str(meta.get("status") or "")
        if status not in allowed_statuses:
            continue
        finished = meta.get("finished_at")
        if not isinstance(finished, (float, int)) or finished >= cutoff:
            continue
        if meta.get("worktree_path") and Path(meta["worktree_path"]).exists():
            continue
        files = list(job.iterdir())
        has_result = (job / "result.json").is_file()
        if status == "completed" and not has_result:
            continue
        if any(
            f.name not in known or f.is_symlink() or not f.is_file() or f.stat().st_mtime >= cutoff
            for f in files
        ):
            continue
        selected.append(job.name)
        if apply:
            for path in files:
                path.unlink()
            job.rmdir()
    return {"ok": True, "dry_run": not apply, "count": len(selected), "task_ids": sorted(selected)}


def gc_jobs(
    days: int = 14,
    *,
    apply: bool = False,
    include_failed: bool = True,
    runs_dir: Path | None = None,
) -> dict[str, Any]:
    """Reconcile zombie running jobs and preview/remove expired local run directories."""
    reconciled = reconcile_zombie_jobs(runs_dir, limit=1000, apply=apply)
    pruned = prune_jobs(days, apply=apply, include_failed=include_failed, runs_dir=runs_dir)
    return {
        "ok": True,
        "dry_run": pruned["dry_run"],
        "days": days,
        "reconciled_zombies": reconciled,
        "reconciled_count": len(reconciled),
        "pruned_count": pruned["count"],
        "task_ids": pruned["task_ids"],
    }
