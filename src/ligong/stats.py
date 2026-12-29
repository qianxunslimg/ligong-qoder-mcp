from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CONTEXT_WINDOW_TOKENS = 128000


def _default_stats_file() -> Path:
    return Path(
        os.environ.get(
            "LIGONG_STATS_FILE",
            str(Path.home() / ".cache" / "ligong" / "stats.jsonl"),
        )
    )


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x3400 <= cp <= 0x4DBF  # CJK Unified Ideographs Extension A
        or 0x4E00 <= cp <= 0x9FFF  # CJK Unified Ideographs
        or 0x3040 <= cp <= 0x30FF  # Hiragana / Katakana
        or 0xAC00 <= cp <= 0xD7AF  # Hangul Syllables
        or 0xF900 <= cp <= 0xFAFF  # CJK Compatibility Ideographs
        or 0x20000 <= cp <= 0x2A6DF  # CJK Extension B
        or 0xFF00 <= cp <= 0xFFEF  # Fullwidth forms
    )


def estimate_tokens(text: str) -> int:
    """Rough token estimate: CJK chars * 1.2 + non-CJK chars / 4."""
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        if _is_cjk(ch):
            cjk += 1
        else:
            other += 1
    return round(cjk * 1.2 + other / 4)


def format_token_short(count: int) -> str:
    """Format token count compactly (e.g. 38100 -> '38.1k', 1200000 -> '1.2M')."""
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(max(0, int(count)))


def _parse_iso_epoch(raw: Any) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    val = raw.strip()
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(val)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


# Minimum context size (tokens) treated as a cold-start prefix-cache miss spike when
# `cache_read_tokens == 0` in a session that already has prior history.
COLD_START_CACHE_MISS_THRESHOLD_TOKENS = 50000
COLD_START_ESTIMATED_FRESH_INPUT_TOKENS = 3500
# Conservative floor of fresh context absorbed per executed worker tool call
# (used when qodercli spawns internal `Agent` subagents whose tokens are omitted
# from the outer coordinator thread's `context_usage_ratio`).
TOKENS_PER_WORKER_TOOL_CALL = 650


def read_antigravity_turn_info(
    *,
    conversation_id: str | None = None,
    app_data_dir: Path | None = None,
    since_ts: float | None = None,
) -> tuple[int | None, str | None]:
    """Read fresh (non-cached input + output) Brain tokens and opaque turn anchor for the active turn.

    Uses `ANTIGRAVITY_CONVERSATION_ID` and `ANTIGRAVITY_APP_DATA_DIR` set by Antigravity so concurrent
    windows never cross-talk.
    - When `since_ts` (the task/batch start epoch) is provided, anchors to the last explicit user
      message at or before `since_ts` and stops once a *subsequent* explicit user message arrives,
      preventing unrelated later conversations during long background runs from polluting this turn.
    - Discounts prefix-cache expiration cold-start spikes: after a long idle break in an existing
      multi-turn session, the host's first `PLANNER_RESPONSE` may re-ingest 100k–500k historical
      session context with `cache_read_tokens == 0`. That sunk session history is replaced with a
      realistic per-step fresh input baseline (`COLD_START_ESTIMATED_FRESH_INPUT_TOKENS`) so historical
      cache expiration does not distort the current turn's delegation saving ratio.
    """
    if os.environ.get("LIGONG_DISABLE_BRAIN_CONTEXT") == "1":
        return None, None
    conv_id = (
        conversation_id
        if conversation_id is not None
        else os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    )
    if not conv_id:
        return None, None
    base_dir = app_data_dir
    if base_dir is None:
        env_app = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
        base_dir = Path(env_app).expanduser() if env_app else Path.home() / ".gemini" / "antigravity"
    transcript = base_dir / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not transcript.is_file():
        return None, None

    turn_tokens = 0
    prior_planner_steps = 0
    max_seen_context = 0
    anchor_user_ts: float | None = None
    user_turns_seen = 0
    try:
        with transcript.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if obj.get("source") == "USER_EXPLICIT" and obj.get("type") == "USER_INPUT":
                    step_ts = _parse_iso_epoch(obj.get("created_at"))
                    if since_ts is not None and step_ts is not None and step_ts > since_ts + 0.5:
                        break
                    turn_tokens = 0
                    anchor_user_ts = step_ts
                    user_turns_seen += 1
                elif obj.get("type") == "PLANNER_RESPONSE":
                    raw_inp = obj.get("input_tokens")
                    raw_out = obj.get("output_tokens")
                    raw_cache = obj.get("cache_read_tokens")
                    inp = raw_inp if isinstance(raw_inp, int) and not isinstance(raw_inp, bool) and raw_inp > 0 else 0
                    out = raw_out if isinstance(raw_out, int) and not isinstance(raw_out, bool) and raw_out > 0 else 0
                    cache = raw_cache if isinstance(raw_cache, int) and not isinstance(raw_cache, bool) and raw_cache > 0 else 0

                    if (
                        cache == 0
                        and inp >= COLD_START_CACHE_MISS_THRESHOLD_TOKENS
                        and prior_planner_steps > 0
                        and max_seen_context >= COLD_START_CACHE_MISS_THRESHOLD_TOKENS // 2
                    ):
                        effective_inp = COLD_START_ESTIMATED_FRESH_INPUT_TOKENS
                    else:
                        effective_inp = inp

                    turn_tokens += effective_inp + out
                    prior_planner_steps += 1
                    max_seen_context = max(max_seen_context, inp + cache)
    except OSError:
        return None, None
    if turn_tokens <= 0:
        return None, None
    anchor = (
        f"{conv_id}:{round(anchor_user_ts)}"
        if anchor_user_ts is not None
        else f"{conv_id}:u{user_turns_seen}"
    )
    return turn_tokens, anchor


def read_antigravity_turn_tokens(
    *,
    conversation_id: str | None = None,
    app_data_dir: Path | None = None,
    since_ts: float | None = None,
) -> int | None:
    """Read fresh (non-cached input + output) Brain tokens spent in the active Antigravity task turn."""
    tokens, _ = read_antigravity_turn_info(
        conversation_id=conversation_id,
        app_data_dir=app_data_dir,
        since_ts=since_ts,
    )
    return tokens


# Conservative estimate of Brain fresh tokens spent *after* ligong exits
# (reviewing ligong's output/diff + synthesizing the final reply to the user).
BRAIN_POST_RETURN_OVERHEAD_TOKENS = 4000


def format_offload_summary(
    worker_tokens: int,
    boundary_tokens: int,
    *,
    source: str = "reported",
    brain_turn_tokens: int | None = None,
    is_batch_subtask: bool = False,
) -> dict[str, Any]:
    """Build deterministic offload estimate + human-readable badge hint.

    When `brain_turn_tokens` is provided (e.g. from the active Antigravity user turn), computes
    the whole-question saving ratio including the Brain's unavoidable post-return ingestion
    (`boundary_tokens`) and final-reply synthesis (`BRAIN_POST_RETURN_OVERHEAD_TOKENS`), labeled
    `本轮省 ...`. For individual subtasks inside a `ligong batch`, emits `子任务分担 ~XXk tok` so
    individual shards don't mislead as separate whole-turn percentages while the batch aggregate
    still reports the combined `本轮省 ~XXk tok (~XX%)`.
    """
    worker_tokens = max(0, int(worker_tokens))
    boundary_tokens = max(0, int(boundary_tokens))
    if worker_tokens < 500:
        return {}
    saved_tokens = max(0, worker_tokens - boundary_tokens)

    if is_batch_subtask and brain_turn_tokens is None:
        saving_pct = round(saved_tokens / worker_tokens * 100) if worker_tokens > 0 else 0
        target = saved_tokens if saved_tokens >= 500 else worker_tokens
        return {
            "worker_tokens_est": worker_tokens,
            "boundary_tokens_est": boundary_tokens,
            "estimated_saved_tokens": saved_tokens,
            "estimated_saving_pct": saving_pct,
            "offload_scope": "batch_subtask",
            "offload_source": source,
            "offload_hint": f"子任务分担 ~{format_token_short(target)} tok",
        }

    if brain_turn_tokens is not None and brain_turn_tokens > 0:
        brain_turn_full_est = int(brain_turn_tokens) + boundary_tokens + BRAIN_POST_RETURN_OVERHEAD_TOKENS
        turn_total = brain_turn_full_est + saved_tokens
        saving_pct = round(saved_tokens / turn_total * 100) if turn_total > 0 else 0
        if saved_tokens >= 500 and saving_pct >= 1:
            hint = f"本轮省 ~{format_token_short(saved_tokens)} tok (~{saving_pct}%)"
        else:
            hint = f"本轮分担 ~{format_token_short(worker_tokens)} tok"
        return {
            "worker_tokens_est": worker_tokens,
            "boundary_tokens_est": boundary_tokens,
            "brain_turn_tokens": int(brain_turn_tokens),
            "brain_turn_est_tokens": brain_turn_full_est,
            "estimated_saved_tokens": saved_tokens,
            "estimated_saving_pct": saving_pct,
            "offload_scope": "turn",
            "offload_source": source,
            "offload_hint": hint,
        }

    saving_pct = round(saved_tokens / worker_tokens * 100) if worker_tokens > 0 else 0
    if saved_tokens >= 500 and saving_pct >= 10:
        hint = f"单任务省 ~{format_token_short(saved_tokens)} tok (~{saving_pct}%)"
    else:
        hint = f"分担 ~{format_token_short(worker_tokens)} tok"
    return {
        "worker_tokens_est": worker_tokens,
        "boundary_tokens_est": boundary_tokens,
        "estimated_saved_tokens": saved_tokens,
        "estimated_saving_pct": saving_pct,
        "offload_scope": "task",
        "offload_source": source,
        "offload_hint": hint,
    }


def compute_offload_summary(
    *,
    reported_input_tokens: int = 0,
    reported_output_tokens: int = 0,
    context_usage_ratio: float = 0.0,
    estimated_prompt_tokens: int = 0,
    estimated_output_tokens: int = 0,
    diff_tokens: int = 0,
    tool_calls_completed: int = 0,
    brain_turn_tokens: int | None = None,
    is_batch_subtask: bool = False,
) -> dict[str, Any]:
    """Estimate worker-absorbed tokens vs boundary tokens exchanged with the Brain."""
    reported_total = max(0, int(reported_input_tokens)) + max(0, int(reported_output_tokens))
    tool_floor = max(0, int(tool_calls_completed)) * TOKENS_PER_WORKER_TOOL_CALL
    if reported_total > 0:
        worker_tokens = reported_total
        source = "reported"
    elif context_usage_ratio > 0:
        ratio_est = round(float(context_usage_ratio) * CONTEXT_WINDOW_TOKENS)
        if tool_floor > ratio_est:
            worker_tokens = tool_floor
            source = "subagent_tool_floor"
        else:
            worker_tokens = ratio_est
            source = "context_ratio"
    elif tool_floor > 0:
        worker_tokens = tool_floor
        source = "subagent_tool_floor"
    else:
        return {}
    boundary_tokens = (
        max(0, int(estimated_prompt_tokens))
        + max(0, int(estimated_output_tokens))
        + max(0, int(diff_tokens))
    )
    return format_offload_summary(
        worker_tokens,
        boundary_tokens,
        source=source,
        brain_turn_tokens=brain_turn_tokens,
        is_batch_subtask=is_batch_subtask,
    )


def record_task_stats(entry: dict[str, Any], stats_file: Path | None = None) -> None:
    path = stats_file or _default_stats_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = dict(entry)
    data.setdefault("timestamp", time.time())
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")


def record_batch_offload(
    task_ids: list[str],
    batch_offload: dict[str, Any],
    *,
    turn_anchor: str | None = None,
    stats_file: Path | None = None,
) -> int:
    """Attach whole-batch Brain-measured saving metrics onto a completed batch's stats.jsonl rows.

    Each shard receives its proportional share of the single Brain turn cost (`brain_turn_share_tokens`)
    plus the shared `turn_anchor` so both daily rollups (deduped by turn) and per-model breakdowns
    remain mathematically exact without double-counting Brain overhead or inflating shards to ~96%.
    """
    target_ids = {str(tid) for tid in task_ids if tid}
    if not target_ids or not isinstance(batch_offload, dict):
        return 0
    if batch_offload.get("offload_scope") != "turn":
        return 0
    brain_est = int(batch_offload.get("brain_turn_est_tokens") or 0)
    brain_raw = int(batch_offload.get("brain_turn_tokens") or 0)
    saving_pct = batch_offload.get("estimated_saving_pct")
    if brain_est <= 0 or not isinstance(saving_pct, (int, float)):
        return 0

    path = stats_file or _default_stats_file()
    if not path.is_file():
        return 0
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0

    parsed: list[tuple[str, dict[str, Any] | None]] = []
    matched_indices: list[int] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            parsed.append((line, None))
            continue
        if isinstance(obj, dict) and str(obj.get("task_id") or "") in target_ids:
            matched_indices.append(len(parsed))
        parsed.append((line, obj if isinstance(obj, dict) else None))

    if not matched_indices:
        return 0

    total_saved = sum(
        max(0, int((parsed[i][1] or {}).get("estimated_saved_tokens") or 0))
        for i in matched_indices
    )
    matched_count = len(matched_indices)
    for idx in matched_indices:
        obj = parsed[idx][1]
        assert obj is not None
        row_saved = max(0, int(obj.get("estimated_saved_tokens") or 0))
        share = (
            round(brain_est * (row_saved / total_saved))
            if total_saved > 0
            else round(brain_est / matched_count)
        )
        obj["offload_scope"] = "batch_turn"
        obj["estimated_saving_pct"] = round(saving_pct)
        obj["brain_turn_tokens"] = brain_raw
        obj["brain_turn_est_tokens"] = brain_est
        obj["brain_turn_share_tokens"] = share
        if turn_anchor:
            obj["turn_anchor"] = turn_anchor
        parsed[idx] = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")), obj)

    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp"
    content = "\n".join(line for line, _ in parsed) + "\n"
    try:
        with os.fdopen(os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, path)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return 0
    return matched_count


def load_stats(days: int | None = None, stats_file: Path | None = None) -> list[dict[str, Any]]:
    path = stats_file or _default_stats_file()
    if not path.exists():
        return []
    cutoff = time.time() - days * 86400 if days else None
    entries: list[dict[str, Any]] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if cutoff is not None:
                ts = obj.get("timestamp")
                if not isinstance(ts, (int, float)) or ts < cutoff:
                    continue
            entries.append(obj)
    return entries


def summarize_ligong_stats(entries: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "total_tasks": len(entries),
        "completed_tasks": 0,
        "failed_tasks": 0,
        "timeout_tasks": 0,
        "cancelled_tasks": 0,
        "total_turns": 0,
        "total_duration_seconds": 0.0,
        "total_api_ms": 0,
        "reported_input_tokens": 0,
        "reported_output_tokens": 0,
        "estimated_prompt_tokens": 0,
        "estimated_output_tokens": 0,
        "estimated_context_tokens": 0,
        "total_saved_tokens": 0,
        "by_model": {},
        "by_repo": {},
    }

    for entry in entries:
        status = entry.get("status")
        if status == "completed":
            summary["completed_tasks"] += 1
        elif status == "failed":
            summary["failed_tasks"] += 1
        elif status == "timeout":
            summary["timeout_tasks"] += 1
        elif status == "cancelled":
            summary["cancelled_tasks"] += 1

        turns = int(entry.get("turns_completed") or 0)
        duration = float(entry.get("duration_seconds") or 0)
        api_ms = int(entry.get("duration_api_ms") or 0)
        reported_in = int(entry.get("reported_input_tokens") or 0)
        reported_out = int(entry.get("reported_output_tokens") or 0)
        estimated_prompt = int(entry.get("estimated_prompt_tokens") or 0)
        estimated_output = int(entry.get("estimated_output_tokens") or 0)
        tool_calls = int(entry.get("tool_calls_completed") or 0)
        ratio = float(entry.get("context_usage_ratio") or 0.0)
        saved_tokens = int(entry.get("estimated_saved_tokens") or 0)
        worker_tokens_est = int(entry.get("worker_tokens_est") or 0)
        if ratio > 0:
            estimated_context = max(
                int(ratio * CONTEXT_WINDOW_TOKENS),
                tool_calls * TOKENS_PER_WORKER_TOOL_CALL,
            )
        elif tool_calls > 0:
            estimated_context = max(
                estimated_prompt + estimated_output,
                tool_calls * TOKENS_PER_WORKER_TOOL_CALL,
            )
        else:
            estimated_context = estimated_prompt + estimated_output

        summary["total_turns"] += turns
        summary["total_duration_seconds"] += duration
        summary["total_api_ms"] += api_ms
        summary["reported_input_tokens"] += reported_in
        summary["reported_output_tokens"] += reported_out
        summary["estimated_prompt_tokens"] += estimated_prompt
        summary["estimated_output_tokens"] += estimated_output
        summary["estimated_context_tokens"] += estimated_context
        summary["total_saved_tokens"] += saved_tokens

        model = str(entry.get("model") or "unknown")
        bucket = summary["by_model"].setdefault(
            model,
            {
                "tasks": 0,
                "turns": 0,
                "duration_seconds": 0.0,
                "estimated_context_tokens": 0,
            },
        )
        bucket["tasks"] += 1
        bucket["turns"] += turns
        bucket["duration_seconds"] += duration
        bucket["estimated_context_tokens"] += estimated_context

        repo_name = str(entry.get("repo_name") or "").strip()
        if repo_name:
            repo_bucket = summary["by_repo"].setdefault(
                repo_name,
                {
                    "tasks": 0,
                    "completed": 0,
                    "turns": 0,
                    "saved_tokens": 0,
                    "worker_tokens_est": 0,
                },
            )
            repo_bucket["tasks"] += 1
            if status == "completed":
                repo_bucket["completed"] += 1
            repo_bucket["turns"] += turns
            repo_bucket["saved_tokens"] += saved_tokens
            repo_bucket["worker_tokens_est"] += worker_tokens_est

    summary["total_duration_seconds"] = round(summary["total_duration_seconds"], 2)
    for bucket in summary["by_model"].values():
        bucket["duration_seconds"] = round(bucket["duration_seconds"], 2)
    summary["by_repo"] = dict(
        sorted(
            summary["by_repo"].items(),
            key=lambda item: (item[1]["saved_tokens"], item[1]["tasks"]),
            reverse=True,
        )
    )
    return summary


def _to_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        text = value.get("text")
        if isinstance(text, str):
            return text
        return ""
    if isinstance(value, list):
        return "\n".join(_to_text(v) for v in value)
    return ""


def _in_window(event: dict[str, Any], cutoff: float | None, fallback: float) -> bool:
    if cutoff is None:
        return True
    stamp = event.get("timestamp", event.get("ts"))
    if isinstance(stamp, (int, float)):
        return (stamp / 1000 if stamp > 1e12 else stamp) >= cutoff
    if isinstance(stamp, str):
        try:
            dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp() >= cutoff
        except ValueError:
            pass
    # Older exports lack timestamps. Keep the historical file-level fallback.
    return fallback >= cutoff


def summarize_brain_transcripts(
    brain_dir: Path | None = None, days: int | None = None
) -> dict[str, Any]:
    brain_dir = brain_dir or Path.home() / ".gemini" / "antigravity" / "brain"
    summary: dict[str, Any] = {
        "conversations": 0,
        "user_messages": 0,
        "brain_turns": 0,
        "estimated_brain_input_tokens": 0,
        "estimated_brain_output_tokens": 0,
    }
    if not brain_dir.exists():
        return summary

    cutoff = time.time() - days * 86400 if days else None
    for file in brain_dir.glob("*/.system_generated/logs/transcript.jsonl"):
        try:
            mtime = file.stat().st_mtime
            counted = False
            with file.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"USER_INPUT"' not in line and '"PLANNER_RESPONSE"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if not _in_window(obj, cutoff, mtime):
                        continue
                    if not counted:
                        summary["conversations"] += 1
                        counted = True
                    etype = obj.get("type")
                    if etype == "USER_INPUT":
                        summary["user_messages"] += 1
                        summary["estimated_brain_input_tokens"] += estimate_tokens(
                            _to_text(obj.get("content"))
                        )
                    elif etype == "PLANNER_RESPONSE":
                        summary["brain_turns"] += 1
                        summary["estimated_brain_output_tokens"] += estimate_tokens(
                            _to_text(obj.get("content"))
                        ) + estimate_tokens(_to_text(obj.get("thinking")))
        except OSError:
            continue

    return summary


def _to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def summarize_codex_sessions(
    codex_dir: Path | None = None, days: int | None = None
) -> dict[str, Any]:
    codex_dir = codex_dir or Path.home() / ".codex" / "sessions"
    summary: dict[str, Any] = {
        "sessions": 0,
        "tasks_completed": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
        "total_tokens": 0,
    }
    if not codex_dir.exists():
        return summary

    cutoff = time.time() - days * 86400 if days else None
    for file in codex_dir.glob("**/*.jsonl"):
        try:
            mtime = file.stat().st_mtime
            counted = False
            previous: dict[str, int] = {}
            with file.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"token_count"' not in line and '"task_complete"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict) or obj.get("type") != "event_msg":
                        continue
                    payload = obj.get("payload")
                    if not isinstance(payload, dict):
                        continue
                    ptype = payload.get("type")
                    inside = _in_window(obj, cutoff, mtime)
                    if inside and not counted:
                        summary["sessions"] += 1
                        counted = True
                    if ptype == "task_complete" and inside:
                        summary["tasks_completed"] += 1
                    elif ptype == "token_count":
                        info = payload.get("info")
                        usage = info.get("total_token_usage") if isinstance(info, dict) else None
                        if not isinstance(usage, dict):
                            continue
                        # Include the last pre-window counter as a baseline. A reset starts a new series.
                        for key in ("input_tokens", "cached_input_tokens", "output_tokens",
                                    "reasoning_output_tokens", "total_tokens"):
                            if key not in usage:
                                continue
                            current = max(0, _to_int(usage[key]))
                            old = previous.get(key, 0)
                            if inside:
                                summary[key] += current - old if current >= old else current
                            previous[key] = current
        except OSError:
            continue

    return summary


def format_stats_report(
    ligong_summary: dict[str, Any],
    brain_summary: dict[str, Any] | None = None,
    codex_summary: dict[str, Any] | None = None,
) -> str:
    lines: list[str] = []
    lines.append("Ligong (qodercli) Token & Workload Telemetry")
    lines.append("=" * 62)
    lines.append(
        f"  Tasks                : {ligong_summary.get('total_tasks', 0)} "
        f"(completed={ligong_summary.get('completed_tasks', 0)}, "
        f"failed={ligong_summary.get('failed_tasks', 0)}, "
        f"timeout={ligong_summary.get('timeout_tasks', 0)}, "
        f"cancelled={ligong_summary.get('cancelled_tasks', 0)})"
    )
    lines.append(f"  Turns                : {ligong_summary.get('total_turns', 0)}")
    lines.append(
        f"  Wall-clock duration  : {ligong_summary.get('total_duration_seconds', 0):.2f}s"
    )
    lines.append(f"  API time             : {ligong_summary.get('total_api_ms', 0)} ms")
    lines.append("-" * 62)
    lines.append("  Tokens")
    lines.append(
        f"    Reported input     : {ligong_summary.get('reported_input_tokens', 0):,}"
    )
    lines.append(
        f"    Reported output    : {ligong_summary.get('reported_output_tokens', 0):,}"
    )
    lines.append(
        f"    Estimated prompt   : {ligong_summary.get('estimated_prompt_tokens', 0):,}"
    )
    lines.append(
        f"    Estimated output   : {ligong_summary.get('estimated_output_tokens', 0):,}"
    )
    lines.append(
        f"    Estimated context  : {ligong_summary.get('estimated_context_tokens', 0):,}"
    )
    lines.append(
        f"    Estimated saved    : {ligong_summary.get('total_saved_tokens', 0):,}"
    )
    lines.append("-" * 62)
    by_model = ligong_summary.get("by_model") or {}
    if by_model:
        lines.append("  Per-model breakdown")
        lines.append(
            f"    {'Model':<24} {'Tasks':>6} {'Turns':>7} {'Duration':>10} {'Context':>11}"
        )
        for model, bucket in sorted(by_model.items()):
            lines.append(
                f"    {model:<24} {bucket.get('tasks', 0):>6} {bucket.get('turns', 0):>7} "
                f"{bucket.get('duration_seconds', 0):>9.2f}s "
                f"{bucket.get('estimated_context_tokens', 0):>11,}"
            )
    else:
        lines.append("  Per-model breakdown  : (no tasks recorded)")

    by_repo = ligong_summary.get("by_repo") or {}
    if by_repo:
        lines.append("-" * 62)
        lines.append("  Top Repos")
        lines.append(
            f"    {'Repo':<24} {'Tasks':>6} {'Done':>5} {'Turns':>7} "
            f"{'Saved':>12} {'Worker':>12}"
        )
        for repo, bucket in sorted(
            by_repo.items(),
            key=lambda item: (item[1].get("saved_tokens", 0), item[1].get("tasks", 0)),
            reverse=True,
        ):
            lines.append(
                f"    {repo:<24} {bucket.get('tasks', 0):>6} {bucket.get('completed', 0):>5} "
                f"{bucket.get('turns', 0):>7} {bucket.get('saved_tokens', 0):>12,} "
                f"{bucket.get('worker_tokens_est', 0):>12,}"
            )

    if brain_summary is not None:
        lines.append("=" * 62)
        lines.append("Brain (Antigravity) Transcript Comparison")
        lines.append("-" * 62)
        lines.append(f"  Conversations        : {brain_summary.get('conversations', 0)}")
        lines.append(f"  User messages        : {brain_summary.get('user_messages', 0)}")
        lines.append(f"  Brain turns          : {brain_summary.get('brain_turns', 0)}")
        lines.append(
            f"  Estimated input      : {brain_summary.get('estimated_brain_input_tokens', 0):,}"
        )
        lines.append(
            f"  Estimated output     : {brain_summary.get('estimated_brain_output_tokens', 0):,}"
        )

    if codex_summary is not None:
        lines.append("=" * 62)
        lines.append("Codex Brain (Codex CLI / VS Code) Session Telemetry")
        lines.append("-" * 62)
        lines.append(f"  Sessions              : {codex_summary.get('sessions', 0)}")
        lines.append(f"  Tasks completed       : {codex_summary.get('tasks_completed', 0)}")
        lines.append("-" * 62)
        lines.append("  Tokens (session counters)")
        lines.append(f"    Total               : {codex_summary.get('total_tokens', 0):,}")
        lines.append(f"    Input               : {codex_summary.get('input_tokens', 0):,}")
        lines.append(f"    Cached input        : {codex_summary.get('cached_input_tokens', 0):,}")
        lines.append(f"    Output              : {codex_summary.get('output_tokens', 0):,}")
        lines.append(
            f"    Reasoning output    : {codex_summary.get('reasoning_output_tokens', 0):,}"
        )

    lines.append("=" * 62)
    lines.append("Ligong token estimates and Codex session counters describe different workloads. Neither measures savings by itself.")
    return "\n".join(lines)
