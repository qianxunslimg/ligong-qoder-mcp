from __future__ import annotations

import json
import re
import shlex
import time
from pathlib import Path
from typing import Any

from .config import trace_enabled
from .jobs import append_progress_entry
from .tasks import TaskRecord, _emit_task_event, _write_task_meta

_WRITE_TOOL_NAMES = frozenset(
    {
        "edit",
        "write",
        "multiedit",
        "apply_patch",
        "notebookedit",
        "create_file",
        "edit_file",
        "write_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)


_SHELL_TOOL_NAMES = frozenset(
    {
        "bash",
        "shell",
        "run_command",
        "execute_command",
        "terminal",
    }
)

_MUTATING_GIT_SUBCOMMANDS = frozenset(
    {
        "add",
        "commit",
        "apply",
        "am",
        "merge",
        "rebase",
        "cherry-pick",
        "push",
        "mv",
        "rm",
    }
)
_FS_MUTATING_COMMANDS = frozenset({"cp", "mv", "rm", "mkdir", "touch", "install"})
_GIT_OPTIONS_WITH_VALUE = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
)
_SHELL_COMMAND_WRAPPERS = frozenset({"sudo", "env", "command", "nohup", "time", "exec"})

_SHELL_SEGMENT_SPLIT_RE = re.compile(r"&&|\|\||[;|\n()]")
_OUTPUT_REDIRECT_RE = re.compile(
    r"(?<![=<>!-])(?P<fd>[0-9]*)(?P<op>>>|>(?!=))(?P<space>\s*)(?P<target>[^\s;&|<>()]*)"
)
_INLINE_WRITE_RE = re.compile(r"\.(?:write_text|write_bytes|writeFileSync|appendFileSync)\s*\(")
_OPEN_CALL_RE = re.compile(
    r"(?P<dot>\.)?\bopen\s*\((?P<args>(?:[^()\n]|\([^()\n]*\)){0,500})\)"
)
_QUOTED_SPAN_RE = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_QUOTED_LITERAL_RE = re.compile(r"^(?P<q>['\"])(?P<val>[^'\"\n]*)(?P=q)$")
_MODE_KWARG_RE = re.compile(r"^mode\s*=\s*(?P<q>['\"])(?P<val>[^'\"\n]*)(?P=q)$")
_INPLACE_SHORT_FLAG_RE = re.compile(r"^-[A-Za-z]*i[A-Za-z]*(?:\..*)?$")


def _is_write_tool_label(label: str) -> bool:
    name = label.split("(", 1)[0].strip().lower()
    return name in _WRITE_TOOL_NAMES


def _is_shell_tool_name(name: str) -> bool:
    return name.strip().lower() in _SHELL_TOOL_NAMES


def _is_write_mode(mode: str) -> bool:
    base = mode.split(":", 1)[0].strip().lower()
    if not base or any(ch not in "rbtwaxu+" for ch in base):
        return False
    return any(ch in base for ch in ("w", "a", "x", "+"))


def _has_output_redirect_to_file(command: str) -> bool:
    unquoted = _QUOTED_SPAN_RE.sub("_Q_", command)
    for match in _OUTPUT_REDIRECT_RE.finditer(unquoted):
        if match.group("fd") == "2":
            continue
        target = match.group("target")
        if not target or target.startswith("&") or target == "/dev/null":
            continue
        return True
    return False


def _open_call_mutates(is_method: bool, args: str) -> bool:
    positional = 0
    for raw_arg in args.split(","):
        arg = raw_arg.strip()
        if not arg:
            continue
        kw_match = _MODE_KWARG_RE.match(arg)
        if kw_match:
            if _is_write_mode(kw_match.group("val")):
                return True
            continue
        if "=" in arg and not arg.startswith(("'", '"')):
            continue
        lit_match = _QUOTED_LITERAL_RE.match(arg)
        if (
            lit_match
            and ((is_method and positional <= 1) or (not is_method and positional == 1))
            and _is_write_mode(lit_match.group("val"))
        ):
            return True
        positional += 1
    return False


def _has_inline_script_write(command: str) -> bool:
    if _INLINE_WRITE_RE.search(command):
        return True
    for match in _OPEN_CALL_RE.finditer(command):
        if _open_call_mutates(bool(match.group("dot")), match.group("args")):
            return True
    return False


def _command_basename(token: str) -> str:
    return token.rsplit("/", 1)[-1].lower()


def _split_command_tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def _has_git_flag(args: list[str], flag: str) -> bool:
    return any(
        tok == flag or (tok.startswith(flag) and not tok.startswith("--")) for tok in args
    )


def _is_mutating_git(args: list[str]) -> bool:
    index = 0
    while index < len(args):
        tok = args[index]
        if tok in _GIT_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if tok.startswith("-"):
            index += 1
            continue
        subcommand = tok
        rest = args[index + 1 :]
        if subcommand in _MUTATING_GIT_SUBCOMMANDS:
            return True
        if subcommand == "checkout":
            return _has_git_flag(rest, "-b") or _has_git_flag(rest, "-B")
        if subcommand == "switch":
            return _has_git_flag(rest, "-c") or _has_git_flag(rest, "-C")
        if subcommand == "stash":
            for arg in rest:
                if arg.startswith("-"):
                    continue
                return arg in ("pop", "apply")
        return False
    return False


def _is_mutating_tee(args: list[str]) -> bool:
    for tok in args:
        if tok.startswith("-"):
            continue
        if tok in ("/dev/null", "/dev/stdout", "/dev/stderr"):
            continue
        return True
    return False


def _is_mutating_tokens_at(tokens: list[str]) -> bool:
    if not tokens:
        return False
    base = _command_basename(tokens[0])
    rest = tokens[1:]
    if base in _FS_MUTATING_COMMANDS:
        return True
    if base == "tee":
        return _is_mutating_tee(rest)
    if base in ("sed", "perl"):
        return any(
            tok == "--in-place"
            or tok.startswith("--in-place=")
            or bool(_INPLACE_SHORT_FLAG_RE.match(tok))
            for tok in rest
        )
    if base == "patch":
        return True
    if base == "git":
        return _is_mutating_git(rest)
    return False


def _segment_mutates(segment: str) -> bool:
    tokens = _split_command_tokens(segment)
    index = 0
    while index < len(tokens):
        tok = tokens[index]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            index += 1
            continue
        if _command_basename(tok) in _SHELL_COMMAND_WRAPPERS:
            index += 1
            continue
        return _is_mutating_tokens_at(tokens[index:])
    return False


def is_mutating_shell_command(command: str) -> bool:
    """Return True only when a shell command clearly mutates files or git state."""
    if not command or not command.strip():
        return False
    if _has_output_redirect_to_file(command):
        return True
    if _has_inline_script_write(command):
        return True
    for segment in _SHELL_SEGMENT_SPLIT_RE.split(command):
        if segment.strip() and _segment_mutates(segment):
            return True
    return False


def _count_assistant_write_calls(obj: dict[str, Any]) -> int:
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return 0
    content = msg.get("content")
    if not isinstance(content, list):
        return 0
    count = 0
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name = str(block.get("name", ""))
        if _is_write_tool_label(name):
            count += 1
            continue
        if not _is_shell_tool_name(name):
            continue
        inp = block.get("input")
        if not isinstance(inp, dict):
            continue
        cmd = inp.get("command")
        if not isinstance(cmd, str) or not cmd:
            cmd = inp.get("cmd")
        if isinstance(cmd, str) and is_mutating_shell_command(cmd):
            count += 1
    return count


def _extract_session_id(obj: Any) -> str | None:
    if isinstance(obj, dict):
        for key in ("session_id", "sessionId", "conversation_id", "conversationId"):
            val = obj.get(key)
            if isinstance(val, str) and val:
                return val
    return None


def _parse_assistant_event(
    obj: dict[str, Any],
) -> tuple[str | None, str | None, str | None, list[str]]:
    """Return (activity_label, text_content, thinking_content, tool_labels) from an assistant event."""
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return None, None, None, []

    tools: list[str] = []
    texts: list[str] = []
    thinkings: list[str] = []

    for key in ("reasoning_content", "thinking", "reasoning"):
        top_think = msg.get(key)
        if isinstance(top_think, str) and top_think.strip():
            thinkings.append(top_think.strip())

    content = msg.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "tool_use":
                name = block.get("name", "tool")
                inp = block.get("input")
                detail = ""
                if isinstance(inp, dict):
                    for key in ("file_path", "path", "command", "pattern"):
                        v = inp.get(key)
                        if isinstance(v, str) and v:
                            detail = v[:60]
                            break
                tools.append(f"{name}({detail})" if detail else str(name))
            elif btype in ("thinking", "reasoning", "thought"):
                t = block.get("thinking") or block.get("text") or block.get("reasoning")
                if isinstance(t, str) and t.strip():
                    thinkings.append(t.strip())
            elif btype == "text":
                t = block.get("text")
                if isinstance(t, str) and t.strip():
                    texts.append(t.strip())

    activity = None
    if tools:
        activity = "tool:" + ", ".join(tools[:3])
    elif texts:
        snippet = texts[-1].replace("\n", " ")[:100]
        activity = f"text:{snippet}"
    elif thinkings:
        snippet = thinkings[-1].replace("\n", " ")[:100]
        activity = f"thinking:{snippet}"

    full_text = "\n".join(texts) if texts else None
    full_thinking = "\n".join(thinkings) if thinkings else None
    return activity, full_text, full_thinking, tools


def _summarize_assistant_event(obj: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (activity_label, text_content) from a stream-json assistant event."""
    activity, full_text, _, _ = _parse_assistant_event(obj)
    return activity, full_text


def _extract_error_detail(obj: dict[str, Any]) -> str | None:
    """Extract human-readable error messages from qodercli error/result JSON objects."""
    parts: list[str] = []
    errors = obj.get("errors")
    if isinstance(errors, list):
        for item in errors:
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
            elif isinstance(item, dict):
                msg = item.get("message") or item.get("error") or item.get("detail")
                if isinstance(msg, str) and msg.strip():
                    parts.append(msg.strip())
    elif isinstance(errors, str) and errors.strip():
        parts.append(errors.strip())

    err_field = obj.get("error")
    if isinstance(err_field, str) and err_field.strip():
        parts.append(err_field.strip())
    elif isinstance(err_field, dict):
        msg = err_field.get("message") or err_field.get("detail") or err_field.get("code")
        if isinstance(msg, str) and msg.strip():
            parts.append(msg.strip())

    msg_field = obj.get("message")
    if isinstance(msg_field, str) and msg_field.strip():
        parts.append(msg_field.strip())

    if not parts:
        return None
    deduped = list(dict.fromkeys(parts))
    code = obj.get("error_code")
    joined = "; ".join(deduped)
    if code is not None and str(code) not in joined:
        return f"[{code}] {joined}"
    return joined


def _append_raw_stdout_line(record: TaskRecord, line: str) -> None:
    snippet = line if len(line) <= 1000 else line[:997] + "..."
    record.raw_stdout_tail.append(snippet)
    if len(record.raw_stdout_tail) > 40:
        record.raw_stdout_tail = record.raw_stdout_tail[-40:]


def _ingest_qoder_event(record: TaskRecord, obj: dict[str, Any]) -> bool:
    etype = obj.get("type")
    if etype == "error":
        record.last_event_at = time.monotonic()
        record.last_event_ts = time.time()
        if record.timeout_reason:
            return True
        detail = _extract_error_detail(obj) or json.dumps(obj, ensure_ascii=False)[:400]
        record.error = detail
        record.last_activity = f"error: {detail[:120]}"
        _write_task_meta(record)
        return True
    if etype not in {
        "assistant",
        "result",
        "user",
        "system",
        "stream_event",
        "tool_result",
    }:
        return False
    record.last_event_at = time.monotonic()
    record.last_event_ts = time.time()

    sid = _extract_session_id(obj)
    if sid and not record.session_id:
        record.session_id = sid

    if etype in ("assistant", "result"):
        usage = obj.get("usage")
        if isinstance(usage, dict):
            ratio = usage.get("context_usage_ratio")
            if ratio:
                try:
                    record.context_usage_ratio = max(record.context_usage_ratio, float(ratio))
                except (TypeError, ValueError):
                    pass

    if etype == "system":
        subtype = obj.get("subtype")
        if subtype == "init":
            record.last_activity = "initialized"
            _write_task_meta(record)
    elif etype == "user":
        # tool_result events come back as user messages in stream-json
        record.in_tool_call = False
        _write_task_meta(record)
    elif etype == "assistant":
        activity, text, thinking, tools = _parse_assistant_event(obj)
        is_pure_thinking = bool(thinking) and not bool(tools) and not bool(text)
        has_tools = bool(tools)
        if not is_pure_thinking:
            record.turns_completed += 1
        if has_tools:
            record.tool_calls_completed += len(tools)
            record.write_tool_calls += _count_assistant_write_calls(obj)
        if not trace_enabled():
            activity = "tool call" if has_tools else ("thinking" if is_pure_thinking else "assistant")
            tools, thinking, text = [], None, None
        record.in_tool_call = has_tools
        if activity:
            record.last_activity = (
                f"turn {record.turns_completed}: {activity}"
                if record.turns_completed > 0
                else activity
            )
            if has_tools:
                record.tool_trace.append(record.last_activity)
                if len(record.tool_trace) > 100:
                    record.tool_trace = record.tool_trace[-100:]
        if text:
            record.last_assistant_text = text
            record.progress_notes.append(text[-6000:])
            if len(record.progress_notes) > 40:
                record.progress_notes = record.progress_notes[-40:]
        if record.progress_file:
            try:
                append_progress_entry(
                    Path(record.progress_file),
                    turn=record.turns_completed,
                    activity=activity or "assistant",
                    text=text,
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
                "text": text,
                "tools": tools,
            },
        )
        _write_task_meta(record)
    elif etype == "result":
        record.in_tool_call = False
        if isinstance(obj.get("num_turns"), int):
            # When qodercli spawns internal parallel subagents (`Agent`), each subagent
            # completion emits an intermediate `result` with a small `num_turns` (e.g. 1..3),
            # and the final outer `result` only counts outer coordinator turns. Never shrink
            # `turns_completed` below already-observed assistant/tool steps.
            record.turns_completed = max(record.turns_completed, obj["num_turns"])
        res_text = obj.get("result")
        is_err_result = bool(
            obj.get("is_error") or str(obj.get("subtype", "")).startswith("error")
        )
        err_detail = _extract_error_detail(obj)
        has_res_text = bool(
            isinstance(res_text, str)
            and res_text.strip()
            or isinstance(res_text, (dict, list))
            and res_text
        )
        if record.timeout_reason:
            if has_res_text and not is_err_result:
                record.result = res_text
        else:
            if has_res_text:
                record.result = res_text
            elif err_detail:
                record.error = err_detail
            else:
                record.error = "qodercli emitted an empty or invalid result event"
            record.last_activity = f"finished ({obj.get('subtype', 'done')})"
            if is_err_result and not record.error:
                record.error = err_detail or str(res_text or "qodercli reported error")

        duration_api_ms = obj.get("duration_api_ms")
        if isinstance(duration_api_ms, (int, float)):
            record.duration_api_ms = int(duration_api_ms)
        usage = obj.get("usage")
        if isinstance(usage, dict):
            for key, attr in (
                ("input_tokens", "reported_input_tokens"),
                ("output_tokens", "reported_output_tokens"),
            ):
                val = usage.get(key)
                if isinstance(val, (int, float)):
                    setattr(record, attr, int(val))
        _write_task_meta(record)
    return True


def _ingest_stream_line(record: TaskRecord, line: str) -> None:
    line = line.strip()
    if not line:
        return

    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        _append_raw_stdout_line(record, line)
        return

    if not isinstance(obj, dict):
        _append_raw_stdout_line(record, line)
        return

    from .backends import get_backend

    handled = get_backend(record.backend).ingest_event(record, obj)
    if not handled:
        _append_raw_stdout_line(record, line)


def _parse_qoder_output(raw_stdout: str) -> tuple[Any, str | None]:
    text = raw_stdout.strip()
    if not text:
        return "", None

    # 1) Single JSON object
    try:
        parsed = json.loads(text)
        session_id = _extract_session_id(parsed)
        return parsed, session_id
    except json.JSONDecodeError:
        pass

    # 2) NDJSON / stream-json lines
    events: list[Any] = []
    session_id: str | None = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            events.append(obj)
            if not session_id:
                session_id = _extract_session_id(obj)
        except json.JSONDecodeError:
            continue

    if events:
        last = events[-1]
        if isinstance(last, dict) and any(
            k in last for k in ("result", "content", "message", "output", "text")
        ):
            return last, session_id
        return events, session_id

    # 3) Plain text fallback
    return text, None
