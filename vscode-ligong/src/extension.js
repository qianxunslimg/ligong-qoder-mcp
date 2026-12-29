"use strict";

const vscode = require("vscode");
const cp = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");
const {
  DELEGATION_PROFILES,
  EFFORT_OPTIONS,
  computeTooltipSignature,
  detectConfiguredBrains,
  formatDurationShort,
  formatStatusBarPresentation,
  formatTokenShort,
  readSnapshot,
  requestGracefulStop,
  resolvePaths,
  saveModelsCache,
  writeWorkerPreferences,
} = require("./state");
const { buildStudioHtml } = require("./studioHtml");

const POLL_IDLE_MS = 2800;
const POLL_ACTIVE_MS = 1200;
const WATCH_DEBOUNCE_MS = 300;
const AI_INSTALL_PROMPT = [
  "请参考 GitHub 仓库 https://github.com/qianxunslimg/ligong-qoder-mcp 为我安装并配置 Ligong：",
  "1. 克隆仓库（如 `~/ligong-qoder-mcp`），执行 `uv sync` 并软链 `.venv/bin/ligong` 到 `~/.local/bin/ligong`（若仅需 CLI 也可用 `uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git`）。",
  "2. 按我当前使用的主脑执行对应的 `ligong setup antigravity` / `ligong setup codex` / `ligong setup claude`，并执行 `ligong setup vscode` 安装控制台插件。",
  "3. 执行 `ligong doctor` 验收并向我汇报结果。",
].join("\n");
const CLI_INSTALL_CMD = "uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git && ligong doctor";

function resolveLigongBin() {
  const configured = vscode.workspace
    .getConfiguration("ligong")
    .get("binaryPath", "ligong")
    .trim();
  if (configured && configured !== "ligong") {
    return configured.startsWith("~/")
      ? path.join(os.homedir(), configured.slice(2))
      : configured;
  }
  const localBin = path.join(os.homedir(), ".local", "bin", "ligong");
  if (fs.existsSync(localBin)) return localBin;
  return "ligong";
}

function runLigongCli(args) {
  const bin = resolveLigongBin();
  return new Promise((resolve, reject) => {
    cp.execFile(bin, args, { timeout: 20000, maxBuffer: 2 * 1024 * 1024 }, (err, stdout, stderr) => {
      let parsed = null;
      try {
        parsed = stdout && stdout.trim() ? JSON.parse(stdout) : null;
      } catch {
        parsed = null;
      }
      if (err) {
        const msg = (parsed && parsed.error) || (stderr && stderr.trim()) || err.message;
        reject(new Error(msg));
        return;
      }
      resolve({ stdout, parsed });
    });
  });
}

function escapeMd(text) {
  return String(text || "")
    .replace(/\\/g, "\\\\")
    .replace(/\|/g, "\\|")
    .replace(/\[/g, "\\[")
    .replace(/\]/g, "\\]")
    .replace(/`/g, "'");
}

function cmdUri(command, argObj) {
  if (argObj === undefined) return `command:${command}`;
  return `command:${command}?${encodeURIComponent(JSON.stringify([argObj]))}`;
}

// Clean Codicon hover card — zero emojis, zero chunibyo copy, zero flicker
const PROFILE_LABELS = {
  off: "已暂停 (主模型直连)",
  heavy: "主模型优先",
  balanced: "均衡协作",
  eco: "力工优先",
};

function buildHoverMarkdown(snapshot) {
  const md = new vscode.MarkdownString("", true);
  md.isTrusted = true;
  md.supportThemeIcons = true;

  const effProfile = snapshot.effectiveProfile || (snapshot.enabled ? (snapshot.profile || "balanced") : "off");
  const modeBadge = snapshot.enabled
    ? `$(pass-filled) **${PROFILE_LABELS[effProfile] || "均衡协作"}**`
    : "$(circle-slash) **已暂停 (主模型直连)**";
  const toggleAction = snapshot.enabled
    ? `[暂停](${cmdUri("ligong.turnOff")})`
    : `[恢复](${cmdUri("ligong.turnOn")})`;
  const profileLinks = ["heavy", "balanced", "eco"]
    .map((p) => {
      const label = PROFILE_LABELS[p];
      return p === effProfile ? `**${label}**` : `[${label}](${cmdUri("ligong.setProfile", p)})`;
    })
    .join(" · ");

  md.appendMarkdown(`**$(zap) Ligong** &nbsp;·&nbsp; ${modeBadge} &nbsp;·&nbsp; ${toggleAction} &nbsp;·&nbsp; [控制台](${cmdUri("ligong.openStudio")})\n\n`);
  md.appendMarkdown(`$(sliders) 分工：${profileLinks}\n\n`);

  if (snapshot.todayStats.tasks > 0 || snapshot.allTimeStats.tasks > 0) {
    md.appendMarkdown(
      `$(graph) 今日：${snapshot.todayStats.tasks} 单 (**~${formatTokenShort(snapshot.todayStats.contextTokens)}**) &nbsp;·&nbsp; ` +
      `累计：~${formatTokenShort(snapshot.allTimeStats.contextTokens)} tok &nbsp;·&nbsp; [明细](${cmdUri("ligong.showStats")})\n\n`
    );
  }

  md.appendMarkdown(`---\n\n`);

  if (snapshot.activeJobs.length > 0) {
    md.appendMarkdown(`**运行中 (${snapshot.activeJobs.length})**\n\n`);
    for (const job of snapshot.activeJobs.slice(0, 4)) {
      const tag = job.readOnly ? "只读" : "隔离";
      const traceLink = `[Trace](${cmdUri("ligong.openProgress", job.progressFile)})`;
      const watchLink = `[事件流](${cmdUri("ligong.watchTask", job.taskId)})`;
      const stopLink = `[停止](${cmdUri("ligong.stopJob", job.taskId)})`;
      md.appendMarkdown(
        `- **\`${escapeMd(job.label)}\`** (${tag} · \`${escapeMd(job.model)}\` · ${job.turns} 步 · ${job.durationCoarse}) — ${watchLink} · ${traceLink} · ${stopLink}  \n` +
        `  \`${escapeMd(job.lastActivity)}\`\n`
      );
    }
    md.appendMarkdown(`\n`);
  } else {
    md.appendMarkdown(`_当前无运行中的任务_\n\n`);
  }

  const pendingWorktrees = snapshot.recentJobs.filter((j) => j.hasPendingWorktree);
  if (pendingWorktrees.length > 0) {
    md.appendMarkdown(`**待处理分支 (${pendingWorktrees.length})**\n\n`);
    for (const job of pendingWorktrees.slice(0, 3)) {
      md.appendMarkdown(
        `- \`${escapeMd(job.branch)}\` — [合并](${cmdUri("ligong.mergeJob", job.taskId)}) · [清理](${cmdUri("ligong.cleanJob", job.taskId)})\n`
      );
    }
    md.appendMarkdown(`\n`);
  }

  if (snapshot.recentJobs.length > 0) {
    md.appendMarkdown(`**最近记录**\n\n`);
    for (const job of snapshot.recentJobs.slice(0, 3)) {
      const icon = job.status === "completed" ? "$(check)" : job.status === "timeout" ? "$(clock)" : "$(error)";
      const hint = job.offloadHint ? ` · ${escapeMd(job.offloadHint)}` : "";
      md.appendMarkdown(
        `- ${icon} \`${escapeMd(job.label)}\` (\`${escapeMd(job.model)}\`) — ${job.turns}步 / ${formatDurationShort(job.durationSeconds)}${hint} · [Trace](${cmdUri("ligong.openProgress", job.progressFile)})\n`
      );
    }
  }

  return md;
}

function makeNonce() {
  return crypto.randomBytes(16).toString("base64");
}

function activate(context) {
  const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 98);
  statusBar.name = "Ligong";
  statusBar.command = "ligong.openStudio";
  context.subscriptions.push(statusBar);

  const { stateFile, runsDir, modelsCacheFile } = resolvePaths();
  let focusedStreamTaskId = null;
  let lastSnapshot = readSnapshot();
  let cliInstalled = null;
  let cliVersion = "";
  let cliProbeInFlight = false;

  function enrichSnapshot(snap) {
    return {
      ...snap,
      cliInstalled,
      cliVersion,
      configuredBrains: detectConfiguredBrains(),
    };
  }

  function probeCliOnce(force = false) {
    if (cliProbeInFlight) return;
    if (!force && cliInstalled !== null) return;
    cliProbeInFlight = true;
    runLigongCli(["--version"])
      .then(({ stdout }) => {
        cliInstalled = true;
        cliVersion = String(stdout || "").trim().replace(/^ligong\s+/i, "v");
        postToWebviews({ type: "snapshot", snapshot: enrichSnapshot(lastSnapshot) });
      })
      .catch(() => {
        cliInstalled = false;
        cliVersion = "";
        postToWebviews({ type: "snapshot", snapshot: enrichSnapshot(lastSnapshot) });
      })
      .finally(() => {
        cliProbeInFlight = false;
      });
  }

  async function runSetupWizard() {
    probeCliOnce(true);
    const items = [
      {
        label: "$(sparkle) 配置 Antigravity 规则、Skill 与 Hook",
        description: "ligong setup antigravity",
        action: "setup:antigravity",
      },
      {
        label: "$(terminal) 配置 Codex CLI 规则与 Skill",
        description: "ligong setup codex",
        action: "setup:codex",
      },
      {
        label: "$(comment-discussion) 配置 Claude Code 全局规则",
        description: "ligong setup claude",
        action: "setup:claude",
      },
      {
        label: "$(layers) 一键配置全部主脑 (Antigravity + Codex + Claude)",
        description: "同步全部本机规则",
        action: "setup:all",
      },
      {
        label: "$(copy) 复制「发给 AI 一键安装」指令",
        description: "发给任意 AI 编程助手自动完成安装与验收",
        action: "copy:ai",
      },
      {
        label: "$(clippy) 复制终端安装命令",
        description: "uv tool install git+https://github.com/qianxunslimg/ligong-qoder-mcp.git",
        action: "copy:cli",
      },
    ];
    const picked = await vscode.window.showQuickPick(items, {
      title: "Ligong 一键配置向导",
      placeHolder: cliInstalled === false
        ? "尚未检测到 ligong CLI，推荐先复制 AI 一键安装指令"
        : "选择要配置的 AI 主脑或复制安装指令",
    });
    if (!picked) return;
    if (picked.action === "copy:ai") {
      await vscode.env.clipboard.writeText(AI_INSTALL_PROMPT);
      postToWebviews({ type: "opDone", ok: true, opKey: "setup", message: "已复制 AI 一键安装指令，直接粘贴发给主脑即可" });
      vscode.window.showInformationMessage("已复制 AI 一键安装指令到剪贴板，粘贴发送给你的 AI 助手即可自动安装。");
      return;
    }
    if (picked.action === "copy:cli") {
      await vscode.env.clipboard.writeText(CLI_INSTALL_CMD);
      postToWebviews({ type: "opDone", ok: true, opKey: "setup", message: "已复制终端安装命令" });
      vscode.window.showInformationMessage("已复制 Ligong 终端安装命令到剪贴板。");
      return;
    }
    const brains = picked.action === "setup:all"
      ? ["antigravity", "codex", "claude"]
      : [picked.action.replace("setup:", "")];
    const okList = [];
    const failed = [];
    for (const brain of brains) {
      try {
        await runLigongCli(["setup", brain]);
        okList.push(brain);
      } catch (err) {
        failed.push(`${brain}: ${err && err.message ? err.message : String(err)}`);
      }
    }
    if (okList.length > 0) cliInstalled = true;
    render();
    const message = failed.length === 0
      ? `已完成配置: ${okList.join(" / ")}`
      : `成功 ${okList.length} 项，失败: ${failed.join("; ")}`;
    postToWebviews({ type: "opDone", ok: failed.length === 0, opKey: "setup", message });
    if (failed.length === 0) {
      vscode.window.showInformationMessage(`Ligong ${message}`);
    } else {
      vscode.window.showWarningMessage(`Ligong ${message}`);
    }
  }

  async function executeDoctorCheck() {
    try {
      const { parsed, stdout } = await runLigongCli(["doctor"]);
      cliInstalled = true;
      probeCliOnce(true);
      const data = parsed || {};
      const qOk = data.backends && data.backends.qoder && data.backends.qoder.ok;
      const cOk = data.backends && data.backends.codex && data.backends.codex.ok;
      const roOk = Boolean(data.read_only_ready);
      const summary = [
        `qoder=${qOk ? "OK" : "缺失"}`,
        `codex=${cOk ? "OK" : "未装"}`,
        `只读沙箱=${roOk ? "OK" : "未就绪"}`,
      ].join(" · ");
      postToWebviews({ type: "opDone", ok: Boolean(data.ok), opKey: "doctor", message: `自检完成: ${summary}` });
      const action = await vscode.window.showInformationMessage(
        `Ligong 环境自检 (${data.ok ? "通过" : "存在告警"}): ${summary}`,
        "查看详情"
      );
      if (action === "查看详情") {
        const doc = await vscode.workspace.openTextDocument({
          content: parsed ? JSON.stringify(parsed, null, 2) : String(stdout || ""),
          language: "json",
        });
        await vscode.window.showTextDocument(doc, { preview: true });
      }
    } catch (err) {
      cliInstalled = false;
      render();
      const msg = err && err.message ? err.message : String(err);
      postToWebviews({ type: "opDone", ok: false, opKey: "doctor", message: `自检失败: ${msg}` });
      const choice = await vscode.window.showWarningMessage(
        `未检测到 ligong CLI 或自检失败: ${msg}`,
        "复制 AI 一键安装指令"
      );
      if (choice === "复制 AI 一键安装指令") {
        await vscode.env.clipboard.writeText(AI_INSTALL_PROMPT);
        vscode.window.showInformationMessage("已复制 AI 一键安装指令到剪贴板。");
      }
    }
  }
  let lastBarText = "";
  let lastBarTone = "";
  let lastTooltipSig = "";
  let pollTimer = null;
  let currentPollMs = POLL_IDLE_MS;
  let debounceTimer = null;
  let backgroundModelSyncDone = false;
  let cleanAllInFlight = false;

  const webviews = new Set();
  let standalonePanel = null;

  function postToWebviews(payload) {
    for (const wv of webviews) {
      try {
        wv.postMessage(payload);
      } catch {
        // ignore disposed webviews
      }
    }
  }

  async function syncQoderModelsInBackground(notifyWebview = false) {
    try {
      const { parsed } = await runLigongCli(["models"]);
      if (parsed && Array.isArray(parsed.models) && parsed.models.length > 0) {
        saveModelsCache(modelsCacheFile, parsed.models);
        render();
        if (notifyWebview) {
          postToWebviews({ type: "modelsRefreshed", ok: true, count: parsed.models.length });
        }
        return;
      }
      if (notifyWebview) {
        postToWebviews({ type: "modelsRefreshed", ok: false, error: "未读取到新模型" });
      }
    } catch (err) {
      if (notifyWebview) {
        postToWebviews({ type: "modelsRefreshed", ok: false, error: err.message });
      }
    }
  }

  function maybeAutoRefreshModelsOnce() {
    if (backgroundModelSyncDone) return;
    backgroundModelSyncDone = true;
    try {
      if (fs.existsSync(modelsCacheFile)) {
        const ageMs = Date.now() - fs.statSync(modelsCacheFile).mtimeMs;
        if (ageMs < 24 * 3600 * 1000) return;
      }
    } catch {
      // proceed to sync
    }
    syncQoderModelsInBackground(false);
  }

  async function executeWorktreeOpDirect(kind, taskId) {
    const opKey = `${kind}:${taskId}`;
    try {
      const args = kind === "merge" ? ["merge", taskId] : ["clean", taskId, "--force"];
      const { parsed } = await runLigongCli(args);
      render();
      const message = kind === "merge"
        ? `已合并 ${taskId}${parsed && parsed.merged_commit ? ` (${String(parsed.merged_commit).slice(0, 7)})` : ""}`
        : `已清理 ${taskId} 隔离目录`;
      postToWebviews({ type: "opDone", ok: true, opKey, message });
    } catch (err) {
      render();
      postToWebviews({
        type: "opDone",
        ok: false,
        opKey,
        message: `${kind === "merge" ? "合并" : "清理"}失败: ${err.message}`,
      });
    }
  }

  async function executeCleanAllWorktrees(requestedTaskIds) {
    if (cleanAllInFlight) return;
    cleanAllInFlight = true;
    let postedOpDone = false;
    const postCleanAllDone = (ok, message) => {
      postToWebviews({ type: "opDone", ok, opKey: "cleanAll", message });
      postedOpDone = true;
    };
    try {
      const requested = Array.isArray(requestedTaskIds)
        ? new Set(requestedTaskIds.filter((id) => typeof id === "string" && id))
        : new Set();
      if (requested.size === 0) {
        postCleanAllDone(true, "没有可清理的待处理分支");
        return;
      }
      const snap = readSnapshot({ streamTaskId: focusedStreamTaskId });
      const pending = snap.recentJobs.filter(
        (j) =>
          requested.has(j.taskId) &&
          j.hasPendingWorktree &&
          !j.isRunning &&
          j.status !== "running"
      );
      if (pending.length === 0) {
        render();
        postCleanAllDone(true, "没有可清理的待处理分支");
        return;
      }
      const targets = pending.map((job) => {
        const repoName = job.repoDir ? path.basename(job.repoDir) : "repo";
        const branch = job.branch || "(detached)";
        return `- ${repoName}: ${branch} (${job.taskId})`;
      });
      const choice = await vscode.window.showWarningMessage(
        `确认强制清理以下 ${pending.length} 个待处理分支与 worktree？\n\n${targets.join("\n")}`,
        { modal: true },
        "全部清理"
      );
      if (choice !== "全部清理") {
        postCleanAllDone(true, "已取消全部清理");
        return;
      }
      let cleaned = 0;
      const failed = [];
      for (const job of pending) {
        try {
          await runLigongCli(["clean", job.taskId, "--force"]);
          cleaned += 1;
        } catch (err) {
          failed.push(`${job.taskId}: ${err && err.message ? err.message : String(err)}`);
        }
      }
      render();
      postCleanAllDone(
        failed.length === 0,
        failed.length === 0
          ? `已清理全部 ${cleaned} 个待处理分支`
          : `已清理 ${cleaned} 个，失败 ${failed.length} 个: ${failed.join("; ")}`
      );
    } catch (err) {
      const message = `清理失败: ${err && err.message ? err.message : String(err)}`;
      try {
        postCleanAllDone(false, message);
      } catch {
        // finally below makes one last attempt
      }
    } finally {
      cleanAllInFlight = false;
      if (!postedOpDone) {
        try {
          postToWebviews({
            type: "opDone",
            ok: false,
            opKey: "cleanAll",
            message: "清理全部流程异常终止",
          });
        } catch {
          // No transport left to notify.
        }
      }
    }
  }

  function handleWebviewMessage(msg) {
    if (!msg || typeof msg !== "object") return;
    switch (msg.type) {
      case "ready":
        probeCliOnce(false);
        maybeAutoRefreshModelsOnce();
        postToWebviews({
          type: "snapshot",
          snapshot: enrichSnapshot(readSnapshot({ streamTaskId: focusedStreamTaskId })),
        });
        break;
      case "copyAiInstallPrompt":
        vscode.env.clipboard.writeText(AI_INSTALL_PROMPT).then(() => {
          postToWebviews({
            type: "opDone",
            ok: true,
            opKey: "copyAi",
            message: "已复制 AI 一键安装指令，发给你的 AI 助手即可",
          });
        });
        break;
      case "copyCliInstallCmd":
        vscode.env.clipboard.writeText(CLI_INSTALL_CMD).then(() => {
          postToWebviews({
            type: "opDone",
            ok: true,
            opKey: "copyCli",
            message: "已复制终端安装命令",
          });
        });
        break;
      case "openSetupWizard":
        runSetupWizard();
        break;
      case "runDoctor":
        executeDoctorCheck();
        break;
      case "switchModel":
        vscode.commands.executeCommand("ligong.switchModel");
        break;
      case "openDocs":
        vscode.env.openExternal(vscode.Uri.parse("https://github.com/qianxunslimg/ligong-qoder-mcp"));
        break;
      case "toggleMode":
        vscode.commands.executeCommand("ligong.toggleMode");
        break;
      case "setProfile":
        if (msg.profile) {
          vscode.commands.executeCommand("ligong.setProfile", msg.profile);
        }
        break;
      case "setPreferences": {
        const prefs = writeWorkerPreferences(stateFile, msg.patch || {});
        render();
        vscode.window.setStatusBarMessage(
          `Ligong 默认引擎已更新: ${prefs.activeModel} (${prefs.defaultBackend} · ${prefs.activeEffort})`,
          3000
        );
        break;
      }
      case "refreshModels":
        syncQoderModelsInBackground(true);
        break;
      case "selectStreamTask":
        focusedStreamTaskId = msg.taskId || null;
        render();
        break;
      case "openProgress":
        vscode.commands.executeCommand("ligong.openProgress", msg.filePath);
        break;
      case "openDiff":
        if (msg.taskId) {
          vscode.commands.executeCommand("ligong.openDiff", msg.taskId);
        }
        break;
      case "mergeJobDirect":
        if (msg.taskId) executeWorktreeOpDirect("merge", msg.taskId);
        break;
      case "cleanJobDirect":
        if (msg.taskId) executeWorktreeOpDirect("clean", msg.taskId);
        break;
      case "cleanAllWorktrees":
        executeCleanAllWorktrees(msg.taskIds);
        break;
      case "stopJobDirect": {
        if (!msg.taskId) break;
        const opKey = `stop:${msg.taskId}`;
        const res = requestGracefulStop(runsDir, msg.taskId);
        render();
        postToWebviews({
          type: "opDone",
          ok: res.ok,
          opKey,
          message: res.ok
            ? (res.alreadyDone ? `${msg.taskId} 已完成` : `已发送协作停机信号: ${msg.taskId}（已修改代码完整保留）`)
            : `停止失败: ${res.error}`,
        });
        break;
      }
      default:
        break;
    }
  }

  const studioProvider = {
    resolveWebviewView(webviewView) {
      const wv = webviewView.webview;
      wv.options = { enableScripts: true };
      wv.html = buildStudioHtml(makeNonce());
      webviews.add(wv);
      wv.onDidReceiveMessage(handleWebviewMessage);
      webviewView.onDidDispose(() => webviews.delete(wv));
      maybeAutoRefreshModelsOnce();
      probeCliOnce(false);
      wv.postMessage({ type: "snapshot", snapshot: enrichSnapshot(lastSnapshot) });
    },
  };
  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider("ligong.studioView", studioProvider, {
      webviewOptions: { retainContextWhenHidden: true },
    })
  );

  function scheduleAdaptivePoll(hasActiveWork) {
    const targetMs = hasActiveWork ? POLL_ACTIVE_MS : POLL_IDLE_MS;
    if (pollTimer && targetMs === currentPollMs) return;
    if (pollTimer) clearInterval(pollTimer);
    currentPollMs = targetMs;
    pollTimer = setInterval(render, currentPollMs);
  }

  function render() {
    lastSnapshot = readSnapshot({ streamTaskId: focusedStreamTaskId });
    const showToday = vscode.workspace
      .getConfiguration("ligong")
      .get("showTodaySavingsInStatusBar", true);
    const pres = formatStatusBarPresentation(lastSnapshot, showToday);

    if (pres.text !== lastBarText) {
      statusBar.text = pres.text;
      lastBarText = pres.text;
    }
    if (pres.tone !== lastBarTone) {
      statusBar.backgroundColor = undefined;
      statusBar.color = pres.tone === "off"
        ? new vscode.ThemeColor("disabledForeground")
        : undefined;
      lastBarTone = pres.tone;
    }

    const tipSig = computeTooltipSignature(lastSnapshot);
    if (tipSig !== lastTooltipSig) {
      statusBar.tooltip = buildHoverMarkdown(lastSnapshot);
      lastTooltipSig = tipSig;
    }

    statusBar.show();
    postToWebviews({ type: "snapshot", snapshot: enrichSnapshot(lastSnapshot) });
    scheduleAdaptivePoll(lastSnapshot.activeJobs.length > 0);
  }

  function requestRefreshDebounced() {
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      render();
    }, WATCH_DEBOUNCE_MS);
  }

  for (const watchDir of [path.dirname(stateFile), path.join(runsDir, ".active")]) {
    try {
      fs.mkdirSync(watchDir, { recursive: true, mode: 0o700 });
      const watcher = fs.watch(watchDir, { persistent: false }, requestRefreshDebounced);
      context.subscriptions.push({ dispose: () => watcher.close() });
    } catch {
      // Polling fallback covers everything
    }
  }

  scheduleAdaptivePoll(false);
  context.subscriptions.push({
    dispose: () => {
      if (pollTimer) clearInterval(pollTimer);
      if (debounceTimer) clearTimeout(debounceTimer);
    },
  });

  async function setMode(enable) {
    try {
      await runLigongCli([enable ? "on" : "off"]);
      render();
      vscode.window.setStatusBarMessage(
        enable ? "Ligong 自动委派已开启" : "Ligong 自动委派已暂停（主模型直连）",
        3500
      );
    } catch (err) {
      render();
      vscode.window.showErrorMessage(`Ligong 模式切换失败: ${err.message}`);
    }
  }

  async function setProfile(profile) {
    const clean = String(profile || "").trim().toLowerCase();
    if (!["off", "heavy", "balanced", "eco"].includes(clean)) return;
    try {
      const cliArgs = clean === "off" ? ["off"] : ["mode", clean];
      await runLigongCli(cliArgs);
      render();
      vscode.window.setStatusBarMessage(
        `Ligong 委派档位已切换: ${PROFILE_LABELS[clean] || clean}`,
        3500
      );
    } catch (err) {
      render();
      vscode.window.showErrorMessage(`Ligong 档位切换失败: ${err.message}`);
    }
  }

  async function revealStudio(options = {}) {
    if (options.focusTaskId) {
      focusedStreamTaskId = options.focusTaskId;
    }
    let focusedSidebar = false;
    try {
      await vscode.commands.executeCommand("ligong.studioView.focus");
      focusedSidebar = true;
    } catch {
      focusedSidebar = false;
    }

    if (!focusedSidebar) {
      if (standalonePanel) {
        standalonePanel.reveal(vscode.ViewColumn.Beside);
      } else {
        standalonePanel = vscode.window.createWebviewPanel(
          "ligongStudioPanel",
          "Ligong 控制台",
          vscode.ViewColumn.Beside,
          { enableScripts: true, retainContextWhenHidden: true }
        );
        standalonePanel.webview.html = buildStudioHtml(makeNonce());
        webviews.add(standalonePanel.webview);
        standalonePanel.webview.onDidReceiveMessage(handleWebviewMessage);
        standalonePanel.onDidDispose(() => {
          webviews.delete(standalonePanel.webview);
          standalonePanel = null;
        });
      }
    }

    render();
    if (options.focusTaskId) {
      setTimeout(() => postToWebviews({ type: "focusTask", taskId: options.focusTaskId }), 80);
    }
    if (options.expandStats) {
      setTimeout(() => postToWebviews({ type: "expandStats" }), 80);
    }
  }

  context.subscriptions.push(
    vscode.commands.registerCommand("ligong.openStudio", async (arg) => {
      if (typeof arg === "string" && arg) {
        await revealStudio({ focusTaskId: arg });
      } else if (arg && typeof arg === "object") {
        await revealStudio(arg);
      } else {
        await revealStudio();
      }
    }),
    vscode.commands.registerCommand("ligong.turnOn", () => setMode(true)),
    vscode.commands.registerCommand("ligong.turnOff", () => setMode(false)),
    vscode.commands.registerCommand("ligong.setProfile", async (targetProfile) => {
      if (typeof targetProfile === "string" && targetProfile) {
        await setProfile(targetProfile);
        return;
      }
      const snap = readSnapshot({ streamTaskId: focusedStreamTaskId });
      const items = DELEGATION_PROFILES.map((p) => ({
        label: `${p.id === snap.effectiveProfile ? "$(check) " : ""}${p.label}`,
        description: p.desc,
        profile: p.id,
      }));
      const picked = await vscode.window.showQuickPick(items, {
        title: "切换 Ligong 委派强度档位",
        placeHolder: `当前：${PROFILE_LABELS[snap.effectiveProfile] || snap.effectiveProfile}`,
      });
      if (picked) await setProfile(picked.profile);
    }),
    vscode.commands.registerCommand("ligong.toggleMode", () => {
      const snap = readSnapshot({ streamTaskId: focusedStreamTaskId });
      return setMode(!snap.enabled);
    }),
    vscode.commands.registerCommand("ligong.switchModel", async () => {
      const snap = readSnapshot({ streamTaskId: focusedStreamTaskId });
      const items = [];
      for (const m of snap.catalogs.qoderModels) {
        const isCurrent = snap.prefs.defaultBackend === "qoder" && snap.prefs.qoderModel === m.id;
        items.push({
          label: `${isCurrent ? "$(check) " : ""}${m.id}`,
          description: m.label.includes("·") ? m.label.split("·").slice(1).join("·").trim() : "Qoder",
          backend: "qoder",
          model: m.id,
        });
      }
      for (const m of snap.catalogs.codexModels) {
        const isCurrent = snap.prefs.defaultBackend === "codex" && snap.prefs.codexModel === m.id;
        items.push({
          label: `${isCurrent ? "$(check) " : ""}${m.id || "Codex Default"}`,
          description: "Codex",
          backend: "codex",
          model: m.id,
        });
      }
      const pickedModel = await vscode.window.showQuickPick(items, {
        title: "切换 Ligong 默认模型",
        placeHolder: `当前：${snap.prefs.activeModel} (${snap.prefs.defaultBackend} · ${snap.prefs.activeEffort})`,
      });
      if (!pickedModel) return;

      const curEff = pickedModel.backend === "codex" ? snap.prefs.codexEffort : snap.prefs.qoderEffort;
      const effItems = EFFORT_OPTIONS.map((e) => ({
        label: `${e.id === curEff ? "$(check) " : ""}${e.id}`,
        description: "推理强度",
        effort: e.id,
      }));
      const pickedEffort = await vscode.window.showQuickPick(effItems, {
        title: `选择 ${pickedModel.model || "Codex"} 的默认推理强度`,
      });
      const patch = {
        backend: pickedModel.backend,
        model: pickedModel.model,
      };
      if (pickedEffort) patch.effort = pickedEffort.effort;
      const nextPrefs = writeWorkerPreferences(stateFile, patch);
      render();
      vscode.window.setStatusBarMessage(
        `Ligong 默认模型已更新: ${nextPrefs.activeModel} (${nextPrefs.activeEffort})`,
        3500
      );
    }),
    vscode.commands.registerCommand("ligong.openProgress", async (filePath) => {
      let target = filePath;
      if (!target) {
        const snap = readSnapshot({ streamTaskId: focusedStreamTaskId });
        const latest = snap.activeJobs[0] || snap.recentJobs[0];
        target = latest && latest.progressFile;
      }
      if (!target || !fs.existsSync(target)) {
        vscode.window.showInformationMessage("暂无可打开的任务 Trace 文件。");
        return;
      }
      const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(target));
      await vscode.window.showTextDocument(doc, { preview: true });
    }),
    vscode.commands.registerCommand("ligong.watchTask", async (taskId) => {
      const snap = readSnapshot({ streamTaskId: focusedStreamTaskId });
      const fallback = (snap.activeJobs[0] || snap.recentJobs[0] || {}).taskId || null;
      await revealStudio({ focusTaskId: taskId || fallback });
    }),
    vscode.commands.registerCommand("ligong.watchTerminal", async (taskId) => {
      await vscode.commands.executeCommand("ligong.watchTask", taskId);
    }),
    vscode.commands.registerCommand("ligong.showStats", async () => {
      await revealStudio({ expandStats: true });
    }),
    vscode.commands.registerCommand("ligong.setupWizard", async () => {
      await runSetupWizard();
    }),
    vscode.commands.registerCommand("ligong.runDoctor", async () => {
      await executeDoctorCheck();
    }),
    vscode.commands.registerCommand("ligong.openDiff", async (taskId) => {
      if (!taskId) return;
      const readJson = (filePath) => {
        try {
          return fs.existsSync(filePath) ? JSON.parse(fs.readFileSync(filePath, "utf8")) : null;
        } catch {
          return null;
        }
      };
      const jobDir = path.join(runsDir, taskId);
      const result = readJson(path.join(jobDir, "result.json"));
      const meta = readJson(path.join(jobDir, "meta.json"));
      const turnIncremental = Boolean(result && result.diff_scope === "turn_incremental");
      let diffText = result && typeof result.git_diff === "string" ? result.git_diff : "";
      if (!diffText.trim() && turnIncremental) {
        vscode.window.showInformationMessage(
          "本轮无新增改动（查看累计变更请运行 ligong review）"
        );
        return;
      }
      if (!diffText.trim() && meta && meta.worktree_path && meta.base_commit && fs.existsSync(meta.worktree_path)) {
        diffText = await new Promise((resolve) => {
          cp.execFile(
            "git",
            ["diff", meta.base_commit],
            { cwd: meta.worktree_path, maxBuffer: 2 * 1024 * 1024 },
            (err, stdout) => resolve(err ? "" : String(stdout || ""))
          );
        });
      }
      if (!diffText.trim()) {
        vscode.window.showInformationMessage("该分支暂无可展示的 Diff");
        return;
      }
      const doc = await vscode.workspace.openTextDocument({ content: diffText, language: "diff" });
      await vscode.window.showTextDocument(doc, { preview: true });
    }),
    vscode.commands.registerCommand("ligong.mergeJob", async (taskId) => {
      if (!taskId) return;
      const choice = await vscode.window.showInformationMessage(
        `合并任务 ${taskId} 分支回主仓库并清理 worktree？`,
        { modal: false },
        "合并"
      );
      if (choice !== "合并") return;
      await executeWorktreeOpDirect("merge", taskId);
    }),
    vscode.commands.registerCommand("ligong.cleanJob", async (taskId) => {
      if (!taskId) return;
      const choice = await vscode.window.showWarningMessage(
        `清理任务 ${taskId} 的临时 worktree 与分支？`,
        "确认清理"
      );
      if (choice !== "确认清理") return;
      await executeWorktreeOpDirect("clean", taskId);
    }),
    vscode.commands.registerCommand("ligong.stopJob", async (taskId) => {
      if (!taskId) return;
      const choice = await vscode.window.showInformationMessage(
        `停止任务 ${taskId}（保留全部已修改代码与 git_diff）？`,
        { modal: false },
        "确认停止"
      );
      if (choice !== "确认停止") return;
      const res = requestGracefulStop(runsDir, taskId);
      render();
      if (res.ok) {
        vscode.window.setStatusBarMessage(`已发送协作停机信号: ${taskId}`, 3500);
      } else {
        vscode.window.showErrorMessage(`停止 ${taskId} 失败: ${res.error}`);
      }
    }),
    vscode.commands.registerCommand("ligong.quickMenu", async () => {
      const snap = readSnapshot({ streamTaskId: focusedStreamTaskId });
      const items = [
        {
          label: "$(layout-sidebar-left) 打开 Ligong 控制台",
          description: snap.enabled ? "自动委派开启" : "已暂停",
          run: () => vscode.commands.executeCommand("ligong.openStudio"),
        },
        {
          label: "$(settings-gear) 切换默认模型与推理强度",
          description: `${snap.prefs.activeModel} (${snap.prefs.defaultBackend} · ${snap.prefs.activeEffort})`,
          run: () => vscode.commands.executeCommand("ligong.switchModel"),
        },
        snap.enabled
          ? {
              label: "$(circle-slash) 暂停自动委派 (ligong off)",
              description: "切回主模型直连模式",
              run: () => setMode(false),
            }
          : {
              label: "$(zap) 开启自动委派 (ligong on)",
              description: "恢复省配额自动委派模式",
              run: () => setMode(true),
            },
        {
          label: "$(graph) 查看各模型用量明细",
          description: `累计分担 ~${formatTokenShort(snap.allTimeStats.contextTokens)} tok`,
          run: () => vscode.commands.executeCommand("ligong.showStats"),
        },
      ];
      const picked = await vscode.window.showQuickPick(items, {
        title: "Ligong",
      });
      if (picked && typeof picked.run === "function") await picked.run();
    })
  );

  render();
}

function deactivate() {}

module.exports = { activate, deactivate };
