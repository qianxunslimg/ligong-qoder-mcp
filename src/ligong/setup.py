from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

from . import __version__
from .config import (
    DEFAULT_MODEL_FALLBACK,
    DEFAULT_REASONING_EFFORT_FALLBACK,
    _resolve_model,
    _resolve_qoder_bin,
    _resolve_reasoning_effort,
)

QODER_WORKER_START = "<!-- QODER_WORKER_START -->"
QODER_WORKER_END = "<!-- QODER_WORKER_END -->"

LIGONG_MCP_START = "# LIGONG_MCP_START"
LIGONG_MCP_END = "# LIGONG_MCP_END"

SUPPORTED_BRAINS = ("antigravity", "codex", "claude", "vscode")
DELEGATION_PROFILES = ("heavy", "balanced", "eco")
DEFAULT_DELEGATION_PROFILE = "balanced"

ANTIGRAVITY_PLUGIN_NAME = "ligong-orchestrator"

_PROFILE_SPECS: dict[str, dict[str, str]] = {
    "heavy": {
        "title": "Context-Isolation Mode (`heavy`)",
        "bias": "Single-Loop First, Isolate High-Noise & Parallel Work",
        "gate_antigravity": (
            "  1. **Brain (default)**: routine coding, refactors, docs, design trade-offs, diff review, and interactive or host-only external operations.\n"
            "  2. **Isolate & Fan-Out (`MUST` delegate via `ligong run --read-only` / `ligong batch`)**: high-noise exploration that would bloat Brain context (large logs/datasets, wide codebase audits) and independent parallel workstreams (`--output-dir <empty_dir>` for persistent reports).\n"
            "  3. **No Built-in Subagents**: NEVER spawn `invoke_subagent` (`research` / `self`) for code/data work — route disposable subagent work to `ligong` (non-coding `browser` / `image-generator` subagents stay allowed)."
        ),
        "gate_codex": (
            "  1. **Brain (default)**: routine coding, refactors, docs, design trade-offs, diff review, and interactive or host-only external operations.\n"
            "  2. **Isolate & Fan-Out (`MUST` delegate via `ligong run --read-only` / `ligong batch`)**: high-noise exploration that would bloat Brain context (large logs/datasets, wide codebase audits) and independent parallel workstreams (`--output-dir <empty_dir>` for persistent reports).\n"
            "  3. **No Built-in Subagents**: NEVER spawn Codex built-in subagents for code/data work — route disposable subagent work to `ligong`."
        ),
        "gate_claude": (
            "Keep routine coding, refactors, docs, design trade-offs, diff review, and interactive/host-only external operations on Brain. "
            "**MUST delegate** high-noise context-isolation work (`--read-only`: large logs/datasets, wide audits) and independent parallel fan-out (`ligong batch`) to `ligong` CLI."
        ),
        "skill_desc": "Context-isolation orchestration via `ligong` CLI (`heavy` profile) — keep routine coding on Brain and isolate high-noise exploration or parallel fan-out in local workers.",
        "skill_intro": "Operate in **Context-Isolation Mode (`heavy`)** backed by isolated **`ligong` Workers**. Keep routine coding and decisions in the main Brain loop; offload high-noise exploration and parallelizable batch work so primary context stays clean.",
    },
    "balanced": {
        "title": "Architect/Editor Mode (`balanced`)",
        "bias": "Decision, Localized Fixes & Docs on Brain; Audits & Substantial Implementation on Worker",
        "gate_antigravity": (
            "  1. **Architect, Docs & Localized Fixes (Brain)**: requirement clarification, architecture/design decisions, design docs/RFCs, localized bug fixes with quick tests, `git diff` acceptance review, and interactive or host-only external operations.\n"
            "  2. **Exploration & Isolation (`MUST` delegate via `ligong run --read-only` / `ligong batch --read-only`)**: wide codebase/PR audits, deep reviews, and large log/data analysis (`--output-dir <empty_dir>` for persistent reports).\n"
            "  3. **Substantial Post-Design Execution (`MUST` delegate via `ligong run` / `ligong batch`)**: once spec & acceptance checks are clear, delegate substantial multi-component implementation, broad refactoring, and heavy test/CI fix loops (`--no-worktree` for non-git dirs) — even if Brain already inspected files while planning.\n"
            "  4. **No Built-in Subagents**: NEVER spawn `invoke_subagent` (`research` / `self`) for code/data work — always route to `ligong` (non-coding `browser` / `image-generator` subagents stay allowed)."
        ),
        "gate_codex": (
            "  1. **Architect, Docs & Localized Fixes (Brain)**: requirement clarification, architecture/design decisions, design docs/RFCs, localized bug fixes with quick tests, `git diff` acceptance review, and interactive or host-only external operations.\n"
            "  2. **Exploration & Isolation (`MUST` delegate via `ligong run --read-only` / `ligong batch --read-only`)**: wide codebase/PR audits, deep reviews, and large log/data analysis (`--output-dir <empty_dir>` for persistent reports).\n"
            "  3. **Substantial Post-Design Execution (`MUST` delegate via `ligong run` / `ligong batch`)**: once spec & acceptance checks are clear, delegate substantial multi-component implementation, broad refactoring, and heavy test/CI fix loops (`--no-worktree` for non-git dirs, default `qoder` backend) — even if Brain already inspected files while planning.\n"
            "  4. **No Built-in Subagents**: NEVER spawn Codex built-in subagents for code/data work — always route to `ligong`."
        ),
        "gate_claude": (
            "Keep design decisions, design docs/RFCs, localized bug fixes, `git diff` acceptance review, and interactive/host-only external operations on Brain. "
            "**MUST delegate** Exploration/Isolation (`--read-only`: wide audits, reviews, large log/data analysis) and Substantial Post-Design Execution (`ligong run` / `ligong batch`: multi-component implementation, broad refactoring, heavy test/CI loops; `--no-worktree` for non-git dirs) to `ligong` CLI."
        ),
        "skill_desc": "Architect/Editor orchestration via `ligong` CLI (`balanced` profile) — keep decisions, docs, and localized fixes on Brain; delegate wide audits and substantial post-design implementation to local workers.",
        "skill_intro": "Operate in **Architect/Editor Mode (`balanced`)** backed by isolated **`ligong` Workers**. Keep design, docs, localized fixes, and diff verification on Brain while delegating wide exploration and substantial post-design execution.",
    },
    "eco": {
        "title": "Minimal-Brain Orchestrator (`eco`)",
        "bias": "Pure Orchestrator — Offload Heavy Read/Write Work to Preserve Brain Context",
        "gate_antigravity": (
            "  1. **Pure Orchestrator (Brain ONLY)**: requirement clarification, design decisions, concise spec writing, synthesizing/writing final output from already-gathered results, `git diff` / summary acceptance review, tiny inline edits, and interactive or host-only external operations.\n"
            "  2. **Offload Read/Write Work (`MUST` delegate via `ligong run` / `ligong batch`)**: delegate exploration, reviews, heavy local data/log processing (`--read-only`), coding, test/CI loops, and heavy long-form document/report drafting from raw sources (`--no-worktree` for non-git dirs); request concise structured summaries and avoid pulling bulky raw files into Brain context.\n"
            "  3. **No Built-in Subagents**: NEVER spawn `invoke_subagent` (`research` / `self`) for code/data work — always route to `ligong` (non-coding `browser` / `image-generator` subagents stay allowed)."
        ),
        "gate_codex": (
            "  1. **Pure Orchestrator (Brain ONLY)**: requirement clarification, design decisions, concise spec writing, synthesizing/writing final output from already-gathered results, `git diff` / summary acceptance review, tiny inline edits, and interactive or host-only external operations.\n"
            "  2. **Offload Read/Write Work (`MUST` delegate via `ligong run` / `ligong batch`)**: delegate exploration, reviews, heavy local data/log processing (`--read-only`), coding, test/CI loops, and heavy long-form document/report drafting from raw sources (`--no-worktree` for non-git dirs, default `qoder` backend); request concise structured summaries and avoid pulling bulky raw files into Brain context.\n"
            "  3. **No Built-in Subagents**: NEVER spawn Codex built-in subagents for code/data work — always route to `ligong`."
        ),
        "gate_claude": (
            "Operate as a **Pure Orchestrator (`eco`)**: keep ONLY design decisions, concise spec writing, synthesizing final output from already-gathered results, diff/summary acceptance, tiny inline edits, and interactive/host-only external operations on Brain. "
            "**MUST delegate** exploration, reviews, heavy local data/log processing, coding, test/CI loops, and heavy long-form document/report drafting from raw sources to `ligong` CLI, reviewing concise diffs/summaries instead of bulky raw files."
        ),
        "skill_desc": "Minimal-Brain orchestration via `ligong` CLI (`eco` profile) — keep Brain strictly on decisions, specs, and summary/diff review while offloading heavy read/write work.",
        "skill_intro": "Operate as a **Pure Orchestrator (`eco`)** backed by isolated **`ligong` Workers**. Keep Brain context minimal: offload heavy read/write work (exploration, local data processing, coding, testing, and long-form docs) and review concise summaries and `git_diff`.",
    },
}

_REVIEW_RULES = """
- **Global Switch, Profile & Model**: run `ligong off` / `ligong on` / `ligong mode [heavy|balanced|eco]` whenever the user asks to pause, resume, or adjust delegation intensity, or `ligong session off` / `ligong session on` when asked to disable/resume Ligong for the current chat session only, or `ligong model <name> [-e <effort>] [-b qoder|codex]` when asked to switch Ligong's default worker model.
- **Strict Acceptance Review (NEVER Blind-Merge)**: never approve or merge solely from `git_diff_stat` or worker self-claims — whenever stdout diff is omitted or truncated (`ligong batch` or `git_diff_truncated`), inspect actual code hunks via `ligong review <task_id>` (or `git diff` right after `ligong merge`) to verify file scope, edge-case logic, and real test output; send regressions back via `-r <session_id>` or fix before claiming completion.
- Use `--read-only` for reviews. For a persistent report, pass `--output-dir` with a dedicated empty directory outside the repository. Sandbox temp files expire.
- Wait for the current writer before reusing a worktree. After manual edits or an interrupted run, use `ligong review <task_id>` or `review_qoder_worktree` and inspect the refreshed diff before merging.
- `ligong merge <task_id>` lands changes into the working tree without auto-commit (pass `-m "<message>"` to create one explicit commit instead).
- Reserve `ligong stop <task_id> --force` for an unresponsive detached job. A `stopping` response still requires confirmation.
"""


def normalize_delegation_profile(profile: str | None) -> str:
    raw = (profile or "").strip().lower()
    if not raw:
        return DEFAULT_DELEGATION_PROFILE
    if raw not in DELEGATION_PROFILES:
        raise ValueError(
            f"Unsupported delegation profile {profile!r}; expected one of: {', '.join(DELEGATION_PROFILES)}"
        )
    return raw


def render_antigravity_rule(profile: str = DEFAULT_DELEGATION_PROFILE) -> str:
    prof = normalize_delegation_profile(profile)
    spec = _PROFILE_SPECS[prof]
    return (
        f"## Ligong (`ligong` CLI) — {spec['title']}\n\n"
        f"- **Phase 0 Intent Gate (`{prof}` — {spec['bias']})** (classify every request BEFORE calling tools):\n"
        f"{spec['gate_antigravity']}\n"
        "- **Speed & Sharding Rules (CRITICAL — avoid slow serial runs)**:\n"
        "  1. **Mandatory `ligong batch` Sharding**: whenever work naturally splits into multiple independent repos, modules, or review/analysis angles, **NEVER** stuff everything into one serial `ligong run` — split naturally into parallel shards and run ONE `ligong batch --cwd <dir> --tasks-file <file>` (unlimited concurrency by default; pass `--concurrency N` only if you want to throttle).\n"
        "  2. **Pin Exact Coordinates (Zero Blind Search)**: before dispatching (using at most 1 fast `codegraph` / `find` lookup if needed), pack into every `<spec>`: (a) **exact file paths & symbol/line anchors** (+ 1 reference file), (b) **explicit dir/file scope boundaries** so the worker never scans whole monorepos, and (c) **one exact verification command** (for bulk audits, tell the worker to gather all facts in a single `python3 -c` / shell loop).\n"
        "  3. **Respect User Model Settings**: NEVER pass `-m` / `--model` or `--reasoning-effort` unless the user explicitly requested a specific model/effort — let `ligong` use the user's configured defaults (`--backend codex` only when explicitly requested).\n"
        "  4. **Avoid Serial Chaining**: bundle investigation and deliverable generation into one worker pass (or parallel `ligong batch` shards); once required facts/metrics are already in Brain, write the final synthesis directly instead of cold-starting a second worker.\n"
        '- **Run**: Single → `run_command(WaitMsBeforeAsync=500, toolSummary="⚡ Ligong: <task>")` with `ligong run --cwd <dir> --worktree-name <slug> "<spec>"` (or `--read-only`; use `--no-worktree` / batch `"use_worktree": false` for non-git dirs and direct git branch ops like `rebase`/`push`/`cherry-pick`; `ligong start` + `ligong wait <task_id>` for extra-long detached jobs). Parallel/sharded → `ligong batch --cwd <dir> --tasks-file <file>`. Always prefix delegated `toolSummary` / active `update_steps` item with `⚡ Ligong:` so background UI shows Ligong at a glance. Always give every task a short English slug (`--worktree-name <slug>` for worktree runs, `--name <slug>` for `--read-only`/`--no-worktree`, `"name"` in batch) plus `--summary "<简短中文说明>"` (or `"summary"` in batch) for the console hover tooltip. ZERO polling/timers; NEVER pass short `--timeout`; never delegate heavy native builds. Close out finished worktrees with `ligong merge <task_id>` or `ligong clean <task_id> --force` before replying; keep the worktree intact and report to the user if there are conflicts, failed validation, or valuable incomplete work.\n'
        "- **Stall Escalation**: if a worker stalls (`turns_completed == 0`), drifts off-spec, or still fails after 1 `resume_hint` pass, stop retrying and escalate back to Brain immediately.\n"
        "- **Footer (ONLY when `ligong` was used)**: end reply with `---` + 1 compact badge line:\n"
        "  `` **`⚡ LIGONG · 并发`** `<model> · 3路 22轮/48s · 本轮省 ~38.1k tok (~62%)` — <具体列出 Ligong 负责的模块/文件/产物与大脑复核结论，20–50字> · [trace](file://<progress_file>) ``\n"
        "  (icons: `🛠️` 编码 / `🔍` 审查 / `📊` 分析 / `⚡` 并发; copy `offload_hint` verbatim from JSON, omit token segment if absent; omit footer completely when unused).\n"
        + _REVIEW_RULES
    )


def render_antigravity_skill(profile: str = DEFAULT_DELEGATION_PROFILE) -> str:
    prof = normalize_delegation_profile(profile)
    spec = _PROFILE_SPECS[prof]
    return (
        "---\n"
        "name: qoder-worker\n"
        f"description: {spec['skill_desc']}\n"
        "---\n\n"
        "# qoder-worker\n\n"
        f"{spec['skill_intro']}\n\n"
        f"## Phase 0 Intent Gate (`{prof}` profile — classify BEFORE acting)\n"
        f"{spec['gate_antigravity']}\n\n"
        "## Fast Delegation Playbook (Pin Coordinates + Shard Early)\n"
        "1. **Pin Coordinates (eliminate blind search)**: spend at most 1 fast `codegraph` / `find` lookup to locate targets, then include in every `<spec>`:\n"
        "   - **Exact file paths + symbol/line anchors** (and 1 reference file for conventions);\n"
        "   - **Scope boundary** (exact directories/files to inspect vs skip);\n"
        "   - **Exact verification command** (and for bulk audits, instruct the worker to batch checks in ONE `python3 -c` script rather than turn-by-turn commands).\n"
        "2. **Mandatory Sharding (`ligong batch`)**: when work splits across independent repos, modules, or review/analysis angles, split naturally into parallel shards in a tasks JSON and run ONE `ligong batch --cwd <dir> --tasks-file <file>` (no artificial worker cap by default).\n"
        "3. **Single bounded task**: run in background via `run_command` (`WaitMsBeforeAsync=500`):\n"
        '   `ligong run --cwd <dir> --worktree-name <slug> "<spec>"` (use `--read-only` for scouting/reviews; use `--no-worktree` / batch `"use_worktree": false` for non-git dirs and direct git branch ops like `rebase`/`push`/`cherry-pick`; `ligong start` + `ligong wait <task_id>` for extra-long detached jobs). Always give every task a short English slug (`--worktree-name <slug>` for worktree runs, `--name <slug>` for `--read-only`/`--no-worktree`, `"name"` in batch) plus `--summary "<简短中文说明>"` (or `"summary"` in batch) for the console hover tooltip.\n'
        "4. **Respect User Settings**: NEVER pass `-m` / `--reasoning-effort` unless the user explicitly asked to override them.\n"
        "5. Verify `git_diff` / summary output, then close out finished worktrees with `ligong merge <task_id>` or `ligong clean <task_id> --force` before replying; keep the worktree intact and report to the user if there are conflicts, failed validation, or valuable incomplete work.\n"
        "6. **Avoid Serial Chaining**: bundle investigation and deliverable generation into one worker pass (or parallel `ligong batch` shards); once required facts/metrics are already in Brain, write the final synthesis directly instead of cold-starting a second worker.\n\n"
        "## Guardrails & Escalation\n"
        "- NEVER pass a short `--timeout` (activity watchdog: 300s idle / 3600s max); NEVER use polling/timers; NEVER delegate heavy multi-minute native builds.\n"
        "- **Stall Escalation**: on stall/timeout inspect `progress_file` and run `resume_hint` at most once; if `turns_completed == 0` or the worker drifts/fails after 1 retry, take over on Brain immediately.\n"
        "- ONLY when `ligong` was used, end your reply with `---` + 1 compact badge line (`` **`🛠️ LIGONG · 编码`** `` / `🔍 审查` / `📊 分析` / `⚡ 并发` + model/turns/time + verbatim `offload_hint` from JSON if present + concrete list of modules/files/artifacts handled & Brain review status + `[trace](file://<progress_file>)`); omit completely when unused.\n"
        + _REVIEW_RULES
    )


def render_codex_rule(profile: str = DEFAULT_DELEGATION_PROFILE) -> str:
    prof = normalize_delegation_profile(profile)
    spec = _PROFILE_SPECS[prof]
    return (
        f"## Ligong (`ligong` CLI) — {spec['title']}\n\n"
        f"- **Phase 0 Intent Gate (`{prof}` — {spec['bias']})** (classify every request BEFORE calling tools):\n"
        f"{spec['gate_codex']}\n"
        "- **Speed & Sharding Rules (CRITICAL)**:\n"
        "  1. **Mandatory `ligong batch` Sharding**: whenever work splits into multiple independent repos, modules, or review/analysis angles, split naturally into parallel shards and run ONE `ligong batch --cwd <dir> --tasks-file <file>` instead of one slow serial `ligong run` (no worker cap by default).\n"
        "  2. **Pin Exact Coordinates**: include exact target file paths, symbol/line anchors, explicit dir/file scope boundaries, and 1 exact verification command in every `<spec>` so workers never waste turns blind-searching (for bulk checks, instruct the worker to use a single `python3 -c` / shell loop).\n"
        "  3. **Respect User Model Settings**: NEVER pass `-m` / `--reasoning-effort` unless explicitly requested by the user.\n"
        "  4. **Avoid Serial Chaining**: bundle investigation and deliverable generation into one worker pass (or parallel `ligong batch` shards); once required facts/metrics are already in Brain, write the final synthesis directly instead of cold-starting a second worker.\n"
        '- **Run**: Single → `ligong run --cwd <dir> --worktree-name <slug> "<spec>"` (or `--read-only`; use `--no-worktree` / batch `"use_worktree": false` for non-git dirs and direct git branch ops like `rebase`/`push`/`cherry-pick`; `ligong start` + `ligong wait <task_id>` for extra-long detached jobs). Parallel/multi-part → `ligong batch --cwd <dir> --tasks-file <file>`. Always give every task a short English slug (`--worktree-name <slug>` for worktree runs, `--name <slug>` for `--read-only`/`--no-worktree`, `"name"` in batch) plus `--summary "<简短中文说明>"` (or `"summary"` in batch) for the console hover tooltip. MCP fallback: `dispatch_to_qoder` / `run_qoder_batch` / `wait_qoder_task` / `merge_qoder_worktree`. NEVER pass short `--timeout`; never delegate heavy native builds. Close out finished worktrees with `ligong merge <task_id>` or `ligong clean <task_id> --force` before replying; keep the worktree intact and report to the user if there are conflicts, failed validation, or valuable incomplete work.\n'
        "- **Stall Escalation**: if a worker stalls (`turns_completed == 0`), drifts off-spec, or still fails after 1 `resume_hint` pass, stop retrying and escalate back to Brain immediately.\n"
        "- **Footer (ONLY when `ligong` was used)**: end reply with `---` + 1 compact badge line:\n"
        "  `` **`⚡ LIGONG · 并发`** `<model> · 3路 22轮/48s · 本轮省 ~38.1k tok (~62%)` — <具体列出 Ligong 负责的模块/文件/产物与大脑复核结论，20–50字> · [trace](file://<progress_file>) ``\n"
        "  (icons: `🛠️` 编码 / `🔍` 审查 / `📊` 分析 / `⚡` 并发; copy `offload_hint` verbatim from JSON, omit token segment if absent; omit footer completely when unused).\n"
        + _REVIEW_RULES
    )


def render_codex_skill(profile: str = DEFAULT_DELEGATION_PROFILE) -> str:
    prof = normalize_delegation_profile(profile)
    spec = _PROFILE_SPECS[prof]
    return (
        "---\n"
        "name: qoder-worker\n"
        f"description: {spec['skill_desc']}\n"
        "---\n\n"
        "# qoder-worker\n\n"
        f"{spec['skill_intro']}\n\n"
        f"## Phase 0 Intent Gate (`{prof}` profile — classify BEFORE acting)\n"
        f"{spec['gate_codex']}\n\n"
        "## Fast Delegation Playbook (Pin Coordinates + Shard Early)\n"
        "1. **Pin Coordinates**: include exact target file paths, symbol/line anchors, explicit scope boundaries, and 1 verification command in `<spec>` (never pass `-m` / `--reasoning-effort` unless requested by the user).\n"
        "2. **Mandatory Sharding (`ligong batch`)**: when work spans independent repos, modules, or review angles, split naturally into parallel shards and run:\n"
        "   `ligong batch --cwd <dir> --tasks-file <file>`\n"
        "3. **Single bounded task**:\n"
        '   `ligong run --cwd <dir> --worktree-name <slug> "<spec>"` (use `--read-only` for scouting/reviews; use `--no-worktree` / batch `"use_worktree": false` for non-git dirs and direct git branch ops like `rebase`/`push`/`cherry-pick`; `ligong start` + `ligong wait <task_id>` for extra-long detached jobs). Always give every task a short English slug (`--worktree-name <slug>` for worktree runs, `--name <slug>` for `--read-only`/`--no-worktree`, `"name"` in batch) plus `--summary "<简短中文说明>"` (or `"summary"` in batch) for the console hover tooltip.\n'
        "4. Review returned `git_diff` / summary output, then close out finished worktrees with `ligong merge <task_id>` or `ligong clean <task_id> --force` before replying; keep the worktree intact and report to the user if there are conflicts, failed validation, or valuable incomplete work.\n"
        "5. **Avoid Serial Chaining**: bundle investigation and deliverable generation into one worker pass (or parallel `ligong batch` shards); once required facts/metrics are already in Brain, write the final synthesis directly instead of cold-starting a second worker.\n\n"
        "## MCP fallback\n"
        "If the shell sandbox blocks network/worktree access and `ligong` MCP tools are available, use `dispatch_to_qoder` / `run_qoder_batch` / `wait_qoder_task` / `merge_qoder_worktree`.\n\n"
        "## Guardrails & Escalation\n"
        "- NEVER pass a short `--timeout` (activity watchdog: 300s idle / 3600s max); NEVER delegate heavy multi-minute native builds.\n"
        "- **Stall Escalation**: on stall/timeout inspect `progress_file` and run `resume_hint` at most once; if `turns_completed == 0` or the worker drifts/fails after 1 retry, take over on Brain immediately.\n"
        "- ONLY when `ligong` was used, end your reply with `---` + 1 compact badge line (`` **`🛠️ LIGONG · 编码`** `` / `🔍 审查` / `📊 分析` / `⚡ 并发` + model/turns/time + verbatim `offload_hint` from JSON if present + concrete list of modules/files/artifacts handled & Brain review status + `[trace](file://<progress_file>)`); omit completely when unused.\n"
        + _REVIEW_RULES
    )


def render_claude_rule(profile: str = DEFAULT_DELEGATION_PROFILE) -> str:
    prof = normalize_delegation_profile(profile)
    spec = _PROFILE_SPECS[prof]
    return (
        f"## Ligong (Qoder Worker) Delegation — {spec['title']}\n\n"
        f"- **Policy ({prof}): Phase 0 Intent Gate**: classify every request BEFORE acting. {spec['gate_claude']}\n"
        "- **Speed & Sharding**: for independent repos, modules, or review/analysis angles, MUST split naturally into parallel shards via `ligong batch --cwd <dir> --tasks-file <file>` (unlimited concurrency by default). Always pin exact file paths, symbol/line anchors, scope boundaries, and 1 verification command in `<spec>` to eliminate blind search; never pass `-m` / `--reasoning-effort` unless explicitly requested by the user.\n"
        "- **Avoid Serial Chaining**: bundle investigation and deliverable generation into one worker pass (or parallel `ligong batch` shards); once required facts/metrics are already in Brain, write the final synthesis directly instead of cold-starting a second worker.\n"
        "- **No Built-in Subagents**: NEVER spawn built-in subagents (`Task` / `Explore`) for code exploration, analysis, or implementation — always route to `ligong` (default backend `qoder`; pass `--backend codex` only for cross-model review).\n"
        "- **Guardrails & Escalation**: NEVER pass a short `--timeout` (300s idle / 3600s ceiling); use `ligong start` + `ligong wait <task_id>` for extra-long detached jobs; MCP fallback: `dispatch_to_qoder` / `run_qoder_batch` / `wait_qoder_task` / `merge_qoder_worktree`; use `--no-worktree` (batch `\"use_worktree\": false`) for non-git dirs and direct git branch ops (`rebase`/`push`/`cherry-pick`); close out finished worktrees with `ligong merge <task_id>` or `ligong clean <task_id> --force` before replying; keep the worktree intact and report to the user if there are conflicts, failed validation, or valuable incomplete work. If a worker stalls (`turns_completed == 0`) or fails after 1 `resume_hint` retry, escalate back to Brain immediately.\n"
        "- **Attribution footer (1–2 lines max)**: ONLY when `ligong` was actually used, end your reply with `---` + 1 compact badge line (`` **`🛠️ LIGONG · 编码`** `` / `🔍 审查` / `📊 分析` / `⚡ 并发` + model/turns/time + verbatim `offload_hint` from JSON if present + concrete list of modules/files/artifacts handled & Brain review status + `[trace](file://<progress_file>)`); omit completely when unused.\n"
        + _REVIEW_RULES
    )


ANTIGRAVITY_GEMINI_RULE = render_antigravity_rule(DEFAULT_DELEGATION_PROFILE)
ANTIGRAVITY_SKILL = render_antigravity_skill(DEFAULT_DELEGATION_PROFILE)
CODEX_AGENTS_RULE = render_codex_rule(DEFAULT_DELEGATION_PROFILE)
CODEX_SKILL = render_codex_skill(DEFAULT_DELEGATION_PROFILE)
CLAUDE_RULE = render_claude_rule(DEFAULT_DELEGATION_PROFILE)

PAUSED_RULE = """\
## Ligong (`ligong` CLI) — PAUSED (Brain-Direct Mode)

- **Global Auto-Delegation is OFF** (`ligong off`): handle coding, code reviews, analysis, and subagents directly on the primary Brain for maximum speed.
- Do **NOT** automatically invoke `ligong` unless the user explicitly asks to use `ligong` / `qoder` in their prompt.
- **Global Switch**: if the user asks to re-enable or adjust global Ligong delegation, run `ligong on` or `ligong mode [heavy|balanced|eco]` (or `ligong session off` / `ligong session on` for the current chat session only).
"""

PAUSED_ANTIGRAVITY_SKILL = """\
---
name: qoder-worker
description: On-demand `ligong` CLI reference (global auto-delegation is currently PAUSED via `ligong off` — use ONLY when explicitly requested by the user).
---

# qoder-worker (Paused — Explicit Use Only)

Global Ligong auto-delegation is currently **OFF** (`ligong off`). Handle tasks directly on the primary Brain unless the user explicitly asks to run `ligong` (re-enable auto-delegation with `ligong on`).
"""


def _extract_delimited(text: str, start_marker: str, end_marker: str) -> str:
    start_idx = text.find(start_marker)
    end_idx = text.find(end_marker)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        return ""
    line_end = text.find("\n", end_idx)
    if line_end == -1:
        line_end = len(text)
    else:
        line_end += 1
    return text[start_idx:line_end]


def _atomic_text(path: Path, content: str) -> None:
    path = path.resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, delete=False, encoding="utf-8"
    ) as fh:
        tmp = Path(fh.name)
        try:
            if path.exists():
                os.fchmod(fh.fileno(), stat.S_IMODE(path.stat().st_mode))
            fh.write(content)
            fh.flush()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _upsert_delimited_block(
    path: Path, block: str, start_marker: str, end_marker: str, dry_run: bool
) -> dict[str, Any]:
    path = Path(path)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""

    marked = f"{start_marker}\n{block.rstrip()}\n{end_marker}\n"
    start_idx = existing.find(start_marker)
    end_idx = existing.find(end_marker)

    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        line_end = existing.find("\n", end_idx)
        if line_end == -1:
            line_end = len(existing)
        else:
            line_end += 1
        new_content = existing[:start_idx] + marked + existing[line_end:]
        action = "replaced"
    else:
        new_content = existing
        if new_content and not new_content.endswith("\n"):
            new_content += "\n"
        new_content += marked
        action = "inserted"

    if start_marker == LIGONG_MCP_START:
        tomllib.loads(new_content)
    if new_content == existing:
        action = "unchanged"

    result: dict[str, Any] = {
        "path": str(path),
        "action": action,
        "written": False,
        "dry_run": dry_run,
    }
    if action != "unchanged" and not dry_run:
        _atomic_text(path, new_content)
        result["written"] = True
    return result


def upsert_marked_block(path: Path, block: str, dry_run: bool = False) -> dict[str, Any]:
    """Insert or replace the `<!-- QODER_WORKER_START/END -->` block in a markdown file."""
    return _upsert_delimited_block(path, block, QODER_WORKER_START, QODER_WORKER_END, dry_run)


def _write_text_file(path: Path, content: str, dry_run: bool) -> dict[str, Any]:
    path = Path(path)
    exists = path.exists()
    unchanged = exists and path.read_text(encoding="utf-8") == content
    if unchanged:
        action = "unchanged"
    else:
        action = "replaced" if exists else "inserted"
    result: dict[str, Any] = {
        "path": str(path),
        "action": action,
        "written": False,
        "dry_run": dry_run,
    }
    if not unchanged and not dry_run:
        _atomic_text(path, content)
        result["written"] = True
    return result


def _remove_file_if_exists(path: Path, dry_run: bool) -> dict[str, Any] | None:
    path = Path(path)
    if not path.exists():
        return None
    if not dry_run:
        path.unlink(missing_ok=True)
    return {
        "path": str(path),
        "action": "removed",
        "written": not dry_run,
        "dry_run": dry_run,
    }


def upsert_codex_mcp_toml(
    config_path: Path,
    ligong_mcp_bin: str,
    qoder_bin: str,
    default_model: str,
    default_effort: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Idempotently add/update the ligong MCP server block in a Codex config.toml."""
    config_path = Path(config_path)
    existing = config_path.read_text(encoding="utf-8") if config_path.exists() else ""

    tomllib.loads(existing)
    managed = _extract_delimited(existing, LIGONG_MCP_START, LIGONG_MCP_END)
    if existing.count(LIGONG_MCP_START) != int(bool(managed)) or existing.count(LIGONG_MCP_END) != int(bool(managed)):
        raise ValueError("Malformed or duplicate Ligong markers. Leaving config.toml untouched.")
    outside = existing.replace(managed, "", 1) if managed else existing
    servers = tomllib.loads(outside).get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("Expected a TOML table for mcp_servers")  # noqa: TRY004 - invalid config data
    if "ligong" in servers:
        return {
            "path": str(config_path),
            "action": "skipped",
            "written": False,
            "dry_run": dry_run,
            "reason": "[mcp_servers.ligong] already defined outside the managed block",
        }

    block = (
        "[mcp_servers.ligong]\n"
        f"command = {json.dumps(ligong_mcp_bin, ensure_ascii=False)}\n"
        "\n"
        "[mcp_servers.ligong.env]\n"
        f"QODERCLI_BIN = {json.dumps(qoder_bin, ensure_ascii=False)}\n"
    )
    if os.environ.get("QODER_DEFAULT_MODEL") is not None:
        block += f"QODER_DEFAULT_MODEL = {json.dumps(default_model, ensure_ascii=False)}\n"
    if os.environ.get("QODER_DEFAULT_REASONING_EFFORT") is not None:
        block += f"QODER_DEFAULT_REASONING_EFFORT = {json.dumps(default_effort, ensure_ascii=False)}\n"
    return _upsert_delimited_block(config_path, block, LIGONG_MCP_START, LIGONG_MCP_END, dry_run)


def _resolve_ligong_hook_cmd() -> str:
    """Resolve the fastest zero-import-bloat command for Antigravity lifecycle hooks."""
    found_hook = shutil.which("ligong-hook")
    if found_hook:
        return json.dumps(found_hook) if " " in found_hook else found_hook
    ligong = shutil.which("ligong")
    if ligong:
        for base in (Path(ligong).resolve().parent, Path(ligong).parent):
            sibling = base / "ligong-hook"
            if sibling.exists():
                s = str(sibling)
                return json.dumps(s) if " " in s else s
            py_bin = base / "python"
            if py_bin.exists():
                p = str(py_bin)
                p_arg = json.dumps(p) if " " in p else p
                return f"{p_arg} -m ligong.hooks"
        l_arg = json.dumps(ligong) if " " in ligong else ligong
        return f"{l_arg} _hook"
    return "ligong _hook"


def _resolve_ligong_mcp_bin() -> str:
    found = shutil.which("ligong-mcp")
    if found:
        return found
    ligong = shutil.which("ligong")
    if ligong:
        for base in (Path(ligong).resolve().parent, Path(ligong).parent):
            sibling = base / "ligong-mcp"
            if sibling.exists():
                return str(sibling)
    return "ligong-mcp"


def _build_antigravity_plugin_manifest() -> str:
    manifest = {
        "name": ANTIGRAVITY_PLUGIN_NAME,
        "displayName": "Ligong Orchestrator",
        "description": (
            "Runtime delegation guardrails for Ligong: redirects built-in code/research subagents "
            "to local `ligong` workers and injects debounced Phase-0 / agent-usage reminders in long turns."
        ),
        "version": __version__,
        "repository": "https://github.com/qianxunslimg/ligong-qoder-mcp",
    }
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def _build_antigravity_hooks_json(hook_cmd: str, *, enabled: bool = True) -> str:
    hooks_cfg = {
        "ligong-subagent-guard": {
            "enabled": enabled,
            "PreToolUse": [
                {
                    "matcher": "invoke_subagent|run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook_cmd,
                            "timeout": 5,
                        }
                    ],
                }
            ],
        },
        "ligong-agent-usage-reminder": {
            "enabled": enabled,
            "PreInvocation": [
                {
                    "type": "command",
                    "command": hook_cmd,
                    "timeout": 5,
                }
            ],
        },
    }
    return json.dumps(hooks_cfg, indent=2, ensure_ascii=False) + "\n"


def _global_state_path(home: Path, env: dict[str, str] | None = None) -> Path:
    env_map = env if env is not None else os.environ
    explicit = env_map.get("LIGONG_STATE_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = env_map.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else home / ".config"
    return base / "ligong" / "state.json"


def _read_raw_state_dict(home: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
    path = _global_state_path(home, env)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return dict(raw) if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _read_global_state(home: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
    path = _global_state_path(home, env)
    raw = _read_raw_state_dict(home, env)
    raw_profile = str(raw.get("profile") or "").strip().lower()
    profile = raw_profile if raw_profile in DELEGATION_PROFILES else DEFAULT_DELEGATION_PROFILE
    return {
        "enabled": raw.get("enabled") is not False,
        "profile": profile,
        "updated_at": raw.get("updated_at"),
        "default_backend": raw.get("default_backend"),
        "default_model": raw.get("default_model"),
        "default_reasoning_effort": raw.get("default_reasoning_effort"),
        "codex_model": raw.get("codex_model"),
        "codex_reasoning_effort": raw.get("codex_reasoning_effort"),
        "state_file": str(path),
    }


def _brain_rule_paths(home: Path) -> dict[str, Path]:
    return {
        "antigravity": home / ".gemini" / "GEMINI.md",
        "codex": home / ".codex" / "AGENTS.md",
        "claude": home / ".claude" / "CLAUDE.md",
    }


def _file_has_ligong_markers(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    s = text.find(QODER_WORKER_START)
    e = text.find(QODER_WORKER_END)
    return s != -1 and e != -1 and e > s


def get_global_mode(
    *,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Inspect whether Ligong auto-delegation is globally enabled (`on`) or paused (`off`), plus active profile."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    state = _read_global_state(home, env)
    enabled = bool(state["enabled"])
    profile = str(state["profile"])
    configured_brains = [
        b for b, p in _brain_rule_paths(home).items() if _file_has_ligong_markers(p)
    ]
    plugin_hooks = home / ".gemini" / "config" / "plugins" / ANTIGRAVITY_PLUGIN_NAME / "hooks.json"
    return {
        "ok": True,
        "mode": "on" if enabled else "off",
        "enabled": enabled,
        "profile": profile,
        "effective_profile": profile if enabled else "off",
        "state_file": state["state_file"],
        "updated_at": state.get("updated_at"),
        "default_backend": state.get("default_backend") or "qoder",
        "default_model": state.get("default_model") or DEFAULT_MODEL_FALLBACK,
        "default_reasoning_effort": state.get("default_reasoning_effort") or DEFAULT_REASONING_EFFORT_FALLBACK,
        "codex_model": state.get("codex_model"),
        "codex_reasoning_effort": state.get("codex_reasoning_effort"),
        "configured_brains": configured_brains,
        "antigravity_hooks_installed": plugin_hooks.is_file(),
    }


def set_worker_preferences(
    *,
    backend: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    reset: bool = False,
    dry_run: bool = False,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Persist default Worker backend, model, and reasoning effort in `~/.config/ligong/state.json`."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    state_path = _global_state_path(home, env)
    merged = _read_raw_state_dict(home, env)
    merged.setdefault("enabled", True)

    if reset:
        for k in (
            "default_backend",
            "default_model",
            "default_reasoning_effort",
            "codex_model",
            "codex_reasoning_effort",
        ):
            merged.pop(k, None)
    else:
        target_backend = (
            backend.strip().lower()
            if backend and backend.strip()
            else str(merged.get("default_backend") or "qoder")
        )
        if target_backend not in ("qoder", "codex"):
            raise ValueError(f"Unsupported backend {target_backend!r}; expected 'qoder' or 'codex'")
        if backend and backend.strip():
            merged["default_backend"] = target_backend

        if model is not None and model.strip():
            if target_backend == "codex":
                merged["codex_model"] = model.strip()
            else:
                merged["default_model"] = model.strip()

        if reasoning_effort is not None and reasoning_effort.strip():
            if target_backend == "codex":
                merged["codex_reasoning_effort"] = reasoning_effort.strip()
            else:
                merged["default_reasoning_effort"] = reasoning_effort.strip()

    merged["updated_at"] = round(time.time(), 3)
    file_res = _write_text_file(
        state_path,
        json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
        dry_run,
    )
    active_backend = str(merged.get("default_backend") or "qoder")
    return {
        "ok": True,
        "state_file": str(state_path),
        "default_backend": active_backend,
        "default_model": (
            merged.get("codex_model")
            if active_backend == "codex"
            else (merged.get("default_model") or DEFAULT_MODEL_FALLBACK)
        ),
        "default_reasoning_effort": (
            merged.get("codex_reasoning_effort")
            if active_backend == "codex"
            else (merged.get("default_reasoning_effort") or DEFAULT_REASONING_EFFORT_FALLBACK)
        ),
        "qoder_model": merged.get("default_model") or DEFAULT_MODEL_FALLBACK,
        "qoder_effort": merged.get("default_reasoning_effort") or DEFAULT_REASONING_EFFORT_FALLBACK,
        "codex_model": merged.get("codex_model"),
        "codex_effort": merged.get("codex_reasoning_effort"),
        "file": file_res,
    }


def set_global_mode(
    enabled: bool,
    *,
    profile: str | None = None,
    dry_run: bool = False,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Switch global Ligong auto-delegation ON/OFF or change delegation profile (`heavy`/`balanced`/`eco`)."""
    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    state_path = _global_state_path(home, env)
    now_ts = round(time.time(), 3)
    merged = _read_raw_state_dict(home, env)
    existing_prof = str(merged.get("profile") or "").strip().lower()
    if profile is not None:
        active_profile = normalize_delegation_profile(profile)
    elif existing_prof in DELEGATION_PROFILES:
        active_profile = existing_prof
    else:
        active_profile = DEFAULT_DELEGATION_PROFILE

    merged["enabled"] = bool(enabled)
    merged["profile"] = active_profile
    merged["updated_at"] = now_ts
    state_payload = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"

    files: list[dict[str, Any]] = [
        _write_text_file(state_path, state_payload, dry_run)
    ]

    rule_map = {
        "antigravity": render_antigravity_rule(active_profile) if enabled else PAUSED_RULE,
        "codex": render_codex_rule(active_profile) if enabled else PAUSED_RULE,
        "claude": render_claude_rule(active_profile) if enabled else PAUSED_RULE,
    }
    updated_brains: list[str] = []
    for brain_name, rule_path in _brain_rule_paths(home).items():
        if _file_has_ligong_markers(rule_path):
            updated_brains.append(brain_name)
            files.append(upsert_marked_block(rule_path, rule_map[brain_name], dry_run=dry_run))

    # Sync skill descriptions and Antigravity hooks if present
    agy_skill = home / ".gemini" / "config" / "skills" / "qoder-worker" / "SKILL.md"
    if agy_skill.is_file():
        files.append(
            _write_text_file(
                agy_skill,
                render_antigravity_skill(active_profile) if enabled else PAUSED_ANTIGRAVITY_SKILL,
                dry_run,
            )
        )

    codex_skill = home / ".codex" / "skills" / "qoder-worker" / "SKILL.md"
    if codex_skill.is_file():
        files.append(
            _write_text_file(
                codex_skill,
                render_codex_skill(active_profile) if enabled else PAUSED_ANTIGRAVITY_SKILL,
                dry_run,
            )
        )

    plugin_hooks = home / ".gemini" / "config" / "plugins" / ANTIGRAVITY_PLUGIN_NAME / "hooks.json"
    if plugin_hooks.is_file():
        hook_cmd = _resolve_ligong_hook_cmd()
        files.append(
            _write_text_file(
                plugin_hooks,
                _build_antigravity_hooks_json(hook_cmd, enabled=enabled),
                dry_run,
            )
        )

    return {
        "ok": True,
        "mode": "on" if enabled else "off",
        "enabled": bool(enabled),
        "profile": active_profile,
        "effective_profile": active_profile if enabled else "off",
        "dry_run": dry_run,
        "home_dir": str(home),
        "updated_brains": updated_brains,
        "files": files,
    }


def setup_brain(
    brain: str,
    *,
    with_mcp: bool = False,
    with_hooks: bool = True,
    dry_run: bool = False,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    brain = (brain or "").strip().lower()
    if brain not in SUPPORTED_BRAINS:
        raise ValueError(
            f"Unsupported brain {brain!r}; expected one of {', '.join(SUPPORTED_BRAINS)}"
        )

    home = Path(home_dir).expanduser() if home_dir is not None else Path.home()

    qoder_bin = _resolve_qoder_bin()
    hook_cmd = _resolve_ligong_hook_cmd()
    ligong_mcp_bin = _resolve_ligong_mcp_bin()
    default_model = _resolve_model(None) or DEFAULT_MODEL_FALLBACK
    default_effort = _resolve_reasoning_effort(None) or DEFAULT_REASONING_EFFORT_FALLBACK
    active_profile = str(_read_global_state(home)["profile"])

    files: list[dict[str, Any]] = []
    if brain == "codex" and with_mcp:
        # Validate the TOML before touching any other user files.
        upsert_codex_mcp_toml(
            home / ".codex" / "config.toml", ligong_mcp_bin, qoder_bin,
            default_model, default_effort, dry_run=True,
        )

    if brain == "antigravity":
        state_path = _global_state_path(home)
        if state_path.is_file() and not _read_global_state(home)["enabled"]:
            merged = _read_raw_state_dict(home)
            merged["enabled"] = True
            merged["updated_at"] = round(time.time(), 3)
            files.append(
                _write_text_file(
                    state_path,
                    json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                    dry_run,
                )
            )
        files.append(
            upsert_marked_block(
                home / ".gemini" / "GEMINI.md",
                render_antigravity_rule(active_profile),
                dry_run=dry_run,
            )
        )
        files.append(
            _write_text_file(
                home / ".gemini" / "config" / "skills" / "qoder-worker" / "SKILL.md",
                render_antigravity_skill(active_profile),
                dry_run,
            )
        )
        plugin_dir = home / ".gemini" / "config" / "plugins" / ANTIGRAVITY_PLUGIN_NAME
        if with_hooks:
            files.append(
                _write_text_file(
                    plugin_dir / "plugin.json",
                    _build_antigravity_plugin_manifest(),
                    dry_run,
                )
            )
            files.append(
                _write_text_file(
                    plugin_dir / "hooks.json",
                    _build_antigravity_hooks_json(hook_cmd),
                    dry_run,
                )
            )
        else:
            for stale in (plugin_dir / "hooks.json", plugin_dir / "plugin.json"):
                removed = _remove_file_if_exists(stale, dry_run)
                if removed is not None:
                    files.append(removed)
    elif brain == "codex":
        state_path = _global_state_path(home)
        if state_path.is_file() and not _read_global_state(home)["enabled"]:
            merged = _read_raw_state_dict(home)
            merged["enabled"] = True
            merged["updated_at"] = round(time.time(), 3)
            files.append(
                _write_text_file(
                    state_path,
                    json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                    dry_run,
                )
            )
        files.append(
            upsert_marked_block(
                home / ".codex" / "AGENTS.md",
                render_codex_rule(active_profile),
                dry_run=dry_run,
            )
        )
        files.append(
            _write_text_file(
                home / ".codex" / "skills" / "qoder-worker" / "SKILL.md",
                render_codex_skill(active_profile),
                dry_run,
            )
        )
        if with_mcp:
            files.append(
                upsert_codex_mcp_toml(
                    home / ".codex" / "config.toml",
                    ligong_mcp_bin,
                    qoder_bin,
                    default_model,
                    default_effort,
                    dry_run=dry_run,
                )
            )
    elif brain == "claude":
        state_path = _global_state_path(home)
        if state_path.is_file() and not _read_global_state(home)["enabled"]:
            merged = _read_raw_state_dict(home)
            merged["enabled"] = True
            merged["updated_at"] = round(time.time(), 3)
            files.append(
                _write_text_file(
                    state_path,
                    json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                    dry_run,
                )
            )
        files.append(
            upsert_marked_block(
                home / ".claude" / "CLAUDE.md",
                render_claude_rule(active_profile),
                dry_run=dry_run,
            )
        )
    elif brain == "vscode":
        return setup_vscode_extension(dry_run=dry_run)

    return {
        "ok": True,
        "brain": brain,
        "with_mcp": with_mcp,
        "with_hooks": with_hooks if brain == "antigravity" else False,
        "dry_run": dry_run,
        "home_dir": str(home),
        "files": files,
    }


def _find_remote_editor_cli(home: Path, cli_name: str) -> str | None:
    """Locate the newest VS Code / Cursor / Windsurf remote-cli inside WSL / Remote-SSH."""
    server_dirs = {
        "code": home / ".vscode-server" / "bin",
        "cursor": home / ".cursor-server" / "bin",
        "windsurf": home / ".windsurf-server" / "bin",
    }
    base = server_dirs.get(cli_name)
    if not base or not base.is_dir():
        return None
    candidates: list[tuple[float, Path]] = []
    try:
        for commit_dir in base.iterdir():
            if not commit_dir.is_dir():
                continue
            cli_path = commit_dir / "bin" / "remote-cli" / cli_name
            if cli_path.is_file() and os.access(cli_path, os.X_OK):
                try:
                    mtime = cli_path.stat().st_mtime
                except OSError:
                    mtime = 0.0
                candidates.append((mtime, cli_path))
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return str(candidates[0][1])


def _is_windows_mount_path(bin_path: str | None) -> bool:
    if not bin_path:
        return False
    norm = bin_path.replace("\\", "/")
    return norm.startswith("/mnt/") and len(norm) >= 7 and norm[6] == "/"


def setup_vscode_extension(*, dry_run: bool = False, dev: bool = False) -> dict[str, Any]:
    """Package and install the bundled `vscode-ligong` status bar extension into VS Code / Cursor."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    ext_dir = repo_root / "vscode-ligong"
    if not ext_dir.is_dir():
        raise ValueError(f"Bundled VS Code extension not found at {ext_dir}")

    pkg = json.loads((ext_dir / "package.json").read_text(encoding="utf-8"))
    home = Path.home()

    if dev:
        ext_roots = [home / ".vscode" / "extensions"]
        for remote_root in (
            home / ".vscode-server" / "extensions",
            home / ".cursor-server" / "extensions",
            home / ".windsurf-server" / "extensions",
        ):
            if remote_root.is_dir():
                ext_roots.append(remote_root)
        targets: list[str] = []
        for ext_root in ext_roots:
            target = ext_root / f"{pkg['publisher']}.{pkg['name']}-{pkg['version']}"
            targets.append(str(target))
            if not dry_run:
                ext_root.mkdir(parents=True, exist_ok=True)
                for old in ext_root.glob(f"{pkg['publisher']}.{pkg['name']}-*"):
                    if old.is_symlink() or old.is_file():
                        old.unlink()
                    elif old.is_dir():
                        shutil.rmtree(old, ignore_errors=True)
                target.symlink_to(ext_dir, target_is_directory=True)
        return {
            "ok": True,
            "mode": "dev-symlink",
            "target": targets[0],
            "targets": targets,
            "source": str(ext_dir),
            "dry_run": dry_run,
        }

    packager = ext_dir / "scripts" / "package_vsix.py"
    if not packager.is_file():
        raise ValueError(f"Bundled VS Code extension not found at {ext_dir}")
    vsix_path = ext_dir / f"{pkg['name']}-{pkg['version']}.vsix"

    editors: list[dict[str, Any]] = []
    for cli_name in ("code", "cursor", "windsurf", "codium"):
        cli_bin = shutil.which(cli_name)
        remote_bin = _find_remote_editor_cli(home, cli_name)
        # Inside WSL2, prefer the Linux remote-cli over a `/mnt/c/...` Windows shim so the VSIX
        # installs into the WSL extension host where `ligong` lives.
        if remote_bin and (cli_bin is None or _is_windows_mount_path(cli_bin)):
            cli_bin = remote_bin
        if cli_bin:
            editors.append({"editor": cli_name, "bin": cli_bin, "installed": False})

    if dry_run:
        return {
            "ok": True,
            "brain": "vscode",
            "dry_run": True,
            "vsix": str(vsix_path),
            "editors": editors,
        }

    import sys

    subprocess.run([sys.executable, str(packager), str(vsix_path)], check=True, capture_output=True, text=True)

    for item in editors:
        proc = subprocess.run(
            [item["bin"], "--install-extension", str(vsix_path), "--force"],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        item["installed"] = proc.returncode == 0
        if proc.returncode != 0:
            item["error"] = (proc.stderr or proc.stdout).strip()

    # Remove superseded older versions across local and Remote-WSL/SSH extension hosts
    keep_dirname = f"{pkg['publisher']}.{pkg['name']}-{pkg['version']}"
    for ext_root in (
        home / ".vscode" / "extensions",
        home / ".vscode-server" / "extensions",
        home / ".cursor" / "extensions",
        home / ".cursor-server" / "extensions",
        home / ".windsurf-server" / "extensions",
    ):
        if not ext_root.is_dir():
            continue
        for old_dir in ext_root.glob(f"{pkg['publisher']}.{pkg['name']}-*"):
            if old_dir.is_dir() and old_dir.name != keep_dirname:
                shutil.rmtree(old_dir, ignore_errors=True)

    return {
        "ok": True,
        "brain": "vscode",
        "dry_run": False,
        "vsix": str(vsix_path),
        "editors": editors,
    }
