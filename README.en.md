<div align="center">

<img src="assets/logo.svg" alt="Ligong Logo" width="76" height="76" />

# ligong-qoder-mcp

[简体中文](README.md) | [English](README.en.md)

**Let your expensive Brain think and review diffs; hand the coding, log digging, and test loops to a tireless local Worker.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-2.x-6B4FBB?logo=anthropic&logoColor=white)](https://modelcontextprotocol.io/)
[![CI](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/qianxunslimg/ligong-qoder-mcp?color=10B981)](https://github.com/qianxunslimg/ligong-qoder-mcp/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981)](LICENSE)

[Console](#console) • [How It Works](#how-it-works) • [Quick Start](#quickstart) • [Profiles](#profiles) • [Commands](#usage)

</div>

---

Frontier AI models (Gemini / Claude / GPT) are sharp, but their quota is expensive and bloated contexts hurt both speed and cost. Meanwhile, you may already have a high-quota local `qodercli` (or `codex`). **Ligong** (*力工*, “worker”) connects the two: **your primary model stays the Architect (plan, spec, review diffs), while isolated local workers do the heavy lifting in parallel** and hand back only clean summaries and incremental diffs.

<a id="console"></a>
## Visual Console

Zero-dependency sidebar for VS Code / Cursor / Windsurf—no terminal popups. Switch profiles, watch live progress, inspect inline errors, preview diffs, and merge branches right in the editor.

<table>
  <tr>
    <td align="center" width="50%">
      <img src="assets/console-overview.png" width="340" alt="Ligong Console Overview" />
      <br/><sub><b>Overview</b>: 3-tier policy slider, active queue, pending branches, 7-day usage, recent runs</sub>
    </td>
    <td align="center" width="50%">
      <img src="assets/console-stream.png" width="340" alt="Ligong Console Live Stream" />
      <br/><sub><b>Live Event Stream</b>: per-turn thinking & tool calls, inline errors, per-model breakdown</sub>
    </td>
  </tr>
</table>

---

<a id="how-it-works"></a>
## How It Works

```mermaid
flowchart LR
    U["👤 Request"] --> B["🧠 Primary Brain (Architect)<br/>Plan · Spec · Review Diff"]
    B -->|"Tiny edits / Q&A"| B
    B -->|"Dispatch"| C{"⚡ ligong"}

    C -->|"Single task"| R["ligong run<br/>Isolated Worktree / Read-Only Sandbox"]
    C -->|"Multi-module / Multi-repo"| BA["ligong batch<br/>Unlimited Concurrency by Default"]

    R --> W["⚙️ Worker (qodercli / codex)"]
    BA --> W

    W -->|"All done · 1 wake-up"| REV["🔍 Brain Reviews Incremental Diff"]
    REV -->|"Approved"| M["🔀 ligong merge"]
    REV -->|"Follow-up"| RES["🔄 ligong run -r session_id"]
    REV -->|"Discard"| CL["🧹 ligong clean --force"]
```

- **Clean isolation & zero surprise commits**: writes run in isolated Git worktrees (automatically inheriting uncommitted working-tree edits via a synthetic worktree baseline without touching main history); `ligong merge` lands directly into your working tree with **0 commits by default** (pass `-m` only when you want a commit); empty no-op worktrees auto-clean; read-only audits run inside a Linux `bwrap` sandbox.
- **Lean Brain context**: follow-ups return only that turn's incremental diff; multi-shard `ligong batch` prints `git_diff_stat` by default (full diff stays in `result.json` and `ligong review`), and oversized read-only outputs are bounded in stdout.
- **Built-in guardrails**: activity watchdog, zero-edit anti-spin stop-loss, hard turn cap, zombie task self-healing (`ligong gc`), and direct error surfacing in CLI and console.
- **Zero-polling parallelism**: `ligong batch` shares one immutable repo baseline per batch, runs all independent tasks at once, and wakes the Brain once when everything finishes.

---

<a id="quickstart"></a>
## Quick Start

Requires Python `>= 3.10`, [`uv`](https://docs.astral.sh/uv/), and a logged-in `qodercli` (or `codex`); `--read-only` also needs Linux + `bwrap` (on Windows, use **WSL2** with `bubblewrap` installed and keep repos on the WSL ext4 filesystem under `~/` rather than `/mnt/c`).

### Option 1: Let Your AI Install It (Recommended)

Paste this prompt into **Antigravity / Codex / Claude Code / Cursor** and let your AI handle installation and verification:

```text
Please install and configure Ligong based on https://github.com/qianxunslimg/ligong-qoder-mcp:
1. Clone the repo (e.g. to `~/ligong-qoder-mcp`), run `uv sync`, and symlink `.venv/bin/ligong` to `~/.local/bin/ligong` (or `uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git` if I don't need the VS Code sidebar).
2. Run the matching `ligong setup antigravity` / `ligong setup codex` / `ligong setup claude` for my primary agent, and run `ligong setup vscode` to install the sidebar console.
3. Run `ligong doctor` to verify the environment and report back.
```

### Option 2: Manual 3-Step Setup

```bash
# 1. Clone repo & install CLI (or `uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git` for CLI-only)
git clone https://github.com/qianxunslimg/ligong-qoder-mcp.git
cd ligong-qoder-mcp && uv sync
ln -sf "$PWD/.venv/bin/ligong" ~/.local/bin/ligong
ligong doctor

# 2. Wire up your Brain & editor (pick any; updates only marked blocks)
ligong setup antigravity      # Gemini / Antigravity (rules + skill + hooks)
ligong setup codex            # Codex (add --with-mcp to also configure MCP)
ligong setup claude           # Claude Code
ligong setup vscode           # Package & install VS Code / Cursor sidebar console (--dev for symlink)

# 3. Run & land your first task
ligong run --cwd /path/to/repo --worktree-name feat-auth --summary "Implement JWT auth & tests" \
  "Implement JWT verification in src/auth.py, add unit tests, and run pytest -q"
ligong merge <task_id>        # Approve: apply cleanly to working tree (0 commits; pass -m to commit) & clean worktree
ligong clean <task_id> --force  # Discard: remove worktree and temporary branch
```

---

<a id="profiles"></a>
## Delegation Profiles & Directory Rules

Switch profiles anytime via CLI or the sidebar slider—one action syncs every configured Brain:

| Profile | Command | Division of Labor | Reference Coding Savings |
| :--- | :--- | :--- | :---: |
| **Paused (`off`)** | `ligong off` | 100% Brain-direct, auto-delegation disabled | — |
| **Brain-First (`heavy`)** | `ligong mode heavy` | Routine coding on Brain; large logs & wide audits on Ligong | **~30–45%** |
| **Balanced (`balanced` · default)** | `ligong mode balanced` | Design, small fixes & review on Brain; heavy coding & audits on Ligong | **~50–65%** |
| **Worker-First (`eco`)** | `ligong mode eco` | Decisions, specs, synthesis & diff review on Brain; heavy read/write on Ligong | **~65–80%** |

> Pair Ligong with `/compact` at clean milestones for best savings; tiny one-line edits are always faster directly on the Brain.

```bash
ligong off / ligong on                # Pause / resume auto-delegation
ligong model Auto -e auto             # Switch default model & effort (--reset to restore)

# Per-directory routing (shared across CLI, MCP, and hooks)
ligong rules add ~/personal disable   # Silence auto-delegation in this directory
ligong rules add ~/side-proj codex    # Route this directory to codex by default
ligong rules list
```

---

<a id="usage"></a>
## Everyday Commands

```bash
# Single tasks: isolated write / Codex review / read-only sandbox / session resume
ligong run --cwd /repo --worktree-name fix-bug "Fix edge cases and run unit tests"
ligong run --backend codex --cwd /repo --read-only "Review for race conditions"
ligong run --cwd /repo --read-only --output-dir /tmp/out 'Write report to $LIGONG_OUTPUT_DIR/report.md'
ligong run --cwd <worktree_path> --no-worktree -r <session_id> "Address review comments"

# Parallel batch (unlimited concurrency by default; --concurrency N optional)
ligong batch --cwd /repo --tasks-file /tmp/tasks.json

# Detached jobs, live monitoring, telemetry & cleanup
ligong start --cwd /repo --worktree-name big-task -f /tmp/spec.md
ligong watch                          # Tail live thinking & tool activity
ligong wait <task_id>                 # Wait for completion and print JSON
ligong stop <task_id> [--force]       # Gracefully stop a running job
ligong review <task_id>               # Refresh and view full diff snapshot locally
ligong stats --days 7                 # 7-day savings, per-model & per-repo stats
ligong gc [--days 14] [--apply]       # Self-heal zombie runs & expire old logs (keeps stats ledger)
```

<details>
<summary>🔌 MCP Server Setup (Cursor / Claude Desktop / Zed)</summary>

```json
{
  "mcpServers": {
    "ligong": {
      "command": "/abs/path/to/ligong-qoder-mcp/.venv/bin/ligong-mcp",
      "env": {
        "QODER_DEFAULT_MODEL": "Auto",
        "QODER_DEFAULT_REASONING_EFFORT": "auto"
      }
    }
  }
}
```

Exposes 11 tools: `dispatch_to_qoder`, `run_qoder_batch`, `start_qoder_task`, `get_qoder_task`, `wait_qoder_task`, `list_qoder_tasks`, `cancel_qoder_task`, `list_qoder_models`, `review_qoder_worktree`, `merge_qoder_worktree`, `cleanup_qoder_worktree`.

</details>

<details>
<summary>⚙️ Key Environment Variables</summary>

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `QODER_DEFAULT_MODEL` / `QODER_DEFAULT_REASONING_EFFORT` | `Auto` / `auto` | Default Qoder model & reasoning effort |
| `LIGONG_DEFAULT_BACKEND` | `qoder` | Default backend (`qoder` / `codex`) |
| `LIGONG_IDLE_TIMEOUT` / `LIGONG_MAX_RUNTIME` | `300` / `3600` | Idle watchdog / max runtime (seconds, `0` = unlimited) |
| `LIGONG_MAX_TURNS` / `LIGONG_NO_EDIT_TURNS` | `240` / `160` | Max turns / zero-edit stop-loss turns (`0` = off) |
| `LIGONG_MAX_RESULT_CHARS` | `16000` | Compact CLI stdout cap (disk `result.json` stays intact) |
| `LIGONG_DIFF_MODE` / `LIGONG_COMPACT_DIFF_CHARS` | `auto` / `8000` | Stdout diff detail (`auto`/`stat`/`compact`/`full`) & char cap |
| `LIGONG_DISABLE_HOOKS` / `LIGONG_QUIET` | `0` / `0` | Mute runtime hooks / silence live stderr progress |

</details>

<details>
<summary>🧪 Local Tests & Model Arena</summary>

```bash
uv run python -m unittest discover -s tests -q
(cd vscode-ligong && npm test)
uv run python benchmarks/model_arena.py --models Auto Fast Qwen4-Max --concurrency 4
```

</details>
