<div align="center">

<img src="assets/logo.svg" alt="Ligong Logo" width="76" height="76" />

# Ligong · 力工 (`ligong-qoder-mcp`)

[简体中文](README.md) | [English](README.en.md)

**🧠 让身娇肉贵的主模型坐办公室动嘴（想方案、审 Diff）；**<br/>
**⚡ 让体力无限的本地力工进隔离工地抡大锤（写代码、翻日志、跑单测）。**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-2.x-6B4FBB?logo=anthropic&logoColor=white)](https://modelcontextprotocol.io/)
[![CI](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/qianxunslimg/ligong-qoder-mcp/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/qianxunslimg/ligong-qoder-mcp?color=10B981)](https://github.com/qianxunslimg/ligong-qoder-mcp/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981)](LICENSE)

[🤔 痛点与疗效](#why) • [🎛️ 侧边栏监工台](#console) • [⚙️ 施工流水线](#how-it-works) • [🚀 30 秒招工](#quickstart) • [🎚️ 档位与三级静音](#profiles) • [🧰 包工头招式](#usage)

</div>

---

<a id="why"></a>
## 🤔 为什么需要「力工」？

用 Claude / Gemini / GPT 刷大工程，就像**高薪聘请首席架构师亲自下工地和水泥**——翻二十个文件、改几百行代码、跑三轮报错修复，活还没干完，5 小时 Pro 额度条已经红温报警；去倒杯水超过 5 分钟，300k 上下文缓存一过期更是原地破产。

而你电脑里明明躺着额度管够的 `qodercli`（或 `codex`）。**Ligong（力工）**干的事很简单：**让贵的主脑专心当包工头，把脏活累活拆包派给本地力工并行施工。**

| 场景 | 😭 主模型独自搬砖 | 😎 主脑当包工头 + Ligong 抡锤 |
| :--- | :--- | :--- |
| **💰 额度消耗** | 海量源码、万行日志、报错堆栈全往主脑上下文里硬塞 | 主脑只发 Spec、只审增量 Diff，委派轮次实测省 **~55–70%** |
| **⚡ 推进速度** | 单线程排队，一个模块接一个模块慢慢磨 | `ligong batch` **多路并发齐开**，全部完工只唤醒主脑 1 次 |
| **🧹 Git 洁癖** | 乱切分支、往提交历史里塞一堆 AI 味脏 commit | 独立 Worktree 隔离施工（自动继承未提交修改），`ligong merge` **默认 0 commit 无痕落盘** |
| **🛡️ 翻车保护** | 遇到死循环默默空转，等你发现时额度已烧穿 | 活性看门狗 + 零改动止损 + 步数封顶 + `ligong gc` 僵尸自愈 |

---

<a id="console"></a>
## 🎛️ 侧边栏监工台：盯盘不弹窗

零依赖 VS Code / Cursor / Windsurf 原生侧边栏（纯 JS，**0 终端弹窗打扰**），切档位、看每天省了多少百分比、查异常、审 Diff、合分支全在手边：

<table>
  <tr>
    <td align="center" width="50%">
      <img src="assets/console-overview.png" width="350" alt="Ligong Console 总览" />
      <br/><sub><b>📊 总览与每日省额账本</b>：3 档滑块、实时队列、7 日省额百分比柱图（点选看单日明细）、全量历史翻页与 <code>[全部 | 异常]</code> 搜索筛选</sub>
    </td>
    <td align="center" width="50%">
      <img src="assets/console-stream.png" width="350" alt="Ligong Console 实时事件流" />
      <br/><sub><b>🔍 内联事件流与双维统计</b>：原位展开思考/工具流、中文异常胶囊（<code>无改动止损</code> / <code>空闲超时</code> / <code>步数触顶</code>）、<code>[按日 | 按模型]</code> 明细</sub>
    </td>
  </tr>
</table>

---

<a id="how-it-works"></a>
## ⚙️ 施工流水线与硬核细节

```mermaid
flowchart LR
    U["👤 你的需求"] --> B["🧠 主模型 (包工头)<br/>定方案 · 写 Spec · 严审 Diff"]
    B -->|"小改两行 / 纯问答"| B
    B -->|"重活派单"| C{"⚡ ligong"}

    C -->|"单兵作战"| R["ligong run<br/>独立 Worktree / 只读沙箱"]
    C -->|"多仓 / 多模块"| BA["ligong batch<br/>默认不限并发"]

    R --> W["🛠️ Worker (qodercli / codex)"]
    BA --> W

    W -->|"全部完工 · 唤醒 1 次"| REV["🔍 主脑实查核心 Diff"]
    REV -->|"验收通过"| M["🔀 ligong merge (0 commit)"]
    REV -->|"打回返工"| RES["🔄 ligong run -r session_id"]
    REV -->|"不要了"| CL["🧹 ligong clean --force"]
```

- 🪪 **零留痕合并 & 脏工作区无感继承**：新建 Worktree 自动继承主仓未提交的本地修改（不动主仓 `git status`）；`ligong merge` 默认直接落盘到主仓工作区（**0 条垃圾 commit**，显式传 `-m` 才提交），空改动分支完工即自动扫地出门；只读任务关进 Linux `bwrap` 沙箱，绝不乱改文件。
- 🪶 **给主脑严格控糖 (`--diff-mode`)**：同会话续修只吐本轮增量 Diff；多路 `ligong batch` 终端默认只回传 `git_diff_stat` 摘要（完整代码落盘 `result.json`，主脑验收时按需 `ligong review` 抽检核心代码块），既防盲签又不撑爆上下文。
- 🛡️ **防摸鱼 & 防暴走看门狗**：内置 300s 无响应断路器、写任务零改动防空转止损、240 步硬封顶；进程意外挂掉自动标为 `已中断` 并由 `ligong gc` 一键打扫。
- 🪟 **Linux / macOS & Windows WSL2 通吃**：扩展声明 `workspace` 远端驻留模式，在 Windows **Remote-WSL / Remote-SSH** 下直接读写远端力工状态，不迷路。

---

<a id="quickstart"></a>
## 🚀 30 秒招工上岗

需要 Python `>= 3.10`、[`uv`](https://docs.astral.sh/uv/) 及已登录的 `qodercli`（或 `codex`）。`--read-only` 沙箱另需 Linux + `bwrap`（Windows 用户请走 **WSL2**，`sudo apt install bubblewrap`，并把代码仓放在 WSL 原生 `~/` 下而非 `/mnt/c`）。

### ✨ 方式一：当甩手掌柜，丢给 AI 自动装好（推荐）

复制下面这段话发给你的 **Antigravity / Codex / Claude Code / Cursor**，喝口水等它验收完汇报：

```text
请参考 https://github.com/qianxunslimg/ligong-qoder-mcp 为我安装并配置 Ligong：
1. 克隆仓库（如 `~/ligong-qoder-mcp`），执行 `uv sync` 并将 `.venv/bin/ligong` 软链到 `~/.local/bin/ligong`（若无需 VS Code 侧边栏，也可直接 `uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git`）。
2. 按我当前使用的主脑执行 `ligong setup antigravity` / `ligong setup codex` / `ligong setup claude`，并执行 `ligong setup vscode` 安装侧边栏控制台。
3. 运行 `ligong doctor` 体检并向我汇报结果。
```

### 🔧 方式二：手动 3 步上工

```bash
# 1. 克隆安装 CLI 并体检
git clone https://github.com/qianxunslimg/ligong-qoder-mcp.git
cd ligong-qoder-mcp && uv sync
ln -sf "$PWD/.venv/bin/ligong" ~/.local/bin/ligong
ligong doctor

# 2. 接入你的主脑与编辑器（仅更新受控标记块，绝不覆盖你的个人配置）
ligong setup antigravity      # Gemini / Antigravity（规则 + Skill + Hook）
ligong setup codex            # Codex（加 --with-mcp 可同步注册 MCP）
ligong setup claude           # Claude Code
ligong setup vscode           # 安装 VS Code / Cursor / Windsurf 侧边栏（开发用 --dev）

# 3. 派第一单并无痕验收落地
ligong run --cwd /path/to/repo --worktree-name feat-auth --summary "实现 JWT 校验并补单测" \
  "在 src/auth.py 实现 JWT 校验并补齐单测，运行 pytest -q"
ligong review <task_id>       # 复核完整增量 Diff
ligong merge <task_id>        # 满意：0 commit 无痕落盘到主仓工作区并清理临时分支
ligong clean <task_id> --force  # 放弃：直接销毁 worktree 与临时分支
```

---

<a id="profiles"></a>
## 🎚️ 分工档位 & 三级精准静音

额度富裕还是捉襟见肘？侧边栏滑块或一行命令随时切档，所有已接入的主脑实时同步：

| 档位 | 命令 | 包工头 vs 力工怎么分工 | 委派轮次参考省额 |
| :--- | :--- | :--- | :---: |
| **⏸️ 已暂停 (`off`)** | `ligong off` | 力工放假，100% 主模型亲自操刀 | — |
| **🧠 主模型优先 (`heavy`)** | `ligong mode heavy` | 主脑日常亲自写代码，只把巨型日志和跨仓普查丢给力工 | **~20–35%** |
| **⚖️ 均衡协作 (`balanced` · 默认)** | `ligong mode balanced` | 主脑定方案、顺手改小活与严审验收；重开发与大审计归力工 | **~40–55%** |
| **⚡ 力工优先 (`eco`)** | `ligong mode eco` | 主脑纯当甲方（决策、写精准 Spec、审核心 Diff），重读写全归力工 | **~55–70%** |

> 💡 **真·省额秘诀**：会话聊到 >150k 上下文、尤其准备派耗时 >4 分钟的大单前，顺手敲一次 `/compact`（或新开窗口），能避开主模型 5 分钟前缀缓存过期引发的全量重读刺客；改一两行小字直接让主脑改最快。

### 🎯 三级静音与分流（全局 / 单会话 / 按目录）

不想一刀切？支持从「单个聊天窗口」到「特定目录」再到「全局」三级精准控制：

```bash
# ① 单会话静音（最实用！直接对 AI 说“这个会话不用 ligong”，仅当前聊天窗口切回主脑直连，其他窗口照常搬砖）
ligong session off                    # 静音当前聊天窗口（自动识别会话 ID，无需手填）
ligong session on                     # 当前聊天窗口恢复使用 Ligong（加 --all 清空所有静音会话）
ligong session status                 # 查看当前会话状态与已静音列表

# ② 按目录自动路由（公私项目隔离，CLI / MCP / Hook 三层统一生效）
ligong rules add ~/personal disable   # 该目录下彻底禁用 Ligong
ligong rules add ~/side-proj codex    # 该目录默认改派给 codex 后端
ligong rules list

# ③ 全局开关与默认力工模型
ligong off / ligong on                # 全局暂停 / 恢复自动委派
ligong model Auto -e auto             # 切换默认模型与推理深度（--reset 恢复出厂设置）
```

---

<a id="usage"></a>
## 🧰 包工头常用招式

```bash
# 单任务：隔离写代码 / Codex 交叉挑刺 / 只读沙箱写报告 / 原会话打回重修
ligong run --cwd /repo --worktree-name fix-race --summary "修复停机竞态" "修复退出竞态并跑通单测"
ligong run --backend codex --cwd /repo --read-only "重点审查并发锁与异常分支"
ligong run --cwd /repo --read-only --output-dir /tmp/out '把排查报告写到 $LIGONG_OUTPUT_DIR/report.md'
ligong run --cwd <worktree_path> --no-worktree -r <session_id> "按刚才的 Review 意见把边界补上"

# 多路并发轰炸（默认不限并发，--concurrency N 可选限流）
ligong batch --cwd /repo --tasks-file /tmp/tasks.json

# 超长后台大单、实时围观、算账与大扫除
ligong start --cwd /repo --worktree-name big-refactor -f /tmp/spec.md
ligong watch                          # 终端实时围观思考与工具流
ligong wait <task_id>                 # 阻塞等待完工并吐出 JSON
ligong stop <task_id> [--force]       # 优雅叫停（保留已改半成品代码防丢）
ligong stats --days 7                 # 查看 7 日按轮去重省额、按模型与按仓账单
ligong gc [--days 14] [--apply]       # 自愈僵尸任务并清理过期运行日志（永久保留统计账本）
```

<details>
<summary>🔌 <b>MCP Server 配置（Cursor / Claude Desktop / Zed 等 11 个标准工具）</b></summary>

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

暴露 11 个 MCP 工具：`dispatch_to_qoder`、`run_qoder_batch`、`start_qoder_task`、`get_qoder_task`、`wait_qoder_task`、`list_qoder_tasks`、`cancel_qoder_task`、`list_qoder_models`、`review_qoder_worktree`、`merge_qoder_worktree`、`cleanup_qoder_worktree`。

</details>

<details>
<summary>⚙️ <b>环境变量调优表</b></summary>

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `QODER_DEFAULT_MODEL` / `QODER_DEFAULT_REASONING_EFFORT` | `Auto` / `auto` | 默认 Qoder 模型与推理深度 |
| `LIGONG_DEFAULT_BACKEND` | `qoder` | 默认后端（`qoder` / `codex`） |
| `LIGONG_IDLE_TIMEOUT` / `LIGONG_MAX_RUNTIME` | `300` / `3600` | 无输出看门狗 / 单任务总时长上限（秒，`0` 不限） |
| `LIGONG_MAX_TURNS` / `LIGONG_NO_EDIT_TURNS` | `240` / `160` | 最大步数封顶 / 写任务零改动止损步数（`0` 关闭） |
| `LIGONG_DIFF_MODE` / `LIGONG_COMPACT_DIFF_CHARS` | `auto` / `8000` | 终端 Diff 详细度（`auto`/`stat`/`compact`/`full`）与截断上限 |
| `LIGONG_MAX_RESULT_CHARS` | `16000` | CLI 只读文本精简上限（磁盘 `result.json` 始终保留全文） |
| `LIGONG_DISABLE_HOOKS` / `LIGONG_QUIET` | `0` / `0` | 临时停用 Hook / 关闭 stderr 实时进度流 |

</details>

<details>
<summary>🧪 <b>本地测试与模型擂台赛 (Model Arena)</b></summary>

```bash
uv run python -m unittest discover -s tests -q
(cd vscode-ligong && npm test)
uv run python benchmarks/model_arena.py --models Auto Fast Sonus Qwen4-Max --concurrency 4
```

</details>

---

## 🤝 共建与开源协议

欢迎提 [Issue](https://github.com/qianxunslimg/ligong-qoder-mcp/issues) 与 [Pull Request](https://github.com/qianxunslimg/ligong-qoder-mcp/pulls)！详见 [版本变更日志 (CHANGELOG.md)](CHANGELOG.md) 与 [贡献指南 (CONTRIBUTING.md)](CONTRIBUTING.md)。本项目基于 [MIT License](LICENSE) 开源。
