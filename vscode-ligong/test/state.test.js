"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const {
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
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong");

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
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong · 39.0k");

    fs.writeFileSync(sb.stateFile, JSON.stringify({ enabled: true, profile: "eco" }), "utf8");
    snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowDate: now });
    assert.equal(snap.effectiveProfile, "eco");
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong · 力工优先 · 39.0k");

    fs.writeFileSync(sb.stateFile, JSON.stringify({ enabled: true, profile: "heavy" }), "utf8");
    snap = readSnapshot({ env: sb.env, homeDir: sb.root, nowDate: now });
    assert.equal(snap.effectiveProfile, "heavy");
    assert.equal(formatStatusBarPresentation(snap).text, "$(zap) Ligong · 主优先 · 39.0k");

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

test("mtime caches avoid redundant stats parsing and console includes setup/doctor controls", () => {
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

  const html = buildStudioHtml("setup-nonce");
  assert.doesNotMatch(html, /id="setupBanner"/);
  assert.match(html, /id="helpToggleBtn"/);
  assert.match(html, /class="drawer hidden" id="helpDrawer"/);
  assert.match(html, /id="helpCopyAiBtn"/);
  assert.match(html, /id="setupWizardBtn"/);
  assert.match(html, /id="runDoctorBtn"/);
  assert.match(html, /id="openDocsBtn"/);

  const extSrc = fs.readFileSync(path.join(__dirname, "../src/extension.js"), "utf8");
  assert.match(extSrc, /ligong\.setupWizard/);
  assert.match(extSrc, /ligong\.runDoctor/);
  assert.match(extSrc, /copyAiInstallPrompt/);
  assert.match(extSrc, /detectConfiguredBrains/);
  assert.doesNotMatch(extSrc, /createTerminal/);

  fs.rmSync(tmp, { recursive: true, force: true });
});
