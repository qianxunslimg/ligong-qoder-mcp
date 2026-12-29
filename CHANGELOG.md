# Changelog

All notable changes to `ligong-qoder-mcp` are documented in this file.

## [0.3.0] - 2026-12-29

### Added
- **Zero-commit `ligong merge` & `(H, B, S)` dirty working-tree inheritance**:
  - `ligong merge <task_id>` now lands worktree changes directly into the target working tree with **0 automatic commits** and zero tool branding in git history (pass `-m "<message>"` only when you intentionally want a single clean commit).
  - Newly created worktrees automatically inherit uncommitted working-tree changes from the main repo via an ephemeral synthetic baseline commit (`S`), keeping the main repo commit-free while worker `git status`/`git diff` stays clean and shows only the current task's incremental diff (`B..C`).
  - Batch runs share one immutable `(H, B, S, target)` baseline per repository and prepare shards in parallel across both CLI and MCP.
- **Per-conversation mute (`ligong session`) & directory-level routing (`ligong rules`)**:
  - Added `ligong session [status|off|on|list] [--id ID] [--all]` to mute or resume Ligong in a single chat session (auto-detecting `ANTIGRAVITY_CONVERSATION_ID` / `CLAUDE_SESSION_ID` / `CODEX_THREAD_ID`) across `PreInvocation`, `PreToolUse`, and CLI/MCP execution without affecting other open windows.
  - Added `ligong rules add/list/remove` (`disable` / `codex` / `qoder`) enforced across all 3 layers (hooks, CLI, and MCP).
  - Added strict Brain acceptance-review gate in generated orchestration rules so truncated/`stat`-only batch diffs are audited via `ligong review` before completion.
- **Turn-deduplicated saving telemetry & upgraded VS Code Console**:
  - Interactive 7-day saving `%` bar chart with clickable per-day detail strip, `[按日 | 按模型]` telemetry breakdown across `7天 / 30天 / 全部`, legacy `result.json` saving backfill, and `turn_anchor` deduplication + batch Brain-cost reconciliation (`record_batch_offload`).
  - Full recent-runs browser (`加载更多` / `查看全部` / `收起`, `[全部 | 异常]` filter, collapsible `🔍` search) decoupled from pending-worktree scanning, colored Chinese status pills (`步数触顶` / `无改动止损` / `空闲超时` / `已中断`), inline event stream accordion, zero-terminal Diff preview, and modal-guarded 「全部清理」.
  - Remote-WSL / Remote-SSH workspace extension support (`extensionKind: ["workspace"]`, WSL `remote-cli` discovery, and `~/.local/bin` PATH enrichment).
- **Smart stdout diff budgeting (`--diff-mode`) & `ligong gc`**:
  - Added `--diff-mode {auto,stat,compact,full}`: single tasks default to bounded compact diffs (8k chars) and `ligong batch` defaults to `stat`-only stdout while preserving full diffs on disk.
  - Added conservative empty-worktree auto-cleanup on completion and `ligong gc [--days 14] [--apply]` for zombie PID self-healing and old log expiration.

### Fixed
- Prevented cross-turn Brain token pollution in `read_antigravity_turn_info` when unrelated later user turns occur during long background runs.
- Fixed racy-git temp index timestamp preservation (`shutil.copy2`) in `git_ops.snapshot()`, hardened `git diff` / `git apply` against custom git configs, submodules, and concurrent `_repo_lock`, sandboxed `qodercli` probing under `bwrap`, and surfaced `qodercli` `errors[]` / `stderr` inline.

## [0.2.0] - 2026-12-25

- Initial public release with `ligong` CLI, 11-tool MCP server, 4 delegation profiles (`off`/`heavy`/`balanced`/`eco`), Linux `bwrap` read-only sandbox, anti-spin & idle watchdogs, `qodercli` + `codex` backends, and bundled zero-dependency VS Code console extension.
