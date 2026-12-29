# Ligong — VS Code / Cursor / Windsurf Console

[![Ligong Console overview](../assets/console-overview.png)](../assets/console-stream.png)

Zero-dependency status bar item and sidebar console for [`ligong-qoder-mcp`](https://github.com/qianxunslimg/ligong-qoder-mcp) (v0.2.0+). Literally zero runtime dependencies: one small webview, plain JavaScript, no bundler.

## Features

- **Native Codicon status bar**:
  - `$(zap) Ligong` / today's offloaded tokens — auto-delegation ON
  - Active indicator with live task count, turns, and profile tone — flicker-free polling (idle 2.8s, active 1.2s) plus filesystem watchers
  - `OFF` state when paused (`ligong off`, Brain-direct mode)
  - Hover card offers profile links, ON/OFF toggle, active jobs with direct stream/trace/stop actions, and pending worktrees
- **Sidebar console**:
  - **Header & global switch**: shows `Ligong` · active model/effort + `已开启` / `已暂停` pill; one click toggles auto-delegation with instant state sync.
  - **Three-tier delegation policy slider**: `主模型优先 | 均衡协作 | 力工优先` (`heavy | balanced | eco`) with a live balance track and reference savings badge (`编码省 ~30–45%` / `~50–65%` / `~65–80%`). Switching updates the global state and syncs installed Brain rules, skills, and hooks.
  - **Inline live event stream**: clicking any active card or recent run expands its `events.jsonl` stream inline right beneath that row — per-turn thinking, tool chips (`Read(...)`, `Edit(...)`, `Bash(...)`), failure details, and graceful stop.
  - **Clean slug titles & hover summary**: tasks display concise English slug labels with full Chinese/English summary details on hover.
  - **Deduplicated pending worktrees**: jobs sharing one worktree collapse into a single card labeled `· N 单共用`; cards auto-hide while active. Each card offers one-click **Diff / 合并 / 清理**, plus a guarded **全部清理** action when 2+ pending branches are visible.
  - **Settings & diagnostics drawer**: quiet gear button in the header opens CLI/brain status, **一键配置主脑**, **环境自检** (`ligong doctor`), default model switcher, and repo docs—collapsed by default so the main console stays uncluttered.
  - **Per-model telemetry & fast incremental reads**: today / 7-day / 30-day / all-time KPIs, 7-day bar chart, per-model breakdown, and mtime-cached directory/ledger reads.

## Install

```bash
ligong setup vscode
```

This packages the bundled `vscode-ligong` VSIX and installs it into detected `code`, `cursor`, `windsurf`, and `codium` editors. Reload the window after installation.

Requires the `ligong` CLI on your `PATH` (or configure `ligong.binaryPath`). The console reads the same local state as the CLI:

- State: `$XDG_CONFIG_HOME/ligong/state.json` (or `LIGONG_STATE_FILE`)
- Runs / live events: `~/.cache/ligong/runs` (or `LIGONG_RUNS_DIR`)
- Stats ledger: `~/.cache/ligong/stats.jsonl` (or `LIGONG_STATS_FILE`)

## Settings & commands

| Setting | Default | Purpose |
| :--- | :--- | :--- |
| `ligong.binaryPath` | `ligong` | Path to the `ligong` CLI binary |
| `ligong.showTodaySavingsInStatusBar` | `true` | Show today's offloaded token estimate next to the status bar title |

All commands live under the **Ligong** category: Open Console, Switch Default Worker Model & Effort, Quick Menu, Toggle Auto-Delegation, Switch Delegation Profile, Enable / Pause Auto-Delegation, Inspect Live Stream, Open Task Progress Trace, Merge / Clean Task Worktree, Gracefully Stop Worker, and Show Per-Model Telemetry.

## Development

```bash
cd vscode-ligong
npm test            # Node built-in tests (snapshot, worktree dedupe, console HTML)
npm run package     # Build ligong-statusbar-<version>.vsix
```
