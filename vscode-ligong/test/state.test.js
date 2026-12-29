"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const {
  PENDING_WORKTREE_SCAN_LIMIT,
  cleanActivity,
  computeTooltipSignature,
  deriveTaskSummary,
  formatDurationShort,
  formatStatusBarPresentation,
  formatTokenShort,
  readJobLiveEvents,
  readSnapshot,
  requestGracefulStop,
  writeWorkerPreferences,
} = require("../src/state");
const { buildStudioHtml } = require("../src/studioHtml");

function makeSandbox() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ligong-vsx-test-"));
  const stateFile = path.join(root, "config", "ligong", "state.json");
  const runsDir = path.join(root, "cache", "ligong", "runs");
  const statsFile = path.join(root, "cache", "ligong", "stats.jsonl");
  const modelsCacheFile = path.join(root, "cache", "ligong", "models_cache.json");
  const codexHome = path.join(root, ".codex");
  fs.mkdirSync(path.dirname(stateFile), { recursive: true });
  fs.mkdirSync(path.join(runsDir, ".active"), { recursive: true });
  fs.mkdirSync(codexHome, { recursive: true });
  const env = {
    LIGONG_STATE_FILE: stateFile,
    LIGONG_RUNS_DIR: runsDir,
    LIGONG_STATS_FILE: statsFile,
    LIGONG_MODELS_CACHE_FILE: modelsCacheFile,
    CODEX_HOME: codexHome,
  };
  return { root, stateFile, runsDir, statsFile, modelsCacheFile, codexHome, env };
}

test("clean Codicon ON vs OFF presentation and per-model stats breakdown", () => {
  const sb = makeSandbox();
  try {
    let snap = readSnapshot({ env: sb.env, homeDir: sb.root });
    assert.equal(snap.enabled, true);
    assert.equal(snap.prefs.activeModel, "Auto");
    assert.equal(snap.prefs.activeEffort, "auto");
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong · 均衡协作");

    const now = new Date();
    const row = {
      task_id: "q-done1",
      model: "Ultimate",
      status: "completed",
      turns_completed: 44,
      tool_calls_completed: 60,
      duration_seconds: 85,
      context_usage_ratio: 0.1,
      timestamp: now.getTime() / 1000,
    };
    const oldRow = {
      task_id: "q-old",
      model: "Qwen4-Max",
      status: "completed",
      turns_completed: 200,
      duration_seconds: 420,
      reported_input_tokens: 2_200_000,
      timestamp: now.getTime() / 1000 - 3 * 86400,
    };
    fs.writeFileSync(
      sb.statsFile,
      JSON.stringify(oldRow) + "\n" + JSON.stringify(row) + "\n",
      "utf8"
    );

    snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowDate: now });
    assert.equal(snap.todayStats.tasks, 1);
    assert.equal(snap.todayStats.contextTokens, 39000);
    assert.equal(snap.allTimeStats.tasks, 2);
    assert.equal(snap.days7Stats.byModel.length, 2);
    assert.equal(snap.days7Stats.byModel[0].model, "Qwen4-Max");
    assert.equal(snap.days7Stats.byModel[1].model, "Ultimate");
    assert.equal(snap.daily7.length, 7);
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong · 均衡协作");
    assert.equal(formatStatusBarPresentation(snap, true).text, "$(zap) Ligong · 均衡协作 · 39.0k");

    fs.writeFileSync(sb.stateFile, JSON.stringify({ enabled: true, profile: "eco" }), "utf8");
    snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowDate: now });
    assert.equal(snap.effectiveProfile, "eco");
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong · 力工优先");
    assert.equal(formatStatusBarPresentation(snap, true).text, "$(zap) Ligong · 力工优先 · 39.0k");

    fs.writeFileSync(sb.stateFile, JSON.stringify({ enabled: true, profile: "heavy" }), "utf8");
    snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowDate: now });
    assert.equal(snap.effectiveProfile, "heavy");
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong · 主模型优先");
    assert.equal(formatStatusBarPresentation(snap, true).text, "$(zap) Ligong · 主模型优先 · 39.0k");

    fs.writeFileSync(sb.stateFile, JSON.stringify({ enabled: false, profile: "eco" }), "utf8");
    snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowDate: now });
    assert.equal(snap.enabled, false);
    assert.equal(snap.effectiveProfile, "off");
    const offPres = formatStatusBarPresentation(snap);
    assert.equal(offPres.tone, "off");
    assert.equal(offPres.text, "$(circle-slash) Ligong · OFF");
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("instant model/backend/effort preferences, live events reader, and graceful stop", () => {
  const sb = makeSandbox();
  try {
    fs.writeFileSync(sb.stateFile, JSON.stringify({ enabled: false }), "utf8");
    let prefs = writeWorkerPreferences(sb.stateFile, {
      backend: "qoder",
      model: "DeepSeek-V4-Pro",
      effort: "high",
    });
    assert.equal(prefs.enabled, false);
    assert.equal(prefs.defaultBackend, "qoder");
    assert.equal(prefs.qoderModel, "DeepSeek-V4-Pro");
    assert.equal(prefs.qoderEffort, "high");

    prefs = writeWorkerPreferences(sb.stateFile, {
      backend: "codex",
      model: "gpt-5-codex",
      effort: "xhigh",
    });
    assert.equal(prefs.defaultBackend, "codex");
    assert.equal(prefs.activeModel, "gpt-5-codex");
    assert.equal(prefs.qoderModel, "DeepSeek-V4-Pro");

    const taskId = "q-stream1";
    const jobDir = path.join(sb.runsDir, taskId);
    fs.mkdirSync(jobDir, { recursive: true });
    const evLines = [
      JSON.stringify({ kind: "start", time: "18:00:01", model: "DeepSeek-V4-Pro", reasoning_effort: "high" }),
      JSON.stringify({ kind: "turn", turn: 1, time: "18:00:04", thinking: "Inspecting auth flow", tools: ["Read(src/auth.py)"] }),
      JSON.stringify({ kind: "done", status: "failed", time: "18:00:12", elapsed_seconds: 11, error: "[500] API Error: ECONNREFUSED" }),
      '{"kind":"turn","incomplete":',
    ].join("\n");
    fs.writeFileSync(path.join(jobDir, "events.jsonl"), evLines, "utf8");

    const live = readJobLiveEvents(sb.runsDir, taskId);
    assert.equal(live.events.length, 3);
    assert.equal(live.events[1].thinking, "Inspecting auth flow");
    assert.deepEqual(live.events[1].tools, ["Read(src/auth.py)"]);
    assert.equal(live.events[2].error, "[500] API Error: ECONNREFUSED");

    const runId = "q-running9";
    fs.mkdirSync(path.join(sb.runsDir, runId), { recursive: true });
    const stopRes = requestGracefulStop(sb.runsDir, runId);
    assert.equal(stopRes.ok, true);
    assert.equal(stopRes.status, "stopping");
    assert.equal(fs.existsSync(path.join(sb.runsDir, runId, "stop.request")), true);
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("flicker-free active status item & tooltip signature ignores per-second ticks", () => {
  const sb = makeSandbox();
  try {
    const baseSec = 1_800_000_000;
    const activeId = "q-live01";
    const activeJobDir = path.join(sb.runsDir, activeId);
    fs.mkdirSync(activeJobDir, { recursive: true });
    fs.writeFileSync(path.join(sb.runsDir, ".active", activeId), "", "utf8");
    fs.writeFileSync(
      path.join(activeJobDir, "meta.json"),
      JSON.stringify({
        task_id: activeId,
        label: "feat-rate-limiter",
        status: "running",
        model: "Qwen4-Max",
        turns_completed: 18,
        started_at: baseSec - 70,
        last_activity: "turn 18: tool:Bash(pytest -q)",
        pid: process.pid,
      }),
      "utf8"
    );

    const snap1 = readSnapshot({ env: sb.env, homeDir: sb.root, nowSec: baseSec });
    const snap2 = readSnapshot({ env: sb.env, homeDir: sb.root, nowSec: baseSec + 15 });

    assert.equal(formatStatusBarPresentation(snap1).text, formatStatusBarPresentation(snap2).text);
    assert.equal(formatStatusBarPresentation(snap1).text, "$(sync~spin) Ligong · 18 步");
    assert.equal(computeTooltipSignature(snap1), computeTooltipSignature(snap2));

    // Crashed job without finished_at freezes duration at last_event_ts instead of ticking forever
    const deadId = "q-dead01";
    const deadDir = path.join(sb.runsDir, deadId);
    fs.mkdirSync(deadDir, { recursive: true });
    fs.writeFileSync(
      path.join(deadDir, "meta.json"),
      JSON.stringify({
        task_id: deadId,
        label: deadId,
        status: "running",
        model: "Auto",
        turns_completed: 97,
        started_at: baseSec - 300,
        last_event_ts: baseSec - 60,
        finished_at: null,
        pid: 99999999,
      }),
      "utf8"
    );
    const deadSnap1 = readSnapshot({ env: sb.env, homeDir: sb.root, nowSec: baseSec });
    const deadSnap2 = readSnapshot({ env: sb.env, homeDir: sb.root, nowSec: baseSec + 120 });
    const d1 = deadSnap1.recentJobs.find((j) => j.taskId === deadId);
    const d2 = deadSnap2.recentJobs.find((j) => j.taskId === deadId);
    assert.equal(d1.status, "crashed");
    assert.equal(d1.durationSeconds, 240);
    assert.equal(d2.durationSeconds, 240);
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("pending worktree entries dedupe shared worktrees and hide while occupied by an active job", () => {
  const sb = makeSandbox();
  try {
    const baseSec = 1_800_000_000;
    const repoDir = path.join(sb.root, "repo");
    const sharedWt = path.join(sb.root, "wt-shared");
    const idleWt = path.join(sb.root, "wt-idle");
    fs.mkdirSync(repoDir, { recursive: true });
    fs.mkdirSync(sharedWt, { recursive: true });
    fs.mkdirSync(idleWt, { recursive: true });

    const writeFinishedJob = (taskId, startedAt, worktreePath, branch) => {
      const jobDir = path.join(sb.runsDir, taskId);
      fs.mkdirSync(jobDir, { recursive: true });
      fs.writeFileSync(
        path.join(jobDir, "meta.json"),
        JSON.stringify({
          task_id: taskId,
          label: taskId,
          status: "completed",
          model: "Auto",
          turns_completed: 5,
          started_at: startedAt,
          finished_at: startedAt + 30,
          worktree_path: worktreePath,
          repo_dir: repoDir,
          branch,
        }),
        "utf8"
      );
    };

    writeFinishedJob("q-wt-old", baseSec, sharedWt, "feat/shared");
    writeFinishedJob("q-wt-mid", baseSec + 100, sharedWt, "feat/shared");
    writeFinishedJob("q-wt-new", baseSec + 200, sharedWt, "feat/shared");
    writeFinishedJob("q-wt-idle", baseSec + 50, idleWt, "feat/idle");

    let snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowSec: baseSec + 500 });
    assert.equal(snap.recentJobs.length, 4);
    const pendingShared = snap.recentJobs.filter(
      (j) => j.worktreePath === sharedWt && j.hasPendingWorktree
    );
    assert.equal(pendingShared.length, 1);
    assert.equal(pendingShared[0].taskId, "q-wt-new");
    assert.equal(pendingShared[0].sharedWorktreeCount, 3);
    const idleJob = snap.recentJobs.find((j) => j.taskId === "q-wt-idle");
    assert.equal(idleJob.hasPendingWorktree, true);

    const activeId = "q-wt-live";
    const activeDir = path.join(sb.runsDir, activeId);
    fs.mkdirSync(activeDir, { recursive: true });
    fs.writeFileSync(path.join(sb.runsDir, ".active", activeId), "", "utf8");
    fs.writeFileSync(
      path.join(activeDir, "meta.json"),
      JSON.stringify({
        task_id: activeId,
        label: activeId,
        status: "running",
        model: "Auto",
        turns_completed: 2,
        started_at: baseSec + 300,
        pid: process.pid,
        worktree_path: sharedWt,
        repo_dir: repoDir,
        branch: "feat/shared",
      }),
      "utf8"
    );

    snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowSec: baseSec + 600 });
    assert.equal(snap.activeJobs.length, 1);
    const sharedJobs = snap.recentJobs.filter((j) => j.worktreePath === sharedWt);
    assert.equal(sharedJobs.length, 3);
    for (const j of sharedJobs) {
      assert.equal(j.hasPendingWorktree, false);
    }
    const idleAfter = snap.recentJobs.find((j) => j.taskId === "q-wt-idle");
    assert.equal(idleAfter.hasPendingWorktree, true);
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("task summary and prompt_preview metadata with legacy progress.md fallback", () => {
  const sb = makeSandbox();
  try {
    const baseSec = 1_800_000_000;
    const sumDir = path.join(sb.runsDir, "q-sum-a");
    fs.mkdirSync(sumDir, { recursive: true });
    fs.writeFileSync(
      path.join(sumDir, "meta.json"),
      JSON.stringify({
        task_id: "q-sum-a",
        label: "feat-auth",
        status: "completed",
        model: "Auto",
        started_at: baseSec,
        finished_at: baseSec + 20,
        summary: "  修复登录超时  ",
        prompt_preview: "Fix login timeout in src/auth.py\nAdd regression test",
      }),
      "utf8"
    );

    const legacyDir = path.join(sb.runsDir, "q-legacy-b");
    fs.mkdirSync(legacyDir, { recursive: true });
    const legacyProgress = path.join(legacyDir, "progress.md");
    fs.writeFileSync(
      path.join(legacyDir, "meta.json"),
      JSON.stringify({
        task_id: "q-legacy-b",
        label: "legacy",
        status: "completed",
        model: "Auto",
        started_at: baseSec + 10,
        finished_at: baseSec + 30,
        progress_file: legacyProgress,
      }),
      "utf8"
    );
    fs.writeFileSync(
      legacyProgress,
      [
        "# Ligong Run `q-legacy-b`",
        "",
        "- **Model**: `Auto`",
        "",
        "## Prompt",
        "",
        "- **重构** 任务队列 UI 并修复滚动抖动",
        "second line detail",
        "",
        "## Live Progress",
        "",
        "### Turn 1",
      ].join("\n"),
      "utf8"
    );

    const snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowSec: baseSec + 100 });
    const summed = snap.recentJobs.find((j) => j.taskId === "q-sum-a");
    assert.equal(summed.taskId, "q-sum-a");
    assert.equal(summed.summary, "修复登录超时");
    assert.equal(summed.label, "feat-auth");
    assert.equal(summed.displayTitle, "feat-auth");
    assert.ok(summed.summaryDetail.startsWith("修复登录超时"));
    assert.match(summed.summaryDetail, /ID: q-sum-a/);
    assert.match(summed.summaryDetail, /Fix login timeout in src\/auth\.py/);

    const legacy = snap.recentJobs.find((j) => j.taskId === "q-legacy-b");
    assert.equal(legacy.summary, "");
    assert.equal(legacy.displayTitle, "legacy");
    assert.match(legacy.summaryDetail, /ID: q-legacy-b/);
    assert.match(legacy.summaryDetail, /任务队列 UI/);
    assert.doesNotMatch(legacy.summaryDetail, /Live Progress/);

    assert.equal(deriveTaskSummary("", "# 修复标题\n- 详情"), "修复标题");
    assert.equal(deriveTaskSummary("  ", "```\n- `清理` 缓存\n"), "清理 缓存");
    assert.equal(deriveTaskSummary(" 手动概要  ", "ignored"), "手动概要");
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("minimalist console HTML contains zero chunibyo copy and extension spawns zero terminals", () => {
  assert.equal(formatTokenShort(38420), "38.4k");
  assert.equal(formatDurationShort(125), "2m5s");
  assert.equal(cleanActivity("turn 5: thinking:Checking edge cases"), "Thinking · Checking edge cases");

  const html = buildStudioHtml("nonce123");
  assert.match(html, /profileBar/);
  assert.match(html, /balanceTrack/);
  assert.match(html, /主模型优先/);
  assert.match(html, /均衡协作/);
  assert.match(html, /力工优先/);
  assert.match(html, /运行队列/);
  assert.doesNotMatch(html, /id="liveDrawer"/);
  assert.doesNotMatch(html, /liveDrawer/);
  assert.doesNotMatch(html, /watchLatestBtn|toggleStreamBtn/);
  assert.match(html, /inline-stream/);
  assert.match(html, /data-inline-stream/);
  assert.doesNotMatch(html, /task-summary/);
  assert.match(html, /esc\(j\.label\)/);
  assert.match(html, /statsDrawer/);
  assert.doesNotMatch(html, /modelSelect/);
  assert.doesNotMatch(html, /赛博鲁班|不朽力神|枸杞|摸鱼|小剧场/);
  assert.match(html, /data-diff/);

  const activeQueuePanel = html.slice(
    html.indexOf("<!-- 2. Active Worker Queue"),
    html.indexOf("<!-- 3. Pending Worktrees")
  );
  assert.doesNotMatch(activeQueuePanel, /liveDrawer/);
  assert.doesNotMatch(activeQueuePanel, /data-stream-feed/);

  assert.match(html, /id="cleanAllWtBtn"[^>]*>全部清理<\/button>/);
  assert.match(html, /class="ghost-btn hidden"[^>]*id="cleanAllWtBtn"/);
  assert.match(html, /cleanAllWtBtn[\s\S]*?type:\s*'cleanAllWorktrees'/);
  assert.match(html, /visiblePending\.length\s*>=\s*2/);
  assert.match(html, /visiblePending\.map\(\(j\) => j\.taskId\)/);
  assert.match(html, /type:\s*'cleanAllWorktrees',\s*taskIds/);
  assert.match(html, /cleanAllPending = true;[\s\S]*?btn\.disabled = true;/);
  assert.match(html, /msg\.opKey === 'cleanAll'[\s\S]*?cleanAllBtn\.disabled = false;/);
  assert.match(html, /\.filter\(\(j\) => j\.hasPendingWorktree && !j\.isRunning && j\.status !== 'running'\)/);

  const extSrc = fs.readFileSync(path.join(__dirname, "../src/extension.js"), "utf8");
  assert.match(extSrc, /ligong\.openDiff/);
  assert.doesNotMatch(extSrc, /createTerminal/);
  assert.match(extSrc, /case "cleanAllWorktrees"/);
  assert.match(extSrc, /executeCleanAllWorktrees\(msg\.taskIds\)/);
  assert.match(extSrc, /showWarningMessage\([\s\S]*?modal:\s*true/);
  assert.match(extSrc, /let cleanAllInFlight = false;/);
  assert.match(extSrc, /async function executeCleanAllWorktrees\(requestedTaskIds\)/);

  const cleanAllFn = extSrc.slice(
    extSrc.indexOf("async function executeCleanAllWorktrees(requestedTaskIds)"),
    extSrc.indexOf("function handleWebviewMessage(msg)")
  );
  assert.ok(cleanAllFn.length > 0);
  assert.match(cleanAllFn, /if \(cleanAllInFlight\) return;/);
  assert.match(cleanAllFn, /cleanAllInFlight = true;/);
  assert.match(cleanAllFn, /let postedOpDone = false;/);
  assert.match(cleanAllFn, /try \{[\s\S]*?\} finally \{\s*cleanAllInFlight = false;[\s\S]*?if \(!postedOpDone\)/);
  assert.match(cleanAllFn, /const requested = Array\.isArray\(requestedTaskIds\)/);
  assert.match(cleanAllFn, /if \(requested\.size === 0\) \{[\s\S]*?return;\s*\}/);
  assert.match(cleanAllFn, /requested\.has\(j\.taskId\)/);
  assert.doesNotMatch(cleanAllFn, /slice\(0, 4\)/);
  assert.match(cleanAllFn, /!j\.isRunning\s*&&\s*j\.status !== "running"/);
  assert.match(cleanAllFn, /const repoName = job\.repoDir \? path\.basename\(job\.repoDir\) : "repo";/);
  assert.match(cleanAllFn, /const branch = job\.branch \|\| "\(detached\)";/);
  assert.match(cleanAllFn, /`- \$\{repoName\}: \$\{branch\} \(\$\{job\.taskId\}\)`/);
  assert.match(cleanAllFn, /\$\{targets\.join\("\\n"\)\}/);
  assert.match(cleanAllFn, /await runLigongCli\(\["clean", job\.taskId, "--force"\]\)/);
  assert.match(cleanAllFn, /opKey: "cleanAll"/);
  assert.match(extSrc, /result\.diff_scope === "turn_incremental"/);
  assert.match(extSrc, /本轮无新增改动（查看累计变更请运行 ligong review）/);
  assert.match(
    extSrc,
    /if \(!diffText\.trim\(\) && turnIncremental\) \{[\s\S]*?showInformationMessage\([\s\S]*?return;\s*\}/
  );
});

test("cleanAll worktree op always posts opDone and rejects empty task ids", async () => {
  const extSrc = fs.readFileSync(path.join(__dirname, "../src/extension.js"), "utf8");
  const start = extSrc.indexOf("async function executeCleanAllWorktrees(requestedTaskIds)");
  const end = extSrc.indexOf("function handleWebviewMessage(msg)");
  assert.ok(start > 0 && end > start);
  const fnSrc = extSrc.slice(start, end).trim();
  const snap = {
    recentJobs: [
      {
        taskId: "q-1",
        hasPendingWorktree: true,
        isRunning: false,
        status: "completed",
        repoDir: "/tmp/repo",
        branch: "ligong/a",
      },
    ],
  };

  function makeRunner(overrides = {}) {
    const posted = [];
    let readSnapshotCalls = 0;
    const io = {
      readSnapshot: () => {
        readSnapshotCalls += 1;
        return snap;
      },
      render: () => {},
      postToWebviews: (msg) => posted.push(msg),
      runLigongCli: async () => ({}),
      vscode: { window: { showWarningMessage: async () => "全部清理" } },
      ...overrides,
    };
    if (overrides.readSnapshot) {
      io.readSnapshot = (...args) => {
        readSnapshotCalls += 1;
        return overrides.readSnapshot(...args);
      };
    }
    const factory = new Function(
      "readSnapshot",
      "render",
      "postToWebviews",
      "runLigongCli",
      "vscode",
      "path",
      "focusedStreamTaskId",
      `let cleanAllInFlight = false;\n${fnSrc}\nreturn executeCleanAllWorktrees;`
    );
    const run = factory(
      io.readSnapshot,
      io.render,
      io.postToWebviews,
      io.runLigongCli,
      io.vscode,
      path,
      null
    );
    return { run, posted, getReadSnapshotCalls: () => readSnapshotCalls };
  }

  const empty = makeRunner();
  await empty.run();
  assert.equal(empty.getReadSnapshotCalls(), 0);
  assert.equal(empty.posted.length, 1);
  assert.deepEqual(empty.posted[0], {
    type: "opDone",
    ok: true,
    opKey: "cleanAll",
    message: "没有可清理的待处理分支",
  });
  await empty.run([]);
  assert.equal(empty.posted.length, 2);
  assert.equal(empty.getReadSnapshotCalls(), 0);

  const snapThrow = makeRunner({
    readSnapshot: () => {
      throw new Error("snapshot boom");
    },
  });
  await snapThrow.run(["q-1"]);
  assert.equal(snapThrow.posted.length, 1);
  assert.equal(snapThrow.posted[0].type, "opDone");
  assert.equal(snapThrow.posted[0].opKey, "cleanAll");
  assert.equal(snapThrow.posted[0].ok, false);
  assert.match(snapThrow.posted[0].message, /snapshot boom/);

  const warnThrow = makeRunner({
    vscode: {
      window: {
        showWarningMessage: async () => {
          throw new Error("dialog boom");
        },
      },
    },
  });
  await warnThrow.run(["q-1"]);
  assert.equal(warnThrow.posted.length, 1);
  assert.equal(warnThrow.posted[0].type, "opDone");
  assert.equal(warnThrow.posted[0].opKey, "cleanAll");
  assert.equal(warnThrow.posted[0].ok, false);
  assert.match(warnThrow.posted[0].message, /dialog boom/);

  let renderCalls = 0;
  const renderThrow = makeRunner({
    render: () => {
      renderCalls += 1;
      throw new Error("render boom");
    },
  });
  await renderThrow.run(["q-1"]);
  assert.ok(renderCalls >= 1);
  assert.equal(renderThrow.posted.length, 1);
  assert.equal(renderThrow.posted[0].type, "opDone");
  assert.equal(renderThrow.posted[0].opKey, "cleanAll");
  assert.equal(renderThrow.posted[0].ok, false);
  assert.match(renderThrow.posted[0].message, /render boom/);

  const noReplacement = makeRunner({
    readSnapshot: () => ({
      recentJobs: [
        {
          taskId: "q-other",
          hasPendingWorktree: true,
          isRunning: false,
          status: "completed",
        },
      ],
    }),
  });
  await noReplacement.run(["q-missing"]);
  assert.equal(noReplacement.posted.length, 1);
  assert.equal(noReplacement.posted[0].opKey, "cleanAll");
  assert.equal(noReplacement.posted[0].ok, true);
  assert.equal(noReplacement.posted[0].message, "没有可清理的待处理分支");

  const success = makeRunner();
  await success.run(["q-1"]);
  assert.equal(success.posted.length, 1);
  assert.equal(success.posted[0].opKey, "cleanAll");
  assert.equal(success.posted[0].ok, true);
  assert.match(success.posted[0].message, /已清理全部 1 个/);
});

test("mtime caches avoid redundant stats parsing and console stays minimalist", () => {
  const { clearReadCaches, readStatsLedger } = require("../src/state");
  clearReadCaches();

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ligong-cache-test-"));
  const statsFile = path.join(tmp, "stats.jsonl");
  const now = new Date("2026-12-29T12:00:00Z");
  fs.writeFileSync(
    statsFile,
    `${JSON.stringify({ timestamp: now.getTime() / 1000, status: "completed", model: "Auto", turns_completed: 5, worker_tokens_est: 1200 })}\n`,
    "utf8"
  );

  const first = readStatsLedger(statsFile, now);
  const second = readStatsLedger(statsFile, now);
  assert.strictEqual(first, second, "unchanged statsFile should hit mtime+size cache");
  assert.equal(first.today.tasks, 1);

  fs.appendFileSync(
    statsFile,
    `${JSON.stringify({ timestamp: now.getTime() / 1000, status: "completed", model: "Auto", turns_completed: 3, worker_tokens_est: 800 })}\n`,
    "utf8"
  );
  const third = readStatsLedger(statsFile, now);
  assert.notStrictEqual(first, third, "appending to statsFile must invalidate cache");
  assert.equal(third.today.tasks, 2);

  const html = buildStudioHtml("clean-nonce");
  assert.doesNotMatch(html, /id="setupBanner"/);
  assert.doesNotMatch(html, /id="helpToggleBtn"/);
  assert.doesNotMatch(html, /id="helpDrawer"/);
  assert.match(html, /步数触顶/);
  assert.match(html, /无改动止损/);
  assert.match(html, /空闲超时/);

  const extSrc = fs.readFileSync(path.join(__dirname, "../src/extension.js"), "utf8");
  assert.doesNotMatch(extSrc, /createTerminal/);
  assert.match(extSrc, /function buildCliEnv\(\)/);

  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, "../package.json"), "utf8"));
  assert.deepEqual(pkg.extensionKind, ["workspace"]);

  fs.rmSync(tmp, { recursive: true, force: true });
});

test("daily weighted saving percentage, legacy fallback, and full recent history query", () => {
  const { clearReadCaches } = require("../src/state");
  clearReadCaches();
  const sb = makeSandbox();
  try {
    const now = new Date("2026-12-29T16:00:00+08:00");
    const nowSec = Math.floor(now.getTime() / 1000);
    const yesterdaySec = nowSec - 86400;
    const backfillSec = nowSec - 2 * 86400;
    const legacySec = nowSec - 3 * 86400;

    // Today: two tasks with estimated_saved_tokens & estimated_saving_pct
    // Weighted avg: (60k + 40k) / (60k/0.75 + 40k/0.50) = 100k / (80k + 80k) = 62.5% -> 63%
    const statsRows = [
      {
        task_id: "q-today-1",
        model: "Auto",
        status: "completed",
        turns_completed: 20,
        duration_seconds: 60,
        worker_tokens_est: 80000,
        estimated_saved_tokens: 60000,
        estimated_saving_pct: 75,
        timestamp: nowSec - 120,
      },
      {
        task_id: "q-today-2",
        model: "sonus",
        status: "completed",
        turns_completed: 15,
        duration_seconds: 40,
        worker_tokens_est: 50000,
        estimated_saved_tokens: 40000,
        estimated_saving_pct: 50,
        timestamp: nowSec - 60,
      },
      {
        task_id: "q-yest-1",
        model: "Auto",
        status: "completed",
        turns_completed: 30,
        duration_seconds: 90,
        worker_tokens_est: 120000,
        estimated_saved_tokens: 90000,
        estimated_saving_pct: 72,
        timestamp: yesterdaySec,
      },
      {
        task_id: "q-backfill-1",
        model: "Auto",
        status: "completed",
        turns_completed: 28,
        duration_seconds: 75,
        context_usage_ratio: 0.3,
        timestamp: backfillSec,
      },
      {
        task_id: "q-legacy-1",
        model: "Auto",
        status: "completed",
        turns_completed: 25,
        duration_seconds: 80,
        context_usage_ratio: 0.2,
        timestamp: legacySec,
      },
    ];
    fs.writeFileSync(
      sb.statsFile,
      `${statsRows.map((r) => JSON.stringify(r)).join("\n")}\n`,
      "utf8"
    );

    // Backfill source: legacy stats row q-backfill-1 has saving metrics inside runs/<id>/result.json
    const backfillDir = path.join(sb.runsDir, "q-backfill-1");
    fs.mkdirSync(backfillDir, { recursive: true });
    fs.writeFileSync(
      path.join(backfillDir, "result.json"),
      JSON.stringify({
        task_id: "q-backfill-1",
        status: "completed",
        usage: {
          estimated_saved_tokens: 55000,
          estimated_saving_pct: 68,
        },
      }),
      "utf8"
    );
    const backfillTime = new Date(backfillSec * 1000);
    fs.utimesSync(backfillDir, backfillTime, backfillTime);

    // Create 10 recent runs (including 2 issues + 1 pending worktree on an older completed run)
    const repoDir = path.join(sb.root, "repo");
    const wtDir = path.join(sb.root, "wt-pending");
    fs.mkdirSync(repoDir, { recursive: true });
    fs.mkdirSync(wtDir, { recursive: true });

    for (let i = 1; i <= 10; i += 1) {
      const taskId = `q-hist-${String(i).padStart(2, "0")}`;
      const jobDir = path.join(sb.runsDir, taskId);
      fs.mkdirSync(jobDir, { recursive: true });
      const isTimeout = i === 3;
      const isFailed = i === 8;
      const hasWt = i === 9;
      const startedAt = nowSec - (11 - i) * 300;
      fs.writeFileSync(
        path.join(jobDir, "meta.json"),
        JSON.stringify({
          task_id: taskId,
          label: isTimeout ? "fix-auth-spin" : isFailed ? "build-crash" : `task-item-${i}`,
          status: isTimeout ? "timeout" : isFailed ? "failed" : "completed",
          timeout_reason: isTimeout ? "no_edit_spin" : "",
          error: isFailed ? "ECONNREFUSED upstream" : "",
          model: i % 2 === 0 ? "sonus" : "Auto",
          turns_completed: i * 5,
          started_at: startedAt,
          finished_at: startedAt + 30,
          worktree_path: hasWt ? wtDir : null,
          repo_dir: hasWt ? repoDir : null,
          branch: hasWt ? "ligong/pending-check" : null,
        }),
        "utf8"
      );
      const mtime = new Date((startedAt + 30) * 1000);
      fs.utimesSync(jobDir, mtime, mtime);
    }

    // Default paginated view (limit 6)
    const snap6 = readSnapshot({
      env: sb.env,
      homeDir: sb.root,
      nowDate: now,
      nowSec,
      recentLimit: 6,
    });
    assert.equal(snap6.todayStats.savedTokens, 100000);
    assert.equal(snap6.todayStats.savedTasks, 2);
    assert.equal(snap6.todayStats.savingPct, 63);
    assert.equal(formatStatusBarPresentation(snap6).text, "$(zap) Ligong · 均衡协作");
    assert.equal(formatStatusBarPresentation(snap6, true).text, "$(zap) Ligong · 均衡协作 · 省100.0k (63%)");

    assert.equal(snap6.dailyAll.length, 4);
    assert.equal(snap6.dailyAll[0].key, "2026-12-29");
    assert.equal(snap6.dailyAll[0].savingPct, 63);
    assert.equal(snap6.dailyAll[1].key, "2026-12-28");
    assert.equal(snap6.dailyAll[1].savingPct, 72);
    assert.equal(snap6.dailyAll[2].key, "2026-12-27");
    assert.equal(snap6.dailyAll[2].savingPct, 68);
    assert.equal(snap6.dailyAll[2].savedTokens, 55000);
    assert.equal(snap6.dailyAll[3].key, "2026-12-26");
    assert.equal(snap6.dailyAll[3].savingPct, null);
    assert.equal(snap6.dailyAll[3].savedTokens, 0);

    assert.equal(snap6.totalRunsCount, 11);
    assert.equal(snap6.filteredRunsCount, 11);
    assert.equal(snap6.recentJobs.length, 6);
    assert.equal(snap6.pendingWorktrees.length, 1);
    assert.equal(snap6.pendingWorktrees[0].taskId, "q-hist-09");

    // Load all runs
    const snapAll = readSnapshot({
      env: sb.env,
      homeDir: sb.root,
      nowDate: now,
      nowSec,
      recentLimit: 50,
    });
    assert.equal(snapAll.recentJobs.length, 11);

    // Issues filter keeps pendingWorktrees intact even though q-hist-09 is completed
    const snapIssues = readSnapshot({
      env: sb.env,
      homeDir: sb.root,
      nowDate: now,
      nowSec,
      recentLimit: 20,
      recentFilter: "issues",
    });
    assert.equal(snapIssues.totalRunsCount, 11);
    assert.equal(snapIssues.filteredRunsCount, 2);
    assert.deepEqual(
      snapIssues.recentJobs.map((j) => j.taskId).sort(),
      ["q-hist-03", "q-hist-08"]
    );
    assert.equal(snapIssues.pendingWorktrees.length, 1);
    assert.equal(snapIssues.pendingWorktrees[0].taskId, "q-hist-09");

    // Search matches error text across history
    const snapSearch = readSnapshot({
      env: sb.env,
      homeDir: sb.root,
      nowDate: now,
      nowSec,
      recentLimit: 20,
      recentSearch: "econnrefused",
    });
    assert.equal(snapSearch.filteredRunsCount, 1);
    assert.equal(snapSearch.recentJobs[0].taskId, "q-hist-08");
    assert.equal(snapSearch.pendingWorktrees.length, 1);

    // Console HTML checks: valid embedded JS + new controls + pure sidebar (no center panel toggle)
    const sidebarHtml = buildStudioHtml("nonce-side");
    assert.match(sidebarHtml, /id="dayDetailBar"/);
    assert.match(sidebarHtml, /id="statsTabGroup"/);
    assert.match(sidebarHtml, /id="recentFilterGroup"/);
    assert.match(sidebarHtml, /id="recentPager"/);
    assert.doesNotMatch(sidebarHtml, /openPanelBtn|openInPanel/);

    const scriptMatch = sidebarHtml.match(/<script nonce="nonce-side">([\s\S]*?)<\/script>/);
    assert.ok(scriptMatch && scriptMatch[1].length > 0);
    assert.doesNotThrow(() => new Function(scriptMatch[1]));
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("turn_anchor deduplicates Brain turn cost and unmeasured batch_subtask does not inflate savingPct", () => {
  const { clearReadCaches, readStatsLedger } = require("../src/state");
  clearReadCaches();
  const sb = makeSandbox();
  try {
    const now = new Date("2026-12-29T18:00:00+08:00");
    const nowSec = Math.floor(now.getTime() / 1000);
    const rows = [
      // Two tasks launched inside the SAME Brain turn (`conv1:100`):
      // saved = 60k + 40k = 100k; Brain counted ONCE = max(20k, 22k) + (2k + 1k) + 4k = 29k
      // True turn pct = round(100 / 129 * 100) = 78% (NOT double-counted 62%)
      {
        task_id: "q-t1",
        model: "Auto",
        status: "completed",
        turns_completed: 30,
        worker_tokens_est: 62000,
        boundary_tokens_est: 2000,
        brain_turn_tokens: 20000,
        brain_turn_est_tokens: 26000,
        brain_turn_share_tokens: 17400,
        estimated_saved_tokens: 60000,
        estimated_saving_pct: 70,
        offload_scope: "batch_turn",
        turn_anchor: "conv1:100",
        timestamp: nowSec - 120,
      },
      {
        task_id: "q-t2",
        model: "Sonus",
        status: "completed",
        turns_completed: 25,
        worker_tokens_est: 41000,
        boundary_tokens_est: 1000,
        brain_turn_tokens: 22000,
        brain_turn_est_tokens: 27000,
        brain_turn_share_tokens: 11600,
        estimated_saved_tokens: 40000,
        estimated_saving_pct: 60,
        offload_scope: "batch_turn",
        turn_anchor: "conv1:100",
        timestamp: nowSec - 100,
      },
      // Legacy unmeasured batch_subtask with raw 96% must add savedTokens but NOT inflate pct
      {
        task_id: "q-legacy-sub",
        model: "Auto",
        status: "completed",
        turns_completed: 20,
        worker_tokens_est: 52000,
        estimated_saved_tokens: 50000,
        estimated_saving_pct: 96,
        offload_scope: "batch_subtask",
        timestamp: nowSec - 60,
      },
    ];
    fs.writeFileSync(
      sb.statsFile,
      `${rows.map((r) => JSON.stringify(r)).join("\n")}\n`,
      "utf8"
    );
    const ledger = readStatsLedger(sb.statsFile, now, sb.runsDir);
    assert.equal(ledger.today.savedTokens, 150000);
    assert.equal(ledger.today.savingPct, 78);
    // Per-model breakdown uses proportional share: Auto = 60/(60+17.4)=78%, Sonus = 40/(40+11.6)=78%
    const autoModel = ledger.today.byModel.find((m) => m.model === "Auto");
    const sonusModel = ledger.today.byModel.find((m) => m.model === "Sonus");
    assert.equal(autoModel.savingPct, 78);
    assert.equal(sonusModel.savingPct, 78);
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("pending worktrees use fixed unfiltered scan slice and ignore orphaned repo dirs", () => {
  const { clearReadCaches } = require("../src/state");
  clearReadCaches();
  const sb = makeSandbox();
  try {
    const now = new Date("2026-12-29T16:00:00+08:00");
    const nowSec = Math.floor(now.getTime() / 1000);
    const repoDir = path.join(sb.root, "repo");
    const wtValid = path.join(sb.root, "wt-valid");
    const wtAncient = path.join(sb.root, "wt-ancient");
    const wtOrphan = path.join(sb.root, "wt-orphan");
    fs.mkdirSync(repoDir, { recursive: true });
    fs.mkdirSync(wtValid, { recursive: true });
    fs.mkdirSync(wtAncient, { recursive: true });
    fs.mkdirSync(wtOrphan, { recursive: true });

    const total = PENDING_WORKTREE_SCAN_LIMIT + 8;
    for (let i = 1; i <= total; i += 1) {
      const taskId = `q-scan-${String(i).padStart(2, "0")}`;
      const jobDir = path.join(sb.runsDir, taskId);
      fs.mkdirSync(jobDir, { recursive: true });
      const startedAt = nowSec - i * 600;
      const hasWt = i === 3 || i === 15 || i === 2;
      const worktreePath = i === 3 ? wtValid : i === 15 ? wtAncient : i === 2 ? wtOrphan : null;
      const jobRepoDir = i === 2 ? path.join(sb.root, "missing-repo") : repoDir;
      fs.writeFileSync(
        path.join(jobDir, "meta.json"),
        JSON.stringify({
          task_id: taskId,
          label: `scan-task-${i}`,
          status: i === 5 ? "failed" : "completed",
          error: i === 5 ? "ECONNREFUSED scan" : "",
          model: "Auto",
          turns_completed: 3,
          started_at: startedAt,
          finished_at: startedAt + 30,
          worktree_path: worktreePath,
          repo_dir: hasWt ? jobRepoDir : null,
          branch: hasWt ? `ligong/scan-${i}` : null,
        }),
        "utf8"
      );
      const mtime = new Date((startedAt + 30) * 1000);
      fs.utimesSync(jobDir, mtime, mtime);
    }

    const baseOpts = { env: sb.env, homeDir: sb.root, nowDate: now, nowSec };
    const snap6 = readSnapshot({ ...baseOpts, recentLimit: 6 });
    const snap500 = readSnapshot({ ...baseOpts, recentLimit: 500 });
    const snapIssues = readSnapshot({ ...baseOpts, recentLimit: 500, recentFilter: "issues" });
    const snapSearch = readSnapshot({ ...baseOpts, recentLimit: 500, recentSearch: "q-scan-15" });

    assert.deepEqual(
      snap6.pendingWorktrees.map((j) => j.taskId),
      ["q-scan-03"],
      "only in-limit worktrees with existing repo_dir are pending"
    );
    assert.equal(snapIssues.pendingWorktrees.length, 1);
    assert.equal(snapSearch.recentJobs[0].taskId, "q-scan-15");

    const ids = (snap) => snap.pendingWorktrees.map((j) => j.taskId).sort();
    const expectedIds = ids(snap6);
    for (const snap of [snap500, snapIssues, snapSearch]) {
      assert.deepEqual(ids(snap), expectedIds);
      assert.equal(
        JSON.stringify(snap.pendingWorktrees),
        JSON.stringify(snap6.pendingWorktrees),
        "pendingWorktrees must be identical across limit/filter/search"
      );
    }

    const oldJob = snap500.recentJobs.find((j) => j.taskId === "q-scan-15");
    assert.ok(oldJob, "limit 500 still lists ancient run in recentJobs");
    assert.equal(oldJob.hasPendingWorktree, false);
    const orphanJob = snap500.recentJobs.find((j) => j.taskId === "q-scan-02");
    assert.equal(orphanJob.hasPendingWorktree, false);
    const validJob = snap500.recentJobs.find((j) => j.taskId === "q-scan-03");
    assert.equal(validJob.hasPendingWorktree, true);

    // Frontend never auto-expands recent limit to 20 on filter/search changes
    const html = buildStudioHtml("nonce-filter");
    const scriptMatch = html.match(/<script nonce="nonce-filter">([\s\S]*?)<\/script>/);
    assert.ok(scriptMatch && scriptMatch[1].length > 0);
    const script = scriptMatch[1];
    assert.doesNotMatch(script, /Math\.max\(recentLimit,\s*20\)/);
    assert.doesNotMatch(script, /recentFilter\s*===\s*['"]issues['"]\s*\?\s*20/);
    assert.match(script, /pushRecentQuery\(\{ filter: recentFilter, limit: 6 \}\)/);
    assert.match(script, /pushRecentQuery\(\{ search: val, limit: 6 \}\)/);
    assert.match(script, /pushRecentQuery\(\{ search: '', limit: 6 \}\)/);
  } finally {
    fs.rmSync(sb.root, { recursive: true, force: true });
  }
});

test("hover markdown escapes tilde characters so GFM never renders strikethrough", () => {
  const extSrc = fs.readFileSync(path.join(__dirname, "../src/extension.js"), "utf8");
  const start = extSrc.indexOf("function escapeMd(text)");
  const end = extSrc.indexOf("function makeNonce()");
  assert.ok(start > 0 && end > start);

  class FakeMarkdownString {
    constructor() {
      this.value = "";
    }
    appendMarkdown(s) {
      this.value += s;
    }
  }
  const makeBuilder = new Function(
    "vscode",
    "formatTokenShort",
    "formatDurationShort",
    `${extSrc.slice(start, end)}\nreturn buildHoverMarkdown;`
  );
  const buildHoverMarkdown = makeBuilder(
    { MarkdownString: FakeMarkdownString },
    formatTokenShort,
    formatDurationShort
  );
  const md = buildHoverMarkdown({
    enabled: true,
    profile: "eco",
    effectiveProfile: "eco",
    todayStats: { tasks: 23, savedTasks: 20, savedTokens: 1_100_000, savingPct: 65, contextTokens: 1_200_000 },
    allTimeStats: { tasks: 400, contextTokens: 18_100_000 },
    activeJobs: [],
    pendingWorktrees: [],
    recentJobs: [
      {
        taskId: "q-1",
        label: "fix-recent-filter-ui",
        model: "Auto",
        status: "completed",
        turns: 30,
        durationSeconds: 82,
        offloadHint: "本轮省 ~28.2k tok (~60%)",
        progressFile: "/tmp/p.md",
      },
    ],
  });
  assert.doesNotMatch(md.value, /(?<!\\)~/, `unescaped tilde found in:\n${md.value}`);
  assert.match(md.value, /\\~1\.1M/);
  assert.match(md.value, /\\~65%/);
  assert.match(md.value, /\\~18\.1M/);
  assert.match(md.value, /本轮省 \\~28\.2k tok \(\\~60%\)/);
});

test("studio job popover replaces native title tooltips on active cards and recent rows", () => {
  const html = buildStudioHtml("nonce-tip");
  assert.match(html, /id="jobTip"/);
  assert.match(html, /data-tip-id=/);
  assert.match(html, /\.job-tip\s*\{/);
  assert.match(html, /\.job-tip\.show\s*\{/);

  const watchCardLine = html.match(/data-watch-card=[^\n]*/);
  assert.ok(watchCardLine);
  assert.doesNotMatch(watchCardLine[0], /\btitle=/);
  const streamRowLine = html.match(/data-stream-row=[^\n]*/);
  assert.ok(streamRowLine);
  assert.doesNotMatch(streamRowLine[0], /\btitle=/);

  const scriptMatch = html.match(/<script nonce="nonce-tip">([\s\S]*?)<\/script>/);
  assert.ok(scriptMatch && scriptMatch[1].length > 0);
  assert.doesNotThrow(() => new Function(scriptMatch[1]));
});
