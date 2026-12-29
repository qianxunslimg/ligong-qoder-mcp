"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

const CONTEXT_WINDOW_TOKENS = 128000;
const TOKENS_PER_WORKER_TOOL_CALL = 650;
const TASK_ID_RE = /^[A-Za-z0-9._-]+$/;

const QODER_MODEL_PRESETS = [
  { id: "Auto", tag: "自动路由 (默认)" },
  { id: "Fast", tag: "极速响应" },
  { id: "DeepSeek-Flash", tag: "高速编码" },
  { id: "Qwen4-Max", tag: "均衡全能" },
  { id: "Ultimate", tag: "深度推理" },
  { id: "Efficient", tag: "轻量高效" },
  { id: "DeepSeek-V4-Pro", tag: "代码推理" },
  { id: "Kimi-K3.1-Pro", tag: "长上下文" },
  { id: "GLM-5.4", tag: "均衡编码" },
  { id: "Sonus", tag: "深度分析" },
  { id: "Cantus", tag: "快速执行" },
  { id: "Qwen3.8-Max", tag: "Qwen 3.8 Max" },
  { id: "Qwen3.8-Flash", tag: "Qwen 3.8 Flash" },
  { id: "GLM-5.3", tag: "GLM 5.3" },
  { id: "GLM-5.3-Flash", tag: "GLM 5.3 Flash" },
  { id: "MiniMax-M4", tag: "MiniMax M4" },
  { id: "MiniMax-M3.1-Flash", tag: "MiniMax Flash" },
  { id: "Step-5", tag: "Step 5" },
  { id: "MiMo-V2.6-Pro", tag: "MiMo V2.6 Pro" },
];

const EFFORT_OPTIONS = [
  { id: "auto", label: "auto" },
  { id: "max", label: "max" },
  { id: "xhigh", label: "xhigh" },
  { id: "high", label: "high" },
  { id: "medium", label: "med" },
  { id: "low", label: "low" },
];

function resolvePaths(env = process.env, homeDir = os.homedir()) {
  const xdgConfig = (env.XDG_CONFIG_HOME || "").trim();
  const xdgCache = (env.XDG_CACHE_HOME || "").trim();
  const cacheBase = xdgCache || path.join(homeDir, ".cache");
  const stateFile = (env.LIGONG_STATE_FILE || "").trim()
    || path.join(xdgConfig || path.join(homeDir, ".config"), "ligong", "state.json");
  const runsDir = (env.LIGONG_RUNS_DIR || "").trim()
    || path.join(cacheBase, "ligong", "runs");
  const statsFile = (env.LIGONG_STATS_FILE || "").trim()
    || path.join(cacheBase, "ligong", "stats.jsonl");
  const modelsCacheFile = (env.LIGONG_MODELS_CACHE_FILE || "").trim()
    || path.join(cacheBase, "ligong", "models_cache.json");
  const codexHome = (env.CODEX_HOME || "").trim() || path.join(homeDir, ".codex");
  return { stateFile, runsDir, statsFile, modelsCacheFile, codexHome, homeDir };
}

function readJsonSafe(filePath) {
  try {
    if (!fs.existsSync(filePath)) return null;
    return JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch {
    return null;
  }
}

function atomicWriteJson(filePath, obj) {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const tmp = path.join(dir, `.tmp-${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}`);
  try {
    fs.writeFileSync(tmp, JSON.stringify(obj, null, 2) + "\n", { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, filePath);
  } finally {
    try {
      if (fs.existsSync(tmp)) fs.unlinkSync(tmp);
    } catch {
      // ignore cleanup error
    }
  }
}

function isPidAlive(pid) {
  const n = Number(pid);
  if (!Number.isInteger(n) || n <= 0) return false;
  try {
    process.kill(n, 0);
    return true;
  } catch (err) {
    return Boolean(err && err.code === "EPERM");
  }
}

function formatTokenShort(tokens) {
  const n = Math.max(0, Math.round(Number(tokens) || 0));
  if (n >= 1_000_000) return `${(Math.round(n / 100_000) / 10).toFixed(1)}M`;
  if (n >= 1_000) return `${(Math.round(n / 100) / 10).toFixed(1)}k`;
  return String(n);
}

function formatDurationShort(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  if (m < 60) return rem > 0 ? `${m}m${rem}s` : `${m}m`;
  const h = Math.floor(m / 60);
  return `${h}h${m % 60}m`;
}

// Coarse minute-granularity duration for tooltips so hover popovers NEVER flicker every second!
function formatDurationCoarse(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return "<1m";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  return `${Math.floor(m / 60)}h${m % 60}m`;
}

function cleanActivity(raw) {
  if (!raw || typeof raw !== "string") return "Initializing…";
  let s = raw.replace(/\s+/g, " ").trim();
  s = s.replace(/^turn\s+\d+:\s*/i, "");
  if (s.startsWith("tool:")) s = s.slice(5).trim();
  else if (s.startsWith("thinking:")) s = `Thinking · ${s.slice(9).trim()}`;
  else if (s.startsWith("text:")) s = s.slice(5).trim();
  return s.length > 76 ? `${s.slice(0, 75)}…` : s;
}

const DELEGATION_PROFILES = [
  { id: "heavy", label: "主模型优先", desc: "日常开发直做 · 仅大日志与跨仓审计交 Ligong（编码省 ~30–45%）" },
  { id: "balanced", label: "均衡协作", desc: "方案、小改与验收留主模型 · 重开发与审计交 Ligong（编码省 ~50–65%）" },
  { id: "eco", label: "力工优先", desc: "主模型专注决策与看 Diff · 重读写与长文档全交 Ligong（编码省 ~65–80%）" },
  { id: "off", label: "已暂停", desc: "暂停自动委派 · 全部任务由主模型直连处理" },
];
const VALID_ACTIVE_PROFILES = new Set(["heavy", "balanced", "eco"]);

function readWorkerPreferences(stateFile) {
  const data = readJsonSafe(stateFile) || {};
  const enabled = data.enabled !== false;
  const rawProfile = String(data.profile || "").trim().toLowerCase();
  const profile = VALID_ACTIVE_PROFILES.has(rawProfile) ? rawProfile : "balanced";
  const effectiveProfile = enabled ? profile : "off";
  const defaultBackend = String(data.default_backend || "qoder").trim().toLowerCase() === "codex"
    ? "codex"
    : "qoder";
  const qoderModel = String(data.default_model || "").trim() || "Auto";
  const qoderEffort = String(data.default_reasoning_effort || "").trim() || "auto";
  const codexModel = String(data.codex_model || "").trim();
  const codexEffort = String(data.codex_reasoning_effort || "").trim() || "high";
  const activeModel = defaultBackend === "codex" ? (codexModel || "Codex Default") : qoderModel;
  const activeEffort = defaultBackend === "codex" ? codexEffort : qoderEffort;

  return {
    enabled,
    mode: enabled ? "on" : "off",
    profile,
    effectiveProfile,
    defaultBackend,
    qoderModel,
    qoderEffort,
    codexModel,
    codexEffort,
    activeModel,
    activeEffort,
  };
}

function readGlobalMode(stateFile) {
  const prefs = readWorkerPreferences(stateFile);
  return { enabled: prefs.enabled, mode: prefs.mode };
}

function writeWorkerPreferences(stateFile, patch = {}) {
  const existing = readJsonSafe(stateFile);
  const merged = existing && typeof existing === "object" && !Array.isArray(existing)
    ? { ...existing }
    : {};
  if (merged.enabled === undefined) merged.enabled = true;

  if (patch.reset) {
    delete merged.default_backend;
    delete merged.default_model;
    delete merged.default_reasoning_effort;
    delete merged.codex_model;
    delete merged.codex_reasoning_effort;
  } else {
    let targetBackend = String(
      patch.backend || merged.default_backend || "qoder"
    ).trim().toLowerCase();
    if (targetBackend !== "codex") targetBackend = "qoder";

    if (patch.backend) {
      merged.default_backend = targetBackend;
    }

    if (patch.model !== undefined) {
      const m = String(patch.model || "").trim();
      if (targetBackend === "codex") {
        if (m) merged.codex_model = m;
        else delete merged.codex_model;
      } else if (m) {
        merged.default_model = m;
      }
    }

    if (patch.effort !== undefined) {
      const eff = String(patch.effort || "").trim();
      if (targetBackend === "codex") {
        if (eff && eff !== "default") merged.codex_reasoning_effort = eff;
        else delete merged.codex_reasoning_effort;
      } else if (eff) {
        merged.default_reasoning_effort = eff;
      }
    }
  }

  merged.updated_at = Math.round(Date.now()) / 1000;
  atomicWriteJson(stateFile, merged);
  return readWorkerPreferences(stateFile);
}

function readCodexLocalModels(codexHome) {
  const found = [];
  const seen = new Set();
  const pushSlug = (slug, tag) => {
    const s = String(slug || "").trim();
    if (!s || seen.has(s)) return;
    seen.add(s);
    found.push({ id: s, label: tag ? `${s}  ·  ${tag}` : s });
  };

  try {
    const cfgPath = path.join(codexHome, "config.toml");
    if (fs.existsSync(cfgPath)) {
      const raw = fs.readFileSync(cfgPath, "utf8");
      const m = raw.match(/^\s*model\s*=\s*"([^"]+)"/m);
      if (m && m[1]) pushSlug(m[1], "config.toml");
    }
  } catch {
    // ignore
  }

  try {
    const cache = readJsonSafe(path.join(codexHome, "models_cache.json"));
    if (cache && Array.isArray(cache.models)) {
      for (const item of cache.models) {
        if (item && typeof item.slug === "string") pushSlug(item.slug, "");
      }
    }
  } catch {
    // ignore
  }

  return found;
}

function readAvailableModels({ modelsCacheFile, codexHome, prefs }) {
  const presetTagMap = new Map(QODER_MODEL_PRESETS.map((p) => [p.id, p.tag]));
  const qoderList = [];
  const seenQoder = new Set();
  const addQoder = (id, tag) => {
    const clean = String(id || "").trim();
    if (!clean || seenQoder.has(clean)) return;
    seenQoder.add(clean);
    const t = tag || presetTagMap.get(clean) || "";
    qoderList.push({ id: clean, label: t ? `${clean}  ·  ${t}` : clean });
  };

  for (const preset of QODER_MODEL_PRESETS) {
    addQoder(preset.id, preset.tag);
  }
  const cachedQoder = readJsonSafe(modelsCacheFile);
  if (cachedQoder && Array.isArray(cachedQoder.models)) {
    for (const m of cachedQoder.models) addQoder(m, "");
  }
  if (prefs && prefs.qoderModel) addQoder(prefs.qoderModel, "当前选择");

  const codexList = [{ id: "", label: "跟随 Codex 默认配置" }];
  const discoveredCodex = readCodexLocalModels(codexHome);
  const seenCodex = new Set([""]);
  for (const item of discoveredCodex) {
    if (!seenCodex.has(item.id)) {
      seenCodex.add(item.id);
      codexList.push(item);
    }
  }
  if (prefs && prefs.codexModel && !seenCodex.has(prefs.codexModel)) {
    codexList.push({ id: prefs.codexModel, label: `${prefs.codexModel}  ·  当前选择` });
  }

  return { qoderModels: qoderList, codexModels: codexList };
}

function saveModelsCache(modelsCacheFile, models) {
  if (!Array.isArray(models) || models.length === 0) return;
  atomicWriteJson(modelsCacheFile, {
    updated_at: Math.round(Date.now()) / 1000,
    models: models.map((m) => String(m || "").trim()).filter(Boolean),
  });
}

function requestGracefulStop(runsDir, taskId) {
  if (!taskId || !TASK_ID_RE.test(taskId)) {
    return { ok: false, error: "无效的任务 ID" };
  }
  const jobDir = path.join(runsDir, taskId);
  try {
    if (!fs.existsSync(jobDir) || fs.lstatSync(jobDir).isSymbolicLink()) {
      return { ok: false, error: `未找到任务目录: ${taskId}` };
    }
    if (fs.existsSync(path.join(jobDir, "result.json"))) {
      return { ok: true, alreadyDone: true, status: "completed" };
    }
    atomicWriteJson(path.join(jobDir, "stop.request"), {
      task_id: taskId,
      requested_at: Math.round(Date.now()) / 1000,
    });
    return { ok: true, status: "stopping" };
  } catch (err) {
    return { ok: false, error: err.message };
  }
}

function entryTokens(obj) {
  const reported = Number(obj.reported_input_tokens || 0) + Number(obj.reported_output_tokens || 0);
  const toolFloor = Number(obj.tool_calls_completed || 0) * TOKENS_PER_WORKER_TOOL_CALL;
  const ratioEst = Number(obj.context_usage_ratio || 0) > 0
    ? Math.round(Number(obj.context_usage_ratio) * CONTEXT_WINDOW_TOKENS)
    : 0;
  const fallback = Number(obj.estimated_prompt_tokens || 0) + Number(obj.estimated_output_tokens || 0);
  return reported > 0 ? reported : Math.max(ratioEst, toolFloor, fallback);
}

function localDateKey(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function makeBucket() {
  return {
    tasks: 0,
    completed: 0,
    timeouts: 0,
    failed: 0,
    turns: 0,
    toolCalls: 0,
    durationSeconds: 0,
    contextTokens: 0,
    _models: new Map(),
  };
}

function accumulateBucket(bucket, obj, ctx, turns, tools, durSec) {
  bucket.tasks += 1;
  if (obj.status === "completed") bucket.completed += 1;
  else if (obj.status === "timeout") bucket.timeouts += 1;
  else bucket.failed += 1;
  bucket.turns += turns;
  bucket.toolCalls += tools;
  bucket.durationSeconds += durSec;
  bucket.contextTokens += ctx;

  const modelName = String(obj.model || "Auto").trim() || "Auto";
  let mRec = bucket._models.get(modelName);
  if (!mRec) {
    mRec = {
      model: modelName,
      tasks: 0,
      completed: 0,
      timeouts: 0,
      turns: 0,
      durationSeconds: 0,
      contextTokens: 0,
    };
    bucket._models.set(modelName, mRec);
  }
  mRec.tasks += 1;
  if (obj.status === "completed") mRec.completed += 1;
  else if (obj.status === "timeout") mRec.timeouts += 1;
  mRec.turns += turns;
  mRec.durationSeconds += durSec;
  mRec.contextTokens += ctx;
}

function finalizeBucket(bucket) {
  const totalCtx = Math.max(1, bucket.contextTokens);
  const byModel = Array.from(bucket._models.values())
    .sort((a, b) => b.contextTokens - a.contextTokens || b.tasks - a.tasks)
    .map((m) => ({
      model: m.model,
      tasks: m.tasks,
      completed: m.completed,
      timeouts: m.timeouts,
      turns: m.turns,
      durationSeconds: Math.round(m.durationSeconds),
      contextTokens: m.contextTokens,
      sharePct: bucket.contextTokens > 0
        ? Math.max(1, Math.round((m.contextTokens / totalCtx) * 100))
        : Math.round((m.tasks / Math.max(1, bucket.tasks)) * 100),
    }));
  return {
    tasks: bucket.tasks,
    completed: bucket.completed,
    timeouts: bucket.timeouts,
    failed: bucket.failed,
    turns: bucket.turns,
    toolCalls: bucket.toolCalls,
    durationSeconds: Math.round(bucket.durationSeconds),
    contextTokens: bucket.contextTokens,
    byModel,
  };
}

let _statsCache = null;
let _runsIndexCache = null;

function clearReadCaches() {
  _statsCache = null;
  _runsIndexCache = null;
}

function readStatsLedger(statsFile, nowDate) {
  const todayKey = localDateKey(nowDate);
  const hourBucket = Math.floor(nowDate.getTime() / 3600000);
  let statsStat = null;
  try {
    statsStat = fs.statSync(statsFile);
  } catch {
    statsStat = null;
  }
  const cacheKey = `${statsFile}|${todayKey}|${hourBucket}|${statsStat ? `${statsStat.mtimeMs}:${statsStat.size}` : "missing"}`;
  if (_statsCache && _statsCache.key === cacheKey) {
    return _statsCache.value;
  }

  const todayRaw = makeBucket();
  const days7Raw = makeBucket();
  const days30Raw = makeBucket();
  const allTimeRaw = makeBucket();

  const dailyBuckets = [];
  const bucketMap = new Map();

  for (let i = 6; i >= 0; i--) {
    const dt = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate() - i);
    const key = localDateKey(dt);
    const label = i === 0 ? "今日" : `${dt.getMonth() + 1}/${dt.getDate()}`;
    const item = { key, label, tasks: 0, turns: 0, contextTokens: 0 };
    dailyBuckets.push(item);
    bucketMap.set(key, item);
  }

  const nowSec = nowDate.getTime() / 1000;
  const cutoff7 = nowSec - 7 * 86400;
  const cutoff30 = nowSec - 30 * 86400;

  if (statsStat) {
    try {
      const raw = fs.readFileSync(statsFile, "utf8");
      for (const line of raw.split("\n")) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        let obj;
        try {
          obj = JSON.parse(trimmed);
        } catch {
          continue;
        }
        if (!obj || typeof obj !== "object") continue;
        const ctx = entryTokens(obj);
        const turns = Number(obj.turns_completed || 0);
        const tools = Number(obj.tool_calls_completed || 0);
        const dur = Number(obj.duration_seconds || 0);

        accumulateBucket(allTimeRaw, obj, ctx, turns, tools, dur);

        if (typeof obj.timestamp === "number") {
          if (obj.timestamp >= cutoff30) {
            accumulateBucket(days30Raw, obj, ctx, turns, tools, dur);
          }
          if (obj.timestamp >= cutoff7) {
            accumulateBucket(days7Raw, obj, ctx, turns, tools, dur);
          }
          const dKey = localDateKey(new Date(obj.timestamp * 1000));
          if (dKey === todayKey) {
            accumulateBucket(todayRaw, obj, ctx, turns, tools, dur);
          }
          const b = bucketMap.get(dKey);
          if (b) {
            b.tasks += 1;
            b.turns += turns;
            b.contextTokens += ctx;
          }
        }
      }
    } catch {
      // ignore transient read errors
    }
  }

  const value = {
    today: finalizeBucket(todayRaw),
    days7: finalizeBucket(days7Raw),
    days30: finalizeBucket(days30Raw),
    allTime: finalizeBucket(allTimeRaw),
    daily7: dailyBuckets,
  };
  _statsCache = { key: cacheKey, value };
  return value;
}

function readJobLiveEvents(runsDir, taskId, maxEvents = 80) {
  if (!taskId || !TASK_ID_RE.test(taskId)) {
    return { taskId: taskId || "", events: [], totalParsed: 0 };
  }
  const evPath = path.join(runsDir, taskId, "events.jsonl");
  if (!fs.existsSync(evPath)) {
    return { taskId, events: [], totalParsed: 0 };
  }

  let chunk = "";
  try {
    const st = fs.statSync(evPath);
    const maxBytes = 256 * 1024;
    if (st.size <= maxBytes) {
      chunk = fs.readFileSync(evPath, "utf8");
    } else {
      const fd = fs.openSync(evPath, "r");
      try {
        const buf = Buffer.alloc(maxBytes);
        const read = fs.readSync(fd, buf, 0, maxBytes, st.size - maxBytes);
        chunk = buf.slice(0, read).toString("utf8");
        const firstNl = chunk.indexOf("\n");
        if (firstNl !== -1) chunk = chunk.slice(firstNl + 1);
      } finally {
        fs.closeSync(fd);
      }
    }
  } catch {
    return { taskId, events: [], totalParsed: 0 };
  }

  const parsed = [];
  const rawLines = chunk.split("\n");
  const completeLines = chunk.endsWith("\n") ? rawLines : rawLines.slice(0, -1);

  for (const line of completeLines) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    let ev;
    try {
      ev = JSON.parse(trimmed);
    } catch {
      continue;
    }
    if (!ev || typeof ev !== "object") continue;
    const tools = Array.isArray(ev.tools) ? ev.tools.map((t) => String(t)).filter(Boolean) : [];
    parsed.push({
      kind: String(ev.kind || "info"),
      turn: ev.turn != null ? Number(ev.turn) : null,
      time: String(ev.time || ""),
      elapsedSeconds: typeof ev.elapsed_seconds === "number" ? Math.round(ev.elapsed_seconds) : null,
      thinking: typeof ev.thinking === "string" ? ev.thinking.trim() : "",
      text: typeof ev.text === "string" ? ev.text.trim() : "",
      tools,
      activity: typeof ev.activity === "string" ? ev.activity.trim() : "",
      status: typeof ev.status === "string" ? ev.status : "",
      error: typeof ev.error === "string" ? ev.error.trim() : "",
      model: typeof ev.model === "string" ? ev.model : "",
      effort: typeof ev.reasoning_effort === "string" ? ev.reasoning_effort : "",
    });
  }

  return {
    taskId,
    events: parsed.slice(-maxEvents),
    totalParsed: parsed.length,
  };
}

function detectConfiguredBrains(homeDir) {
  const home = homeDir || os.homedir();
  const checks = [
    ["Antigravity", path.join(home, ".gemini", "GEMINI.md")],
    ["Codex", path.join(home, ".codex", "AGENTS.md")],
    ["Claude", path.join(home, ".claude", "CLAUDE.md")],
  ];
  const configured = [];
  for (const [label, filePath] of checks) {
    try {
      if (fs.existsSync(filePath)) {
        const text = fs.readFileSync(filePath, "utf8");
        if (text.includes("QODER_WORKER_START")) {
          configured.push(label);
        }
      }
    } catch {
      // ignore unreadable user files
    }
  }
  return configured;
}

function readSnapshot(opts = {}) {
  const nowSec = opts.nowSec || Date.now() / 1000;
  const { stateFile, runsDir, statsFile, modelsCacheFile, codexHome } = resolvePaths(
    opts.env,
    opts.homeDir
  );
  const prefs = readWorkerPreferences(stateFile);
  const catalogs = readAvailableModels({ modelsCacheFile, codexHome, prefs });

  const activeJobs = [];
  const activeDir = path.join(runsDir, ".active");
  const seenIds = new Set();

  if (fs.existsSync(activeDir)) {
    try {
      for (const name of fs.readdirSync(activeDir)) {
        if (!TASK_ID_RE.test(name)) continue;
        const jobDir = path.join(runsDir, name);
        const meta = readJsonSafe(path.join(jobDir, "meta.json"));
        const hasResult = fs.existsSync(path.join(jobDir, "result.json"));
        const pid = meta && (meta.worker_pid || meta.pid);
        if (meta && meta.status === "running" && !hasResult && isPidAlive(pid)) {
          seenIds.add(name);
          activeJobs.push(normalizeJob(name, meta, null, jobDir, nowSec, true));
        }
      }
    } catch {
      // ignore
    }
  }

  activeJobs.sort((a, b) => (b.startedAt || 0) - (a.startedAt || 0));

  const recentJobs = [];
  if (fs.existsSync(runsDir)) {
    try {
      const limit = opts.recentLimit || 8;
      const dirStat = fs.statSync(runsDir);
      const dirKey = `${runsDir}|${dirStat.mtimeMs}:${dirStat.ctimeMs}`;
      let indexed;
      if (_runsIndexCache && _runsIndexCache.key === dirKey) {
        // Refresh only the hottest recent entries so newly finished runs re-sort accurately
        // without re-statting hundreds of historical run directories on every poll.
        const refreshCount = Math.max(24, limit * 3);
        const head = [];
        for (const item of _runsIndexCache.entries.slice(0, refreshCount)) {
          try {
            const st = fs.statSync(item.jobDir);
            head.push({ name: item.name, jobDir: item.jobDir, mtimeMs: st.mtimeMs });
          } catch {
            // directory removed
          }
        }
        head.sort((a, b) => b.mtimeMs - a.mtimeMs);
        indexed = head.concat(_runsIndexCache.entries.slice(refreshCount));
        _runsIndexCache = { key: dirKey, entries: indexed };
      } else {
        indexed = [];
        for (const entry of fs.readdirSync(runsDir, { withFileTypes: true })) {
          if (entry.name.startsWith(".") || !entry.isDirectory()) continue;
          if (!TASK_ID_RE.test(entry.name)) continue;
          const jobDir = path.join(runsDir, entry.name);
          try {
            const st = fs.statSync(jobDir);
            indexed.push({ name: entry.name, jobDir, mtimeMs: st.mtimeMs });
          } catch {
            // ignore
          }
        }
        indexed.sort((a, b) => b.mtimeMs - a.mtimeMs);
        _runsIndexCache = { key: dirKey, entries: indexed };
      }

      const candidates = indexed.filter((item) => !seenIds.has(item.name));
      for (const item of candidates.slice(0, limit)) {
        const meta = readJsonSafe(path.join(item.jobDir, "meta.json"));
        const result = readJsonSafe(path.join(item.jobDir, "result.json"));
        if (!meta && !result) continue;
        recentJobs.push(normalizeJob(item.name, meta, result, item.jobDir, nowSec, false));
      }
    } catch {
      // ignore
    }
  }

  const activeWorktrees = new Set();
  for (const j of activeJobs) {
    if (j.worktreePath) activeWorktrees.add(path.resolve(j.worktreePath));
  }

  const pendingGroups = new Map();
  for (let idx = 0; idx < recentJobs.length; idx += 1) {
    const j = recentJobs[idx];
    if (!j.hasPendingWorktree || !j.worktreePath) continue;
    const wtKey = path.resolve(j.worktreePath);
    if (!pendingGroups.has(wtKey)) pendingGroups.set(wtKey, []);
    pendingGroups.get(wtKey).push({ idx, job: j });
  }
  for (const [wtKey, group] of pendingGroups) {
    if (activeWorktrees.has(wtKey)) {
      for (const { job } of group) job.hasPendingWorktree = false;
      continue;
    }
    let rep = group[0];
    for (const item of group) {
      if ((item.job.startedAt || 0) > (rep.job.startedAt || 0)) rep = item;
    }
    for (const { job } of group) {
      if (job === rep.job) {
        job.hasPendingWorktree = true;
        if (group.length > 1) job.sharedWorktreeCount = group.length;
      } else {
        job.hasPendingWorktree = false;
      }
    }
  }

  const ledger = readStatsLedger(statsFile, opts.nowDate || new Date());

  const streamTargetId = opts.streamTaskId
    || (activeJobs[0] && activeJobs[0].taskId)
    || (recentJobs[0] && recentJobs[0].taskId)
    || null;
  const liveStream = streamTargetId
    ? readJobLiveEvents(runsDir, streamTargetId, opts.maxStreamEvents || 70)
    : null;

  return {
    enabled: prefs.enabled,
    mode: prefs.mode,
    profile: prefs.profile,
    effectiveProfile: prefs.effectiveProfile,
    prefs,
    catalogs,
    effortOptions: EFFORT_OPTIONS,
    activeJobs,
    recentJobs,
    liveStream,
    todayStats: ledger.today,
    days7Stats: ledger.days7,
    days30Stats: ledger.days30,
    allTimeStats: ledger.allTime,
    daily7: ledger.daily7,
    paths: { stateFile, runsDir, statsFile, modelsCacheFile },
  };
}

function readPromptFallback(progressFile) {
  if (!progressFile) return "";
  try {
    if (!fs.existsSync(progressFile)) return "";
    const fd = fs.openSync(progressFile, "r");
    try {
      const buf = Buffer.alloc(1536);
      const bytesRead = fs.readSync(fd, buf, 0, 1536, 0);
      let text = buf.slice(0, bytesRead).toString("utf8");
      const marker = "## Prompt\n\n";
      const start = text.indexOf(marker);
      if (start === -1) return "";
      text = text.slice(start + marker.length);
      const endIdx = text.indexOf("## Live Progress");
      if (endIdx !== -1) text = text.slice(0, endIdx);
      return text.trim().slice(0, 360).trim();
    } finally {
      fs.closeSync(fd);
    }
  } catch {
    return "";
  }
}

function deriveTaskSummary(rawSummary, promptPreview) {
  const raw = String(rawSummary || "").replace(/\s+/g, " ").trim();
  if (raw) return raw;
  const preview = String(promptPreview || "");
  for (const line of preview.split(/\r?\n/)) {
    const cleaned = line
      .trim()
      .replace(/^(?:[-*+]\s+|\d+\.\s+|>\s*)+/, "")
      .replace(/^[#*`_\-\s]+/, "")
      .replace(/`/g, "")
      .replace(/\*\*/g, "")
      .replace(/\s+/g, " ")
      .trim();
    if (!cleaned) continue;
    return cleaned.length > 60 ? `${cleaned.slice(0, 59).trimEnd()}…` : cleaned;
  }
  return "";
}

function normalizeJob(taskId, meta, result, jobDir, nowSec, isRunning) {
  const src = result || meta || {};
  const startedAt = Number((meta && meta.started_at) || src.started_at || nowSec);
  const finishedAt = Number(src.finished_at || (meta && meta.finished_at) || 0);
  const lastEventAt = Number(src.last_event_ts || (meta && meta.last_event_ts) || 0);

  let status = isRunning ? "running" : String(src.status || "completed");
  if (!isRunning && status === "running") {
    const pid = meta && (meta.worker_pid || meta.pid);
    status = pid && isPidAlive(pid) ? "running" : "crashed";
  }

  let endAt = nowSec;
  if (!isRunning && status !== "running") {
    if (finishedAt > 0) {
      endAt = finishedAt;
    } else if (lastEventAt > 0) {
      endAt = lastEventAt;
    } else {
      try {
        endAt = fs.statSync(path.join(jobDir, "meta.json")).mtimeMs / 1000;
      } catch {
        endAt = startedAt;
      }
    }
  }
  const durationSeconds = src.duration_seconds != null
    ? Number(src.duration_seconds)
    : Math.max(0, endAt - startedAt);

  const worktreePath = (meta && meta.worktree_path) || src.worktree_path || null;
  const repoDir = (meta && meta.repo_dir) || src.repo_dir || null;
  const branch = (meta && meta.branch) || src.branch || null;
  const worktreeExists = Boolean(worktreePath && fs.existsSync(worktreePath));
  const usage = (result && result.usage) || {};
  const progressFile = (meta && meta.progress_file) || src.progress_file || path.join(jobDir, "progress.md");

  const metaSummary = typeof (meta && meta.summary) === "string" ? meta.summary.trim() : "";
  const resultSummary = typeof (result && result.summary) === "string" ? result.summary.trim() : "";
  const rawSummary = metaSummary || resultSummary;
  let promptPreview = typeof (meta && meta.prompt_preview) === "string"
    ? meta.prompt_preview.trim()
    : "";
  if (!promptPreview) {
    promptPreview = readPromptFallback(progressFile);
  }
  const summary = rawSummary;
  const label = (meta && meta.label) || src.label || taskId;
  const displayTitle = label;
  const detailParts = [];
  if (rawSummary) detailParts.push(rawSummary);
  if (label !== taskId) detailParts.push(`ID: ${taskId}`);
  if (promptPreview && promptPreview !== rawSummary) detailParts.push(promptPreview);
  const summaryDetail = detailParts.join("\n");

  return {
    taskId,
    label,
    displayTitle,
    status,
    backend: src.backend || (meta && meta.backend) || "qoder",
    model: src.model || (meta && meta.model) || "Auto",
    summary,
    summaryDetail,
    turns: Number(src.turns_completed || (meta && meta.turns_completed) || 0),
    durationSeconds,
    durationCoarse: formatDurationCoarse(durationSeconds),
    lastActivity: cleanActivity((meta && meta.last_activity) || src.last_activity),
    rawActivity: (meta && meta.last_activity) || src.last_activity || "",
    readOnly: Boolean((meta && meta.read_only) || src.read_only),
    detached: Boolean(meta && meta.detached),
    progressFile,
    resultFile: path.join(jobDir, "result.json"),
    repoDir,
    worktreePath,
    branch,
    hasPendingWorktree: !isRunning && worktreeExists && Boolean(repoDir && branch),
    offloadHint: usage.offload_hint || "",
    error: typeof src.error === "string" ? src.error.trim() : (typeof (meta && meta.error) === "string" ? meta.error.trim() : ""),
    startedAt,
  };
}

function computeTooltipSignature(snapshot) {
  return JSON.stringify({
    enabled: snapshot.enabled,
    effectiveProfile: snapshot.effectiveProfile || (snapshot.enabled ? "balanced" : "off"),
    prefs: snapshot.prefs
      ? [snapshot.prefs.defaultBackend, snapshot.prefs.activeModel, snapshot.prefs.activeEffort]
      : null,
    todayTasks: snapshot.todayStats.tasks,
    todayCtx: snapshot.todayStats.contextTokens,
    active: snapshot.activeJobs.map((j) => [j.taskId, j.turns, j.lastActivity, j.durationCoarse]),
    recent: snapshot.recentJobs.slice(0, 4).map((j) => [j.taskId, j.status, j.hasPendingWorktree]),
  });
}

// Clean native Codicon status bar item (matches Antigravity / Codex / GitLens, zero emojis)
function formatStatusBarPresentation(snapshot, showToday = true) {
  const activeCount = snapshot.activeJobs.length;
  if (activeCount > 0) {
    const totalTurns = snapshot.activeJobs.reduce((acc, j) => acc + (j.turns || 0), 0);
    const detail = activeCount === 1
      ? `${totalTurns} 步`
      : `${activeCount} 路 · ${totalTurns} 步`;
    return {
      text: `$(sync~spin) Ligong · ${detail}`,
      tone: "working",
    };
  }

  if (!snapshot.enabled) {
    return {
      text: "$(circle-slash) Ligong · OFF",
      tone: "off",
    };
  }

  const effProfile = snapshot.effectiveProfile || "balanced";
  const profileBadge = effProfile === "eco" ? "力工优先" : effProfile === "heavy" ? "主优先" : "";

  if (showToday && snapshot.todayStats.tasks > 0 && snapshot.todayStats.contextTokens >= 1000) {
    const mid = profileBadge ? `${profileBadge} · ` : "";
    return {
      text: `$(zap) Ligong · ${mid}${formatTokenShort(snapshot.todayStats.contextTokens)}`,
      tone: "on",
    };
  }

  return {
    text: profileBadge ? `$(zap) Ligong · ${profileBadge}` : "$(zap) Ligong",
    tone: "on",
  };
}

module.exports = {
  DELEGATION_PROFILES,
  EFFORT_OPTIONS,
  QODER_MODEL_PRESETS,
  cleanActivity,
  clearReadCaches,
  computeTooltipSignature,
  deriveTaskSummary,
  detectConfiguredBrains,
  readPromptFallback,
  formatDurationCoarse,
  formatDurationShort,
  formatStatusBarPresentation,
  formatTokenShort,
  isPidAlive,
  readAvailableModels,
  readGlobalMode,
  readJobLiveEvents,
  readSnapshot,
  readStatsLedger,
  readWorkerPreferences,
  requestGracefulStop,
  resolvePaths,
  saveModelsCache,
  writeWorkerPreferences,
};
