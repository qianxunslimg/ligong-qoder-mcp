# Changelog

All notable changes to `ligong-qoder-mcp` are documented in this file.

## [Unreleased]

### Added
- **Zero-commit `ligong merge` & `(H, B, S)` dirty working-tree inheritance**:
  - `ligong merge <task_id>` now lands worktree changes directly into the target working tree with **0 automatic commits** and zero tool branding in git history (pass `-m "<message>"` only when you intentionally want a single clean commit).
  - Newly created worktrees automatically inherit uncommitted working-tree changes from the main repo via an ephemeral synthetic baseline commit (`S`), keeping the main repo commit-free while worker `git status`/`git diff` stays clean and shows only the current task's incremental diff (`B..C`).
  - Batch runs share one immutable `(H, B, S, target)` baseline per repository and prepare shards in parallel across both CLI and MCP.
- **Smart stdout diff budgeting (`--diff-mode`)**:
  - Added `--diff-mode {auto,stat,compact,full}` (and `LIGONG_DIFF_MODE` / `LIGONG_COMPACT_DIFF_CHARS`): single tasks default to bounded compact diffs (8k chars) and multi-item `ligong batch` defaults to `stat`-only stdout while preserving full diffs in `result.json` and `ligong review <task_id>`.
- **Conservative empty-worktree auto-cleanup & zombie self-healing (`ligong gc`)**:
  - Newly created, completed worktrees with zero net changes and clean index/working tree auto-clean upon completion; remaining pending worktrees emit concise `next_action` / batch `cleanup_hint` reminders.
  - Added `ligong gc [--days 14] [--apply]` to reconcile zombie `running` jobs whose PIDs died and prune expired run logs while preserving `stats.jsonl` and live worktrees.
- **Directory-level routing (`ligong rules`)**:
  - Added `ligong rules add/list/remove` (`disable` / `codex` / `qoder`) unified across CLI, MCP, and Antigravity hooks.
- **VS Code Console UX & Marketplace readiness**:
  - Inline event stream accordion directly beneath clicked active/recent cards, English slug titles with Chinese hover summaries (`--name` / `--summary`), zero-terminal Diff preview (`ligong.openDiff`), modal-guarded 「全部清理」 action, mtime-cached directory & stats reads, first-run AI one-prompt installer banner, and one-click 「一键配置」 / 「环境自检」 buttons.
  - Added Marketplace metadata (`homepage`, `bugs`, `galleryBanner`, `qna`) and optional VS Code Marketplace / Open VSX publish steps in `.github/workflows/release.yml`.

### Fixed
- Hardened `git diff` / `git apply` against `diff.noprefix=true`, external diff tools, `user.useConfigOnly=true`, dirty submodules / gitlinks, hidden index flags (`assume-unchanged` / `skip-worktree`), and cross-process concurrent landing via nonblocking `_repo_lock`.
- Captured `qodercli` JSON `errors[]`, `raw_stdout_tail`, and `stderr` with inline display in the VS Code console.
- Sandboxed `qodercli` version probing under `bwrap` and fixed Linux orphan process cleanup via `PR_SET_PDEATHSIG`.

## [0.2.0] - 2026-12-25

- Initial public release with `ligong` CLI, 11-tool MCP server, 4 delegation profiles (`off`/`heavy`/`balanced`/`eco`), Linux `bwrap` read-only sandbox, anti-spin & idle watchdogs, `qodercli` + `codex` backends, and bundled zero-dependency VS Code console extension.
