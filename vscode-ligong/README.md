# Ligong — VS Code / Cursor / Windsurf Console

[![Ligong Console overview](../assets/console-overview.png)](../assets/console-stream.png)

Zero-dependency status bar item and sidebar console for [`ligong-qoder-mcp`](https://github.com/qianxunslimg/ligong-qoder-mcp) (v0.2.0+). Literally zero runtime dependencies: one small webview, plain JavaScript, no bundler.

## Features

- **Native Codicon status bar**:
  - `$(zap) Ligong · <模式>` (`主模型优先` / `均衡协作` / `力工优先`) when idle — compact footprint with active mode always visible; enable `ligong.showTodaySavingsInStatusBar` to also display today's estimated savings
  - Active indicator with live task count, turns, and profile tone — flicker-free polling (idle 2.8s, active 1.2s) plus filesystem watchers
  - `OFF` state when paused (`ligong off`, Brain-direct mode)
  - Hover card offers profile links, ON/OFF toggle, active jobs with direct stream/trace/stop actions, and pending worktrees
- **Sidebar console**:
  - **Header & global switch**: shows `Ligong` · active model/effort + `已开启` / `已暂停` pill; one click toggles auto-delegation with instant state sync.
  - **Three-tier delegation policy slider**: `主模型优先 | 均衡协作 | 力工优先` (`heavy | balanced | eco`) with a live balance track and reference savings badge (`委派省 ~20–35%` / `~40–55%` / `~55–70%`). Switching updates the global state and syncs installed Brain rules, skills, and hooks.
  - **Inline live event stream**: clicking any active card or recent run expands its `events.jsonl` stream inline right beneath that row — per-turn thinking, tool chips (`Read(...)`, `Edit(...)`, `Bash(...)`), failure details, and graceful stop.
  - **Clean slug titles & hover summary**: tasks display concise English slug labels with full Chinese/English summary details on hover.
  - **Deduplicated pending worktrees**: jobs sharing one worktree collapse into a single card labeled `· N 单共用`; cards auto-hide while active. Each card offers one-click **Diff / 合并 / 清理**, plus a guarded **全部清理** action when 2+ pending branches are visible.
  - **Turn-deduplicated daily `%` telemetry & full history browser**: today / 7-day / 30-day / all-time KPIs, interactive 7-day saving `%` bar chart with clickable day details, `[按日 | 按模型]` breakdown, full recent-runs pagination (`加载更多` / `查看全部`) with `[全部 | 异常]` filter & search, colored Chinese status pills (`步数触顶` / `无改动止损` / `空闲超时`), and Remote-WSL workspace support.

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
