<div align="center">

<img src="assets/logo.svg" alt="Ligong Logo" width="76" height="76" />

# ligong-qoder-mcp

[简体中文](README.md) | [English](README.en.md)

**让贵的主模型专心想清楚、看 Diff；把写代码、翻日志、跑测试的体力活交给本地力工。**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-2.x-6B4FBB?logo=anthropic&logoColor=white)](https://modelcontextprotocol.io/)
[![CI](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/qianxunslimg/ligong-qoder-mcp?color=10B981)](https://github.com/qianxunslimg/ligong-qoder-mcp/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981)](LICENSE)

[控制台](#console) • [工作原理](#how-it-works) • [快速开始](#quickstart) • [分工策略](#profiles) • [常用命令](#usage)

</div>

---

主力模型（Gemini / Claude / GPT）很聪明，但配额金贵、上下文一长就肉疼；本地又正好有高配额的 `qodercli`（或 `codex`）。**Ligong（力工）**把两者接成一条工程流水线：**主模型当架构师（定方案、写 Spec、审 Diff），本地力工进隔离环境并行施工**，干完只把干净的结果和增量 Diff 交回来。

<a id="console"></a>
## 控制台一眼看懂

零依赖 VS Code / Cursor / Windsurf 侧边栏，不弹终端窗口：切档位、盯实时进度、看报错、审 Diff、合并分支全在手边。

<table>
  <tr>
    <td align="center" width="50%">
      <img src="assets/console-overview.png" width="340" alt="Ligong Console 总览" />
      <br/><sub><b>总览</b>：3 档分工滑块、运行队列、待处理分支、7 日分担与最近记录</sub>
    </td>
    <td align="center" width="50%">
      <img src="assets/console-stream.png" width="340" alt="Ligong Console 实时事件流" />
      <br/><sub><b>实时事件流</b>：逐轮思考与工具调用、内联报错、按模型用量分布</sub>
    </td>
  </tr>
</table>

---

<a id="how-it-works"></a>
## 工作原理

```mermaid
flowchart LR
    U["👤 需求"] --> B["🧠 主模型 (Architect)<br/>规划 · Spec · 审 Diff"]
    B -->|"小改动 / 问答"| B
    B -->|"派活"| C{"⚡ ligong"}

    C -->|"单任务"| R["ligong run<br/>独立 Worktree / 只读沙箱"]
    C -->|"多模块 / 多仓"| BA["ligong batch<br/>默认不限并发"]

    R --> W["⚙️ Worker (qodercli / codex)"]
    BA --> W

    W -->|"全部结束 · 唤醒 1 次"| REV["🔍 主模型看增量 Diff"]
    REV -->|"通过"| M["🔀 ligong merge"]
    REV -->|"返工"| RES["🔄 ligong run -r session_id"]
    REV -->|"放弃"| CL["🧹 ligong clean --force"]
```

- **干净隔离 & 零多余提交**：写任务进独立 Git worktree（新建 worktree 自动继承主仓未提交改动，且不影响主仓暂存区）；`ligong merge` 默认直接落盘到主仓工作区（**0 条垃圾 commit**，显式传 `-m` 才提交）；零改动空 worktree 自动清理；只读审查进 Linux `bwrap` 沙箱。
- **不撑爆主脑**：续修只回传本轮增量 Diff；多路 `ligong batch` 终端默认仅吐 `git_diff_stat`（完整 Diff 落盘 `result.json`，按需 `ligong review` 展开），超长只读结果自动截断并保留全文。
- **不会跑飞**：内置活性看门狗、零改动防空转止损、最大步数上限与僵尸任务自愈（`ligong gc`）；失败原因直达终端与控制台。
- **零轮询并发**：`ligong batch` 共享同一仓库基线并一次性拉起所有独立任务，全部完结才唤醒主模型验收。

---

<a id="quickstart"></a>
## 快速开始

需要 Python `>= 3.10`、[`uv`](https://docs.astral.sh/uv/) 及已登录的 `qodercli`（或 `codex`）；`--read-only` 另需 Linux + `bwrap`（Windows 用户请用 **WSL2**，安装 `bubblewrap` 并将代码仓放在 WSL 原生目录 `~/` 下而非 `/mnt/c`）。

### 方式一：发给 AI 一键安装（推荐）

直接复制下面这句话发给你的 **Antigravity / Codex / Claude Code / Cursor**，让 AI 自动装好并验收：

```text
请参考 https://github.com/qianxunslimg/ligong-qoder-mcp 为我安装并配置 Ligong：
1. 克隆仓库（如 `~/ligong-qoder-mcp`），执行 `uv sync` 并将 `.venv/bin/ligong` 软链到 `~/.local/bin/ligong`（若无需 VS Code 控制台，也可用 `uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git`）。
2. 按我当前使用的主脑执行 `ligong setup antigravity` / `ligong setup codex` / `ligong setup claude`，并执行 `ligong setup vscode` 安装侧边栏控制台。
3. 运行 `ligong doctor` 验收并向我汇报结果。
```

### 方式二：手动 3 步安装

```bash
# 1. 克隆仓库并安装 CLI（如不需要 VS Code 控制台，可直接 uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git）
git clone https://github.com/qianxunslimg/ligong-qoder-mcp.git
cd ligong-qoder-mcp && uv sync
ln -sf "$PWD/.venv/bin/ligong" ~/.local/bin/ligong
ligong doctor

# 2. 接入你的主脑与编辑器（任选，仅更新标记块，不碰原有配置）
ligong setup antigravity      # Gemini / Antigravity（规则 + Skill + Hook）
ligong setup codex            # Codex（加 --with-mcp 可同步配 MCP）
ligong setup claude           # Claude Code
ligong setup vscode           # 打包并安装 VS Code / Cursor 侧边栏控制台（开发用 --dev 软链）

# 3. 派第一单并验收落地
ligong run --cwd /path/to/repo --worktree-name feat-auth --summary "实现 JWT 校验并补单测" \
  "在 src/auth.py 实现 JWT 校验并补齐单测，运行 pytest -q"
ligong merge <task_id>        # 满意：把改动落盘到主仓工作区（0 commit，加 -m 才提交）并清理 worktree
ligong clean <task_id> --force  # 放弃：删掉 worktree 与临时分支
```

---

<a id="profiles"></a>
## 分工策略与目录分流

按主模型额度随时切换档位（CLI 或侧边栏滑块一键同步所有主脑）：

| 档位 | 命令 | 分工方式 | 编码任务参考省额 |
| :--- | :--- | :--- | :---: |
| **已暂停** | `ligong off` | 100% 主模型直做，关闭自动委派 | — |
| **主模型优先 (`heavy`)** | `ligong mode heavy` | 日常开发由主模型直做，大日志与跨仓审计交 Ligong | **~30–45%** |
| **均衡协作 (`balanced` · 默认)** | `ligong mode balanced` | 主模型定方案、做小改与验收，重开发与审计交 Ligong | **~50–65%** |
| **力工优先 (`eco`)** | `ligong mode eco` | 主模型只管决策、写 Spec、基于结果成稿与验收，重读写全交 Ligong | **~65–80%** |

> 配合在里程碑处执行 `/compact` 保持主脑上下文精简，省额效果最好；几行小改动直接让主模型做更快。

```bash
ligong off / ligong on                # 暂停 / 恢复自动委派
ligong model Auto -e auto             # 切换默认模型与推理深度（--reset 恢复默认）

# 按目录自动路由（公私项目隔离，CLI / MCP / Hook 统一生效）
ligong rules add ~/personal disable   # 该目录关闭自动委派
ligong rules add ~/side-proj codex    # 该目录默认改走 codex 后端
ligong rules list
```

---

<a id="usage"></a>
## 常用命令

```bash
# 单任务：隔离写代码 / Codex 交叉审查 / 只读沙箱 / 原会话续修
ligong run --cwd /repo --worktree-name fix-bug "修复边界条件并跑单测"
ligong run --backend codex --cwd /repo --read-only "审查并发竞态问题"
ligong run --cwd /repo --read-only --output-dir /tmp/out '生成报告到 $LIGONG_OUTPUT_DIR/report.md'
ligong run --cwd <worktree_path> --no-worktree -r <session_id> "按 Review 意见补修"

# 并发批处理（默认不限并发，--concurrency N 可选限流）
ligong batch --cwd /repo --tasks-file /tmp/tasks.json

# 超长后台任务、实时围观、统计与清理
ligong start --cwd /repo --worktree-name big-task -f /tmp/spec.md
ligong watch                          # 实时查看思考与工具流
ligong wait <task_id>                 # 等待完成并输出 JSON
ligong stop <task_id> [--force]       # 优雅停止任务
ligong review <task_id>               # 本地刷新并查看完整 Diff 快照
ligong stats --days 7                 # 查看 7 日省额、按模型与按仓库统计
ligong gc [--days 14] [--apply]       # 自愈僵尸任务并清理超期运行日志（保留统计账本）
```

<details>
<summary>🔌 MCP Server 配置（Cursor / Claude Desktop / Zed）</summary>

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

暴露 11 个工具：`dispatch_to_qoder`、`run_qoder_batch`、`start_qoder_task`、`get_qoder_task`、`wait_qoder_task`、`list_qoder_tasks`、`cancel_qoder_task`、`list_qoder_models`、`review_qoder_worktree`、`merge_qoder_worktree`、`cleanup_qoder_worktree`。

</details>

<details>
<summary>⚙️ 常用环境变量</summary>

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `QODER_DEFAULT_MODEL` / `QODER_DEFAULT_REASONING_EFFORT` | `Auto` / `auto` | 默认 Qoder 模型与推理深度 |
| `LIGONG_DEFAULT_BACKEND` | `qoder` | 默认后端（`qoder` / `codex`） |
| `LIGONG_IDLE_TIMEOUT` / `LIGONG_MAX_RUNTIME` | `300` / `3600` | 活性看门狗 / 总时长上限（秒，`0` 不限） |
| `LIGONG_MAX_TURNS` / `LIGONG_NO_EDIT_TURNS` | `240` / `160` | 最大步数 / 写任务零改动止损步数（`0` 关闭） |
| `LIGONG_MAX_RESULT_CHARS` | `16000` | CLI 精简输出截断上限（不影响磁盘 `result.json`） |
| `LIGONG_DIFF_MODE` / `LIGONG_COMPACT_DIFF_CHARS` | `auto` / `8000` | 终端 Diff 详细度（`auto`/`stat`/`compact`/`full`）与截断上限 |
| `LIGONG_DISABLE_HOOKS` / `LIGONG_QUIET` | `0` / `0` | 临时停用 Hook / 关闭 stderr 实时进度 |

</details>

<details>
<summary>🧪 本地测试与模型横评</summary>

```bash
uv run python -m unittest discover -s tests -q
(cd vscode-ligong && npm test)
uv run python benchmarks/model_arena.py --models Auto Fast Qwen4-Max --concurrency 4
```

</details>
