"""Structured CLI JSON formatting and stdout compaction helpers."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_EMPTY_STR_DROP_KEYS = frozenset({"stderr", "git_status", "git_diff_stat", "git_diff"})
_ZERO_NOISE_DROP_KEYS = frozenset({"idle_seconds", "preexisting_files_excluded"})
_USAGE_ZERO_DROP_KEYS = frozenset(
    {"reported_input_tokens", "reported_output_tokens", "context_usage_ratio", "duration_api_ms"}
)

DEFAULT_COMPACT_RESULT_CHARS = 16000
DEFAULT_SINGLE_COMPACT_DIFF_CHARS = 8000
DEFAULT_BATCH_COMPACT_DIFF_CHARS = 4000
SUPPORTED_DIFF_MODES = ("auto", "stat", "compact", "full")


def print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def compact_result_chars_limit() -> int:
    raw = os.environ.get("LIGONG_MAX_RESULT_CHARS", "").strip()
    if not raw:
        return DEFAULT_COMPACT_RESULT_CHARS
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_COMPACT_RESULT_CHARS


def resolve_diff_mode(raw: str | None = None) -> str:
    candidate = (raw if raw is not None else os.environ.get("LIGONG_DIFF_MODE", "")).strip().lower()
    if candidate in SUPPORTED_DIFF_MODES:
        return candidate
    return "auto"


def compact_diff_chars_limit(*, is_batch: bool = False) -> int:
    default = DEFAULT_BATCH_COMPACT_DIFF_CHARS if is_batch else DEFAULT_SINGLE_COMPACT_DIFF_CHARS
    raw = os.environ.get("LIGONG_COMPACT_DIFF_CHARS", "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def _diff_location_hint(data: dict[str, Any], orig_len: int, *, has_result_file: bool) -> str:
    task_id = data.get("task_id")
    raw_result_file = data.get("result_file")
    hints: list[str] = []
    if task_id and data.get("worktree_path"):
        hints.append(f"run `ligong review {task_id}`")
    if has_result_file and isinstance(raw_result_file, str):
        hints.append(f"read {raw_result_file}")
    where = " or ".join(hints) if hints else "rerun with --diff-mode full"
    return f"Full diff ({orig_len} chars) omitted/truncated in stdout; {where}."


def compact_task_payload(
    data: dict[str, Any],
    *,
    diff_mode: str | None = None,
    is_batch: bool = False,
    batch_size: int = 1,
) -> dict[str, Any]:
    """Drop null/empty noise fields and cap stdout payload size without touching disk result.json."""
    out: dict[str, Any] = {}
    result_limit = compact_result_chars_limit()
    resolved_diff_mode = resolve_diff_mode(diff_mode)
    if resolved_diff_mode == "auto":
        effective_diff_mode = "stat" if (is_batch and batch_size >= 2) else "compact"
    else:
        effective_diff_mode = resolved_diff_mode
    diff_limit = compact_diff_chars_limit(is_batch=is_batch)

    result_truncated = False
    diff_truncated = False
    diff_omitted = False
    diff_orig_len = 0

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
        if key == "git_diff" and isinstance(val, str):
            diff_orig_len = len(val)
            if effective_diff_mode == "stat":
                diff_omitted = True
                continue
            if effective_diff_mode == "compact" and diff_limit > 0 and diff_orig_len > diff_limit:
                hint = _diff_location_hint(data, diff_orig_len, has_result_file=has_result_file)
                out[key] = val[:diff_limit] + f"\n\n... [{hint}]"
                diff_truncated = True
                continue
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
    if diff_omitted:
        out["git_diff_omitted"] = True
        out["git_diff_chars"] = diff_orig_len
        out["git_diff_hint"] = _diff_location_hint(data, diff_orig_len, has_result_file=has_result_file)
    elif diff_truncated:
        out["git_diff_truncated"] = True
        out["git_diff_chars"] = diff_orig_len
    if (
        result_limit > 0
        and isinstance(out.get("error"), str)
        and len(out["error"]) > result_limit
    ):
        out["error"] = out["error"][:result_limit] + (
            f"... [error truncated at {result_limit} chars]"
        )
    return out


def print_task_json(
    data: dict[str, Any],
    *,
    full_json: bool = False,
    diff_mode: str | None = None,
) -> None:
    if full_json:
        print_json(data)
        return
    if "results" in data and isinstance(data["results"], list):
        compact = dict(data)
        batch_size = len(data["results"])
        compact["results"] = [
            compact_task_payload(
                item,
                diff_mode=diff_mode,
                is_batch=True,
                batch_size=batch_size,
            )
            if isinstance(item, dict)
            else item
            for item in data["results"]
        ]
        print(json.dumps(compact, ensure_ascii=False, separators=(",", ":")))
        return
    print(
        json.dumps(
            compact_task_payload(data, diff_mode=diff_mode, is_batch=False, batch_size=1),
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )
