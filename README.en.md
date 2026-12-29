<div align="center">

<img src="assets/logo.svg" alt="Ligong Logo" width="76" height="76" />

# Ligong · 力工 (`ligong-qoder-mcp`)

[简体中文](README.md) | [English](README.en.md)

**🧠 Keep your pricey frontier Brain in the penthouse (plan, spec, review diffs);**<br/>
**⚡ send tireless local Workers to the isolated jobsite (write code, dig logs, grind test loops).**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-2.x-6B4FBB?logo=anthropic&logoColor=white)](https://modelcontextprotocol.io/)
[![CI](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml)
[![Release](https://github.com/qianxunslimg/ligong-qoder-mcp/releases)](https://github.com/qianxunslimg/ligong-qoder-mcp/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981)](LICENSE)

[🤔 Why Ligong?](#why) • [🎛️ Sidebar Console](#console) • [⚙️ Pipeline](#how-it-works) • [🚀 30s Onboarding](#quickstart) • [🎚️ Profiles & 3-Level Mute](#profiles) • [🧰 Cheat Sheet](#usage)

</div>

---

<a id="why"></a>
## 🤔 Why Ligong?

Using Claude / Gemini / GPT to brute-force large repositories feels like **hiring a Principal Architect to lay bricks by hand**—twenty file reads, three hundred lines of edits, and four pytest retry loops later, your 5-hour Pro quota bar is flashing red. Grab a 5-minute coffee on a 300k-token chat, and a prefix-cache miss quietly bills the whole history all over again.

Meanwhile, a high-quota local `qodercli` (or `codex`) is sitting right there on your machine. **Ligong** (*力工*, “hard-hat worker”) pairs them up: **your primary Brain acts as the Foreman, dispatching heavy read/write work to isolated local workers in parallel.**

| Dimension | 😭 Frontier Brain Soloing Everything | 😎 Brain as Foreman + Ligong Crew |
| :--- | :--- | :--- |
| **💰 Quota Burn** | Raw files, giant logs, and stack traces flood Brain context | Brain sends tight specs & reviews incremental diffs—saves **~55–70%** on delegated turns |
| **⚡ Throughput** | Single-threaded file-by-file slog | `ligong batch` **fans out in parallel** and wakes the Brain once when everyone finishes |
| **🧹 Git Hygiene** | Stray branches and noisy AI-branded commits in your history | Isolated Git worktrees (auto-inheriting dirty local edits) + **0-commit `ligong merge`** |
| **🛡️ Runaway Safety** | Silent spin loops torch your quota while you aren't looking | Idle watchdog + zero-edit stop-loss + turn cap + `ligong gc` zombie self-healing |

---

<a id="console"></a>
## 🎛️ Visual Console: Zero-Popup Supervision

A zero-dependency native sidebar for VS Code / Cursor / Windsurf (plain JS, **zero terminal popups**). Flip profiles, inspect daily `%` quota savings, filter failures, preview diffs, and land worktrees from one panel:

<table>
  <tr>
    <td align="center" width="50%">
      <img src="assets/console-overview.png" width="350" alt="Ligong Console Overview" />
      <br/><sub><b>📊 Overview & Daily Savings Ledger</b>: 3-tier slider, live queue, 7-day saving <code>%</code> bar chart (click any day for details), full history pager & <code>[All | Issues]</code> search/filter</sub>
    </td>
    <td align="center" width="50%">
      <img src="assets/console-stream.png" width="350" alt="Ligong Console Live Stream" />
      <br/><sub><b>🔍 Inline Stream & Dual Telemetry</b>: in-place thinking/tool accordion, status pills (zero-edit stop / idle timeout / turn cap), and <code>[Daily | By Model]</code> breakdown</sub>
    </td>
  </tr>
</table>

---

<a id="how-it-works"></a>
## ⚙️ Pipeline & Engineering Guardrails

```mermaid
flowchart LR
    U["👤 Your Request"] --> B["🧠 Primary Brain (Foreman)<br/>Plan · Spec · Strict Diff Review"]
    B -->|"2-line tweak / Q&A"| B
    B -->|"Heavy work"| C{"⚡ ligong"}

    C -->|"Single job"| R["ligong run<br/>Isolated Worktree / Read-Only Sandbox"]
    C -->|"Multi-repo / Shards"| BA["ligong batch<br/>Unlimited Parallelism by Default"]

    R --> W["🛠️ Worker (qodercli / codex)"]
    BA --> W

    W -->|"All done · 1 wake-up"| REV["🔍 Brain Audits Core Diff Hunks"]
    REV -->|"Approved"| M["🔀 ligong merge (0 commits)"]
    REV -->|"Needs polish"| RES["🔄 ligong run -r session_id"]
    REV -->|"Scrap it"| CL["🧹 ligong clean --force"]
```

- 🪪 **Zero-commit landing & dirty working-tree inheritance**: new worktrees automatically inherit uncommitted local edits via an ephemeral synthetic baseline without touching your main `git status`; `ligong merge` applies cleanly into your working tree (**0 automatic commits**, pass `-m` only when you want one), and no-op empty worktrees auto-clean on exit. Read-only jobs run inside a Linux `bwrap` sandbox.
- 🪶 **Strict context diet (`--diff-mode`) without blind merges**: session follow-ups return only that turn's incremental diff; `ligong batch` defaults to `git_diff_stat` on stdout while keeping full patches on disk for `ligong review <task_id>` inspection before landing.
- 🛡️ **Anti-slacking & anti-spin watchdogs**: 300s idle breaker, zero-edit write stop-loss, 240-turn hard ceiling, and automatic zombie PID reconciliation (`ligong gc`).
- 🪟 **Linux, macOS & Windows WSL2 ready**: the extension runs with `extensionKind: ["workspace"]`, attaching directly inside **Remote-WSL / Remote-SSH** workspaces.

---

<a id="quickstart"></a>
## 🚀 30-Second Onboarding

Requires Python `>= 3.10`, [`uv`](https://docs.astral.sh/uv/), and an authenticated `qodercli` (or `codex`). `--read-only` sandboxing requires Linux + `bwrap` (on Windows, use **WSL2** with `sudo apt install bubblewrap` and keep repositories on WSL ext4 under `~/` rather than `/mnt/c`).

### ✨ Option 1: Toss It to Your AI (Recommended)

Paste this prompt into **Antigravity / Codex / Claude Code / Cursor** and let your agent set itself up:

```text
Please install and configure Ligong from https://github.com/qianxunslimg/ligong-qoder-mcp:
1. Clone the repo (e.g. to `~/ligong-qoder-mcp`), run `uv sync`, and symlink `.venv/bin/ligong` to `~/.local/bin/ligong` (or run `uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git` if I don't need the VS Code sidebar).
2. Run `ligong setup antigravity` / `ligong setup codex` / `ligong setup claude` for my current agent, and run `ligong setup vscode` to install the sidebar console.
3. Run `ligong doctor` to verify everything and report back.
```

### 🔧 Option 2: Manual 3-Step Setup

```bash
# 1. Clone, install CLI & run health check
git clone https://github.com/qianxunslimg/ligong-qoder-mcp.git
cd ligong-qoder-mcp && uv sync
ln -sf "$PWD/.venv/bin/ligong" ~/.local/bin/ligong
ligong doctor

# 2. Wire up your Brain & editor (updates only fenced marker blocks; never clobbers your config)
ligong setup antigravity      # Gemini / Antigravity (rules + skill + hooks)
ligong setup codex            # Codex (add --with-mcp to also register MCP)
ligong setup claude           # Claude Code
ligong setup vscode           # Install VS Code / Cursor / Windsurf sidebar (--dev for symlink)

# 3. Dispatch & land your first job
ligong run --cwd /path/to/repo --worktree-name feat-auth --summary "Implement JWT auth & tests" \
  "Implement JWT verification in src/auth.py, add unit tests, and run pytest -q"
ligong review <task_id>       # Inspect full incremental diff
ligong merge <task_id>        # Approve: 0-commit landing into working tree + worktree cleanup
ligong clean <task_id> --force  # Discard: delete worktree and temporary branch
```

---

<a id="profiles"></a>
## 🎚️ Delegation Profiles & 3-Level Mute

Dial delegation up or down anytime from the sidebar slider or CLI—all configured Brains sync immediately:

| Profile | Command | Foreman vs. Crew Split | Ref. Delegated-Turn Savings |
| :--- | :--- | :--- | :---: |
| **⏸️ Paused (`off`)** | `ligong off` | Crew off duty; 100% Brain-direct | — |
| **🧠 Brain-First (`heavy`)** | `ligong mode heavy` | Brain codes directly; Ligong handles huge logs & cross-repo audits | **~20–35%** |
| **⚖️ Balanced (`balanced` · default)** | `ligong mode balanced` | Brain plans, does small edits & strict review; heavy coding & audits on Ligong | **~40–55%** |
| **⚡ Worker-First (`eco`)** | `ligong mode eco` | Brain stays pure Architect (decisions, tight specs, diff audit); heavy I/O on Ligong | **~55–70%** |

> 💡 **Pro Quota Tip**: Once a chat grows past ~150k tokens—especially right before dispatching a >4-minute background job—run `/compact` (or start a fresh chat) so a 5-minute prefix-cache expiration doesn't re-bill your entire conversation history.

### 🎯 3-Level Surgical Mute (Single Chat / Directory / Global)

Need Ligong quiet in just **one** chat window without disturbing your other open sessions?

```bash
# ① Per-Chat Session Mute (just tell your AI "mute ligong in this chat"—auto-detects conversation ID!)
ligong session off                    # Mute ONLY this chat window; other windows keep delegating
ligong session on                     # Resume Ligong in this chat (--all clears every muted session)
ligong session status                 # Inspect current session state & muted list

# ② Per-Directory Routing (enforced across CLI, MCP, and hooks)
ligong rules add ~/personal disable   # Disable Ligong inside this directory
ligong rules add ~/side-proj codex    # Route this directory to codex backend by default
ligong rules list

# ③ Global Switch & Default Worker Model
ligong off / ligong on                # Pause / resume globally
ligong model Auto -e auto             # Switch default worker model & effort (--reset to restore)
```

---

<a id="usage"></a>
## 🧰 Foreman's Cheat Sheet

```bash
# Single jobs: isolated coding / Codex cross-review / sandboxed report / session follow-up
ligong run --cwd /repo --worktree-name fix-race --summary "Fix shutdown race" "Fix race and run pytest -q"
ligong run --backend codex --cwd /repo --read-only "Audit lock ordering and error paths"
ligong run --cwd /repo --read-only --output-dir /tmp/out 'Write audit to $LIGONG_OUTPUT_DIR/report.md'
ligong run --cwd <worktree_path> --no-worktree -r <session_id> "Fix the edge case from review"

# Parallel fan-out (unlimited concurrency by default; --concurrency N optional)
ligong batch --cwd /repo --tasks-file /tmp/tasks.json

# Detached long runs, live stream, turn-deduplicated stats & garbage collection
ligong start --cwd /repo --worktree-name big-refactor -f /tmp/spec.md
ligong watch                          # Tail live thinking & tool stream
ligong wait <task_id>                 # Wait for completion and emit JSON
ligong stop <task_id> [--force]       # Graceful stop (preserves partial edits in worktree)
ligong stats --days 7                 # 7-day turn-deduplicated savings, per-model & per-repo ledger
ligong gc [--days 14] [--apply]       # Reconcile zombie PIDs & prune old run logs (keeps stats ledger)
```

<details>
<summary>🔌 <b>MCP Server Setup (Cursor / Claude Desktop / Zed — 11 Tools)</b></summary>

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

Exposes 11 MCP tools: `dispatch_to_qoder`, `run_qoder_batch`, `start_qoder_task`, `get_qoder_task`, `wait_qoder_task`, `list_qoder_tasks`, `cancel_qoder_task`, `list_qoder_models`, `review_qoder_worktree`, `merge_qoder_worktree`, `cleanup_qoder_worktree`.

</details>

<details>
<summary>⚙️ <b>Environment Variables</b></summary>

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `QODER_DEFAULT_MODEL` / `QODER_DEFAULT_REASONING_EFFORT` | `Auto` / `auto` | Default Qoder model & reasoning effort |
| `LIGONG_DEFAULT_BACKEND` | `qoder` | Default backend (`qoder` / `codex`) |
| `LIGONG_IDLE_TIMEOUT` / `LIGONG_MAX_RUNTIME` | `300` / `3600` | Idle watchdog / max runtime (seconds, `0` = unlimited) |
| `LIGONG_MAX_TURNS` / `LIGONG_NO_EDIT_TURNS` | `240` / `160` | Hard turn ceiling / zero-edit stop-loss turns (`0` = off) |
| `LIGONG_DIFF_MODE` / `LIGONG_COMPACT_DIFF_CHARS` | `auto` / `8000` | Stdout diff detail (`auto`/`stat`/`compact`/`full`) & char cap |
| `LIGONG_MAX_RESULT_CHARS` | `16000` | Compact CLI stdout cap (`result.json` on disk keeps full text) |
| `LIGONG_DISABLE_HOOKS` / `LIGONG_QUIET` | `0` / `0` | Mute runtime hooks / silence live stderr stream |

</details>

<details>
<summary>🧪 <b>Local Tests & Model Arena</b></summary>

```bash
uv run python -m unittest discover -s tests -q
(cd vscode-ligong && npm test)
uv run python benchmarks/model_arena.py --models Auto Fast Sonus Qwen4-Max --concurrency 4
```

</details>

---

## 🤝 Contributing & License

Issues and PRs are welcome—see [CHANGELOG.md](CHANGELOG.md) and [CONTRIBUTING.md](CONTRIBUTING.md). Released under the [MIT License](LICENSE).
