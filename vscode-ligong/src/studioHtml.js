"use strict";

const { STUDIO_CSS } = require("./studioStyles");

function buildStudioHtml(nonce) {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-${nonce}';" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Ligong Console</title>
<style>${STUDIO_CSS}</style>
</head>
<body>
  <div class="toast" id="toastBar"></div>
  <div class="job-tip hidden" id="jobTip" role="tooltip"></div>

  <div class="stack">
    <!-- 1. Header + Auto-Delegation Switch + Engine Controls -->
    <div class="panel">
      <div class="header-row">
        <div class="brand">
          <div class="logo-box" id="logoBox">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
              <path d="M12 2.4L20.2 7.15V16.85L12 21.6L3.8 16.85V7.15L12 2.4Z" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>
              <path d="M13.1 6.6L8.6 12.6H12.1L10.9 17.4L15.4 11.4H11.9L13.1 6.6Z" fill="currentColor"/>
            </svg>
          </div>
          <div style="min-width:0">
            <div class="brand-name">Ligong</div>
            <div class="brand-sub mono" id="modeSubtitle">Auto · auto</div>
          </div>
        </div>
        <button class="mode-toggle" id="toggleBtn" title="暂停或恢复自动委派">
          <span class="status-dot" id="toggleDot"></span>
          <span id="toggleText">已开启</span>
        </button>
      </div>

      <div class="divider"></div>

      <div class="policy-head">
        <span class="policy-title">分工策略</span>
        <span class="policy-badge" id="policyBadge">委派省 ~40–55%</span>
      </div>
      <div class="balance-track" id="balanceTrack" title="左：主模型占比 · 右：Ligong 分担占比">
        <div class="balance-brain" id="balanceBrain" style="width:40%"></div>
        <div class="balance-worker" id="balanceWorker" style="width:60%"></div>
      </div>
      <div class="profile-bar" id="profileBar" role="radiogroup" aria-label="分工策略">
        <div class="profile-thumb" id="profileThumb"></div>
        <button class="profile-btn" data-profile="heavy" title="主模型优先：日常编码与文档直做，仅大日志与跨仓审计交 Ligong">主模型优先</button>
        <button class="profile-btn active" data-profile="balanced" title="均衡协作：主模型负责方案、小改与验收，重开发与审计交 Ligong">均衡协作</button>
        <button class="profile-btn" data-profile="eco" title="力工优先：主模型专注决策、定方案与看 Diff，其余重活全交 Ligong">力工优先</button>
      </div>
      <div class="policy-desc" id="policyDesc">主模型负责方案、小改与验收，重开发与审计交 Ligong</div>
    </div>

    <!-- 2. Active Worker Queue (inline stream accordion renders under the clicked card) -->
    <div class="panel">
      <div class="sec-head">
        <span class="sec-title">运行队列</span>
        <span class="sec-meta" id="queueMeta">空闲</span>
      </div>
      <div id="activeContainer"></div>
    </div>

    <!-- 3. Pending Worktrees -->
    <div class="panel hidden" id="wtCard">
      <div class="sec-head">
        <span class="sec-title">待处理分支</span>
        <span class="wt-head-actions">
          <span class="sec-meta" id="wtCount">0</span>
          <button class="ghost-btn hidden" id="cleanAllWtBtn">全部清理</button>
        </span>
      </div>
      <div class="list" id="wtList"></div>
    </div>

    <!-- 4. Telemetry & 7-Day Activity -->
    <div class="panel">
      <div class="sec-head">
        <span class="sec-title">用量统计</span>
        <button class="ghost-btn" id="toggleStatsBtn">统计明细</button>
      </div>
      <div class="kpi-grid">
        <div class="kpi-cell" id="kpiTodayCell">
          <div class="kpi-val-row">
            <span class="kpi-num accent" id="kpiTodayTok">0</span>
            <span class="kpi-pct hidden" id="kpiTodayPct"></span>
          </div>
          <div class="kpi-sub" id="kpiTodaySub">今日分担 tok</div>
        </div>
        <div class="kpi-cell">
          <div class="kpi-num" id="kpiTodayTasks">0</div>
          <div class="kpi-sub" id="kpiTodayTurns">今日 0 步</div>
        </div>
        <div class="kpi-cell" id="kpiAllCell">
          <div class="kpi-num" id="kpiAllTok">0</div>
          <div class="kpi-sub" id="kpiAllTasks">累计 0 单</div>
        </div>
      </div>
      <div class="chart-bars" id="barsChart"></div>
      <div class="day-detail hidden" id="dayDetailBar"></div>

      <div class="drawer hidden" id="statsDrawer">
        <div class="ctrl-row">
          <div class="seg" id="statsTabGroup">
            <button class="seg-btn active" data-stats-tab="daily">按日</button>
            <button class="seg-btn" data-stats-tab="model">按模型</button>
          </div>
          <div class="seg" id="statsRangeGroup">
            <button class="seg-btn active" data-range="days7">7天</button>
            <button class="seg-btn" data-range="days30">30天</button>
            <button class="seg-btn" data-range="allTime">全部</button>
          </div>
        </div>
        <div style="display:flex;justify-content:space-between;gap:6px;font-size:10.5px;color:var(--muted)" id="statsSummaryLine"></div>
        <div class="breakdown-list" id="modelBreakdownList"></div>
      </div>
    </div>

    <!-- 5. Recent Runs -->
    <div class="panel">
      <div class="sec-head">
        <span class="sec-title-group">
          <span class="sec-title">最近记录</span>
          <span class="sec-meta" id="recentCount"></span>
        </span>
        <div class="recent-controls">
          <div class="seg" id="recentFilterGroup">
            <button class="seg-btn active" data-recent-filter="all">全部</button>
            <button class="seg-btn" data-recent-filter="issues">异常</button>
          </div>
          <button class="icon-btn sm" id="toggleRecentSearchBtn" title="搜索历史记录">
            <svg width="11" height="11" viewBox="0 0 16 16" fill="none">
              <circle cx="7" cy="7" r="4.8" stroke="currentColor" stroke-width="1.5"/>
              <path d="M10.8 10.8L14 14" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
            </svg>
          </button>
        </div>
      </div>
      <div class="search-row hidden" id="recentSearchWrap">
        <input type="text" class="text-ctrl search-input" id="recentSearchInput" placeholder="搜索任务名、模型、分支或报错…" />
        <button class="ghost-btn hidden" id="clearRecentSearchBtn">清除</button>
      </div>
      <div class="list" id="recentList"></div>
      <div class="pager-bar hidden" id="recentPager">
        <span class="sec-meta" id="recentPagerMeta"></span>
        <div class="btn-pair" id="recentPagerBtns"></div>
      </div>
    </div>
  </div>

<script nonce="${nonce}">
  const vscode = acquireVsCodeApi();
  let currentSnap = null;
  let lastCatalogSig = '';
  let lastActiveListSig = '';
  let lastRecentListSig = '';
  const feedScrollMemo = {};
  let streamOpen = false;
  let selectedStreamTaskId = '';
  let streamFilter = 'all';
  let statsExpanded = false;
  let statsTab = 'daily';
  let statsRange = 'days7';
  let selectedDayKey = '';
  let recentLimit = 6;
  let recentFilter = 'all';
  let recentSearch = '';
  let recentSearchOpen = false;
  let recentSearchTimer = null;
  let savedFlashTimer = null;
  let toastTimer = null;
  const pendingConfirms = new Map();
  const busyJobOps = new Set();
  let cleanAllPending = false;

  function fmtTok(n) {
    n = Math.max(0, Math.round(Number(n) || 0));
    if (n >= 1e6) return (Math.round(n / 1e5) / 10).toFixed(1) + 'M';
    if (n >= 1e3) return (Math.round(n / 100) / 10).toFixed(1) + 'k';
    return String(n);
  }
  function fmtDur(s) {
    s = Math.max(0, Math.round(Number(s) || 0));
    if (s < 60) return s + 's';
    const m = Math.floor(s / 60), r = s % 60;
    if (m < 60) return r > 0 ? (m + 'm' + r + 's') : (m + 'm');
    return Math.floor(m / 60) + 'h' + (m % 60) + 'm';
  }
  function fmtStamp(tsSec) {
    const n = Number(tsSec);
    if (!Number.isFinite(n) || n <= 0) return '';
    const d = new Date(n * 1000);
    const now = new Date();
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    const sameDay = d.getFullYear() === now.getFullYear()
      && d.getMonth() === now.getMonth()
      && d.getDate() === now.getDate();
    if (sameDay) return hh + ':' + mm;
    return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + hh + ':' + mm;
  }
  function esc(s) {
    return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }


  let tipTimer = null;
  let tipAnchor = null;
  let tipTaskId = null;

  function tipStatusText(j) {
    if (!j || j.status === 'completed') return '';
    if (j.status === 'running') return '运行中';
    if (j.status === 'timeout') {
      const map = {
        max_turns: '步数触顶',
        no_edit_spin: '无改动止损',
        idle_timeout: '空闲超时',
        max_runtime: '时长触顶',
      };
      return map[j.timeoutReason] || '超时';
    }
    if (j.status === 'cancelled') return '已取消';
    if (j.status === 'crashed') return '已中断';
    return '失败';
  }

  function tipHeadline(j) {
    const summary = String(j.summary || '').trim();
    if (summary) return summary;
    const joined = String(j.summaryDetail || '').split(/\\r?\\n/).map(function (line) {
      return line.replace(/[#*\\x60]/g, '').replace(/\\s+/g, ' ').trim();
    }).filter(function (line) {
      return line && !/^ID\\s*[:：]/i.test(line);
    }).join(' ').trim();
    const text = joined || String(j.label || '').trim();
    return text.length > 110 ? text.slice(0, 109) + '…' : text;
  }

  function tipHtml(j) {
    const meta = [
      String(j.taskId || ''),
      String(j.model || ''),
      j.readOnly ? '只读' : '隔离',
      tipStatusText(j),
    ].filter(Boolean).map(function (part) {
      return '<span>' + esc(part) + '</span>';
    }).join('');
    const err = (j.status !== 'completed' && j.error) ? String(j.error) : '';
    const errText = err.length > 180 ? err.slice(0, 179) + '…' : err;
    return '<div class="job-tip-title">' + esc(tipHeadline(j)) + '</div>'
      + '<div class="job-tip-meta">' + meta + '</div>'
      + (errText ? '<div class="job-tip-err">' + esc(errText) + '</div>' : '');
  }

  function hideJobTip() {
    if (tipTimer) {
      clearTimeout(tipTimer);
      tipTimer = null;
    }
    tipAnchor = null;
    tipTaskId = null;
    const tipEl = document.getElementById('jobTip');
    if (!tipEl) return;
    tipEl.classList.remove('show');
    tipEl.classList.add('hidden');
  }

  function positionJobTip(tipEl, anchor) {
    const rect = anchor.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const tipW = tipEl.offsetWidth;
    const tipH = tipEl.offsetHeight;
    let left = Math.max(10, rect.left);
    if (left + tipW > vw - 9) left = Math.max(6, vw - 9 - tipW);
    let top = rect.bottom + 6;
    if (top + tipH > vh - 6) top = rect.top - tipH - 6;
    if (top < 6) top = 6;
    tipEl.style.left = left + 'px';
    tipEl.style.top = top + 'px';
  }

  function showJobTip(job, anchor, animate) {
    const tipEl = document.getElementById('jobTip');
    if (!tipEl || !job || !anchor) return;
    tipEl.innerHTML = tipHtml(job);
    tipEl.classList.remove('hidden');
    if (animate !== false) tipEl.classList.remove('show');
    positionJobTip(tipEl, anchor);
    if (animate !== false) void tipEl.offsetHeight;
    tipEl.classList.add('show');
  }

  function findTipJob(taskId) {
    if (!currentSnap) return null;
    const all = (currentSnap.activeJobs || []).concat(currentSnap.recentJobs || []);
    return all.find(function (j) { return j.taskId === taskId; }) || null;
  }

  function syncJobTipAfterRender() {
    if (!tipTaskId) return;
    const nodes = document.querySelectorAll('[data-tip-id]');
    let fresh = null;
    for (let i = 0; i < nodes.length; i++) {
      if (nodes[i].getAttribute('data-tip-id') === tipTaskId) {
        fresh = nodes[i];
        break;
      }
    }
    if (!fresh || (typeof fresh.matches === 'function' && !fresh.matches(':hover'))) {
      hideJobTip();
      return;
    }
    tipAnchor = fresh;
    const tipEl = document.getElementById('jobTip');
    if (tipEl && !tipEl.classList.contains('hidden')) {
      const job = findTipJob(tipTaskId);
      if (job) {
        showJobTip(job, fresh, false);
      } else {
        hideJobTip();
      }
    }
  }

  document.addEventListener('mouseover', function (e) {
    const trigger = e.target && e.target.closest ? e.target.closest('[data-tip-id]') : null;
    if (!trigger) {
      if (tipAnchor) hideJobTip();
      return;
    }
    const taskId = trigger.getAttribute('data-tip-id');
    if (trigger === tipAnchor && taskId === tipTaskId) return;
    if (tipTimer) {
      clearTimeout(tipTimer);
      tipTimer = null;
    }
    tipAnchor = trigger;
    tipTaskId = taskId;
    tipTimer = setTimeout(function () {
      tipTimer = null;
      if (tipTaskId !== taskId) return;
      const anchor = (tipAnchor && document.body.contains(tipAnchor)) ? tipAnchor : null;
      if (!anchor) return;
      const job = findTipJob(taskId);
      if (job) showJobTip(job, anchor, true);
    }, 140);
  });

  document.addEventListener('mouseout', function (e) {
    const from = e.target && e.target.closest ? e.target.closest('[data-tip-id]') : null;
    if (!from) return;
    if (e.relatedTarget && from.contains(e.relatedTarget)) return;
    hideJobTip();
  });

  document.addEventListener('mouseleave', hideJobTip);
  window.addEventListener('blur', hideJobTip);
  document.addEventListener('scroll', hideJobTip, true);
  document.addEventListener('click', hideJobTip, true);

  function showToast(text, isErr) {
    const bar = document.getElementById('toastBar');
    bar.textContent = text;
    bar.classList.toggle('err', Boolean(isErr));
    bar.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => bar.classList.remove('show'), 2600);
  }

  function flashSaved(label) {
    const el = document.getElementById('savedBadge');
    el.textContent = label || '已保存';
    el.classList.add('visible');
    if (savedFlashTimer) clearTimeout(savedFlashTimer);
    savedFlashTimer = setTimeout(() => el.classList.remove('visible'), 1800);
  }

  const PROFILE_META = {
    off: {
      badge: '主模型直连',
      desc: '自动委派已暂停，全部任务由主模型处理（点击上方档位随时恢复）',
      brainPct: 100,
      idx: 1,
    },
    heavy: {
      badge: '委派省 ~20–35%',
      desc: '日常开发与文档由主模型直做，大日志与跨仓审计交 Ligong',
      brainPct: 72,
      idx: 0,
    },
    balanced: {
      badge: '委派省 ~40–55%',
      desc: '主模型负责方案、小改与验收，重开发与审计交 Ligong',
      brainPct: 52,
      idx: 1,
    },
    eco: {
      badge: '委派省 ~55–70%',
      desc: '主模型专注决策、定方案与看 Diff，重读写与长文档全交 Ligong',
      brainPct: 35,
      idx: 2,
    },
  };

  document.getElementById('toggleBtn').addEventListener('click', () => {
    if (currentSnap) {
      currentSnap.enabled = !currentSnap.enabled;
      currentSnap.effectiveProfile = currentSnap.enabled ? (currentSnap.profile || 'balanced') : 'off';
      renderJobViews(currentSnap);
    }
    vscode.postMessage({ type: 'toggleMode' });
  });

  document.getElementById('profileBar').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-profile]');
    if (!btn) return;
    const target = btn.getAttribute('data-profile');
    if (currentSnap) {
      currentSnap.enabled = true;
      currentSnap.profile = target;
      currentSnap.effectiveProfile = target;
      renderJobViews(currentSnap);
    }
    vscode.postMessage({ type: 'setProfile', profile: target });
  });

  document.getElementById('cleanAllWtBtn').addEventListener('click', () => {
    const btn = document.getElementById('cleanAllWtBtn');
    if (!currentSnap || cleanAllPending) return;
    const pendingSource = Array.isArray(currentSnap.pendingWorktrees)
      ? currentSnap.pendingWorktrees
      : (currentSnap.recentJobs || []);
    const visiblePending = pendingSource
      .filter((j) => j.hasPendingWorktree && !j.isRunning && j.status !== 'running')
      .slice(0, 4);
    const taskIds = visiblePending.map((j) => j.taskId);
    if (taskIds.length === 0) return;
    cleanAllPending = true;
    btn.disabled = true;
    vscode.postMessage({ type: 'cleanAllWorktrees', taskIds });
  });

  document.getElementById('toggleStatsBtn').addEventListener('click', () => {
    statsExpanded = !statsExpanded;
    document.getElementById('statsDrawer').classList.toggle('hidden', !statsExpanded);
    document.getElementById('toggleStatsBtn').textContent = statsExpanded ? '收起明细' : '统计明细';
    if (statsExpanded && currentSnap) renderStatsBreakdown(currentSnap);
  });

  document.getElementById('statsTabGroup').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-stats-tab]');
    if (!btn) return;
    statsTab = btn.getAttribute('data-stats-tab') || 'daily';
    document.querySelectorAll('#statsTabGroup .seg-btn').forEach((b) =>
      b.classList.toggle('active', b.getAttribute('data-stats-tab') === statsTab)
    );
    if (currentSnap) renderStatsBreakdown(currentSnap);
  });

  document.getElementById('statsRangeGroup').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-range]');
    if (!btn) return;
    statsRange = btn.getAttribute('data-range');
    document.querySelectorAll('#statsRangeGroup .seg-btn').forEach((b) =>
      b.classList.toggle('active', b.getAttribute('data-range') === statsRange)
    );
    if (currentSnap) renderStatsBreakdown(currentSnap);
  });

  document.getElementById('barsChart').addEventListener('click', (e) => {
    const col = e.target.closest('[data-day-key]');
    if (!col) return;
    selectedDayKey = col.getAttribute('data-day-key') || '';
    if (currentSnap) renderTelemetry(currentSnap);
  });

  function pushRecentQuery(patch) {
    if (patch.limit != null) recentLimit = patch.limit;
    if (patch.filter != null) recentFilter = patch.filter;
    if (patch.search != null) recentSearch = patch.search;
    vscode.postMessage({
      type: 'setRecentQuery',
      limit: recentLimit,
      filter: recentFilter,
      search: recentSearch,
    });
  }

  document.getElementById('recentFilterGroup').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-recent-filter]');
    if (!btn) return;
    const nextFilter = btn.getAttribute('data-recent-filter') || 'all';
    if (nextFilter === recentFilter) return;
    recentFilter = nextFilter;
    document.querySelectorAll('#recentFilterGroup .seg-btn').forEach((b) =>
      b.classList.toggle('active', b.getAttribute('data-recent-filter') === recentFilter)
    );
    pushRecentQuery({ filter: recentFilter, limit: 6 });
  });

  document.getElementById('toggleRecentSearchBtn').addEventListener('click', () => {
    recentSearchOpen = !recentSearchOpen;
    const wrap = document.getElementById('recentSearchWrap');
    const toggleBtn = document.getElementById('toggleRecentSearchBtn');
    const input = document.getElementById('recentSearchInput');
    wrap.classList.toggle('hidden', !recentSearchOpen);
    toggleBtn.classList.toggle('active', recentSearchOpen || recentSearch.length > 0);
    if (recentSearchOpen) {
      input.focus();
    } else {
      input.value = '';
      document.getElementById('clearRecentSearchBtn').classList.add('hidden');
      toggleBtn.classList.toggle('active', false);
      pushRecentQuery({ search: '', limit: 6 });
    }
  });

  document.getElementById('recentSearchInput').addEventListener('input', (e) => {
    const val = String(e.target.value || '').trim();
    document.getElementById('clearRecentSearchBtn').classList.toggle('hidden', !val);
    document.getElementById('toggleRecentSearchBtn').classList.toggle('active', recentSearchOpen || val.length > 0);
    if (recentSearchTimer) clearTimeout(recentSearchTimer);
    recentSearchTimer = setTimeout(() => {
      pushRecentQuery({ search: val, limit: 6 });
    }, 180);
  });

  document.getElementById('clearRecentSearchBtn').addEventListener('click', () => {
    const input = document.getElementById('recentSearchInput');
    input.value = '';
    document.getElementById('clearRecentSearchBtn').classList.add('hidden');
    if (recentSearchTimer) clearTimeout(recentSearchTimer);
    pushRecentQuery({ search: '', limit: 6 });
    input.focus();
  });

  document.getElementById('recentPagerBtns').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-pager]');
    if (!btn || !currentSnap) return;
    const action = btn.getAttribute('data-pager');
    const shown = (currentSnap.recentJobs || []).length;
    const filtered = currentSnap.filteredRunsCount != null ? currentSnap.filteredRunsCount : shown;
    const total = currentSnap.totalRunsCount != null ? currentSnap.totalRunsCount : filtered;
    if (action === 'more') {
      pushRecentQuery({ limit: Math.min(5000, Math.max(recentLimit, shown) + 20) });
    } else if (action === 'all') {
      pushRecentQuery({ limit: Math.min(5000, Math.max(filtered, total, 50)) });
    } else if (action === 'collapse') {
      pushRecentQuery({ limit: 6 });
    }
  });

  function stopButtonHtml(taskId) {
    const key = 'stop:' + taskId;
    const busy = busyJobOps.has(key);
    const confirm = pendingConfirms.has(key);
    const label = busy ? '停止中…' : (confirm ? '确认停止?' : '停止');
    return '<button class="ghost-btn danger' + (confirm ? ' confirm' : '')
      + '" data-stop-job="' + esc(taskId) + '"' + (busy ? ' disabled' : '') + '>' + label + '</button>';
  }

  function inlineStreamHtml(job, isRunning) {
    const tid = esc(job.taskId);
    function pill(f, label) {
      return '<button class="seg-btn' + (streamFilter === f ? ' active' : '')
        + '" data-filter="' + f + '">' + label + '</button>';
    }
    return '<div class="inline-stream" data-inline-stream="' + tid + '">'
      + '<div class="drawer-bar">'
      + '<div class="seg">' + pill('all', '全部') + pill('thought', '思考') + pill('tool', '工具') + '</div>'
      + '<div class="btn-pair">'
      + (isRunning ? stopButtonHtml(job.taskId) : '')
      + '<button class="ghost-btn" data-open-inline-trace="' + esc(job.progressFile)
      + '" title="在编辑器打开 progress.md">Trace</button>'
      + '<button class="ghost-btn" data-close-inline title="关闭事件流">收起</button>'
      + '</div>'
      + '</div>'
      + '<div class="stream-feed" data-stream-feed="' + tid + '"></div>'
      + '</div>';
  }

  function captureFeedScroll() {
    document.querySelectorAll('[data-stream-feed]').forEach(function (feed) {
      const tid = feed.getAttribute('data-stream-feed');
      if (!tid) return;
      feedScrollMemo[tid] = {
        scrollTop: feed.scrollTop,
        atBottom: feed.scrollHeight - feed.scrollTop - feed.clientHeight < 36,
      };
    });
  }

  function renderJobViews(snap) {
    renderHeaderAndQueue(snap);
    renderRecentJobs(snap);
    renderLiveStream(snap);
  }

  function toggleStreamFor(taskId) {
    if (!taskId) return;
    if (streamOpen && selectedStreamTaskId === taskId) {
      streamOpen = false;
    } else {
      streamOpen = true;
      selectedStreamTaskId = taskId;
      vscode.postMessage({ type: 'selectStreamTask', taskId: taskId });
    }
    if (currentSnap) renderJobViews(currentSnap);
  }

  function closeStream() {
    streamOpen = false;
    if (currentSnap) renderJobViews(currentSnap);
  }

  function openStreamFor(taskId) {
    if (!taskId) return;
    streamOpen = true;
    selectedStreamTaskId = taskId;
    vscode.postMessage({ type: 'selectStreamTask', taskId: selectedStreamTaskId });
    if (currentSnap) renderJobViews(currentSnap);
  }

  function triggerTwoClick(btn, key, idleLabel, confirmLabel, busyLabel, runFn) {
    if (busyJobOps.has(key)) return;
    if (!pendingConfirms.has(key)) {
      btn.classList.add('confirm');
      btn.textContent = confirmLabel;
      const tid = setTimeout(function () {
        pendingConfirms.delete(key);
        btn.classList.remove('confirm');
        btn.textContent = idleLabel;
      }, 3000);
      pendingConfirms.set(key, tid);
      return;
    }
    clearTimeout(pendingConfirms.get(key));
    pendingConfirms.delete(key);
    busyJobOps.add(key);
    btn.disabled = true;
    btn.textContent = busyLabel;
    runFn();
  }

  function handleJobAreaClick(e) {
    const filterBtn = e.target.closest('[data-filter]');
    if (filterBtn) {
      streamFilter = filterBtn.getAttribute('data-filter') || 'all';
      document.querySelectorAll('.inline-stream [data-filter]').forEach(function (b) {
        b.classList.toggle('active', b.getAttribute('data-filter') === streamFilter);
      });
      if (currentSnap) renderLiveStream(currentSnap);
      return;
    }
    const closeBtn = e.target.closest('[data-close-inline]');
    if (closeBtn) {
      e.stopPropagation();
      closeStream();
      return;
    }
    const traceBtn = e.target.closest('[data-open-inline-trace],[data-open-trace]');
    if (traceBtn) {
      e.stopPropagation();
      const path = traceBtn.getAttribute('data-open-inline-trace') || traceBtn.getAttribute('data-open-trace');
      if (path) vscode.postMessage({ type: 'openProgress', filePath: path });
      return;
    }
    const progressBtn = e.target.closest('[data-progress-btn]');
    if (progressBtn) {
      e.stopPropagation();
      vscode.postMessage({ type: 'openProgress', filePath: progressBtn.getAttribute('data-progress-btn') });
      return;
    }
    const stopBtn = e.target.closest('[data-stop-job]');
    if (stopBtn) {
      e.stopPropagation();
      const tid = stopBtn.getAttribute('data-stop-job');
      if (!tid) return;
      triggerTwoClick(stopBtn, 'stop:' + tid, '停止', '确认停止?', '停止中…', function () {
        vscode.postMessage({ type: 'stopJobDirect', taskId: tid });
      });
      return;
    }
    const streamBtn = e.target.closest('[data-stream-btn]');
    if (streamBtn) {
      e.stopPropagation();
      toggleStreamFor(streamBtn.getAttribute('data-stream-btn'));
      return;
    }
    const streamRow = e.target.closest('[data-stream-row]');
    if (streamRow) {
      e.stopPropagation();
      toggleStreamFor(streamRow.getAttribute('data-stream-row'));
      return;
    }
    const watchCard = e.target.closest('[data-watch-card]');
    if (watchCard && !e.target.closest('button') && !e.target.closest('[data-inline-stream]')) {
      toggleStreamFor(watchCard.getAttribute('data-watch-card'));
    }
  }

  function bindTwoClickOp(btn, key, idleLabel, confirmLabel, busyLabel, runFn) {
    if (busyJobOps.has(key)) {
      btn.disabled = true;
      btn.textContent = busyLabel;
    } else if (pendingConfirms.has(key)) {
      btn.classList.add('confirm');
      btn.textContent = confirmLabel;
    }
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (busyJobOps.has(key)) return;
      if (!pendingConfirms.has(key)) {
        btn.classList.add('confirm');
        btn.textContent = confirmLabel;
        const tid = setTimeout(() => {
          pendingConfirms.delete(key);
          btn.classList.remove('confirm');
          btn.textContent = idleLabel;
        }, 3000);
        pendingConfirms.set(key, tid);
        return;
      }
      clearTimeout(pendingConfirms.get(key));
      pendingConfirms.delete(key);
      busyJobOps.add(key);
      btn.disabled = true;
      btn.textContent = busyLabel;
      runFn();
    });
  }

  document.getElementById('activeContainer').addEventListener('click', handleJobAreaClick);
  document.getElementById('recentList').addEventListener('click', handleJobAreaClick);
  document.addEventListener('scroll', function (e) {
    const feed = e.target && e.target.closest ? e.target.closest('[data-stream-feed]') : null;
    if (!feed) return;
    const tid = feed.getAttribute('data-stream-feed');
    if (!tid) return;
    feedScrollMemo[tid] = {
      scrollTop: feed.scrollTop,
      atBottom: feed.scrollHeight - feed.scrollTop - feed.clientHeight < 36,
    };
  }, true);

  function renderHeaderAndQueue(snap) {
    const enabled = Boolean(snap.enabled);
    const savedProfile = snap.profile || 'balanced';
    const effProfile = snap.effectiveProfile || (enabled ? savedProfile : 'off');
    const meta = PROFILE_META[effProfile] || PROFILE_META.balanced;
    const activeModel = snap.prefs ? snap.prefs.activeModel : 'Auto';
    const activeEff = snap.prefs ? snap.prefs.activeEffort : 'auto';

    document.getElementById('logoBox').classList.toggle('off', !enabled);
    document.getElementById('modeSubtitle').textContent = enabled
      ? (activeModel + ' · ' + activeEff)
      : '自动委派已暂停';

    const btn = document.getElementById('toggleBtn');
    const dot = document.getElementById('toggleDot');
    btn.classList.toggle('off', !enabled);
    dot.className = enabled ? 'status-dot' : 'status-dot muted';
    document.getElementById('toggleText').textContent = enabled ? '已开启' : '已暂停';

    const badgeEl = document.getElementById('policyBadge');
    badgeEl.textContent = meta.badge;
    badgeEl.className = 'policy-badge' + (effProfile !== 'balanced' ? (' ' + effProfile) : '');

    const track = document.getElementById('balanceTrack');
    track.className = 'balance-track' + (effProfile !== 'balanced' ? (' ' + effProfile) : '');
    document.getElementById('balanceBrain').style.width = meta.brainPct + '%';
    document.getElementById('balanceWorker').style.width = (100 - meta.brainPct) + '%';

    const bar = document.getElementById('profileBar');
    bar.classList.toggle('paused', !enabled);
    const thumb = document.getElementById('profileThumb');
    const thumbIdx = (PROFILE_META[savedProfile] || PROFILE_META.balanced).idx;
    thumb.style.transform = 'translateX(' + (thumbIdx * 100) + '%)';
    thumb.className = 'profile-thumb' + (enabled ? (savedProfile !== 'balanced' ? (' ' + savedProfile) : '') : ' off');

    document.querySelectorAll('#profileBar .profile-btn').forEach((b) => {
      b.classList.toggle('active', enabled && b.getAttribute('data-profile') === effProfile);
    });
    document.getElementById('policyDesc').textContent = meta.desc;

    const qMeta = document.getElementById('queueMeta');
    const container = document.getElementById('activeContainer');
    const active = snap.activeJobs || [];
    const nowSec = Date.now() / 1000;

    if (active.length === 0) {
      qMeta.className = 'sec-meta';
      qMeta.textContent = '0 运行中';
      const idleSig = 'idle|' + activeModel + '|' + activeEff;
      if (lastActiveListSig !== idleSig) {
        lastActiveListSig = idleSig;
        container.innerHTML = '<div class="idle-bar">'
          + '<span>当前空闲</span>'
          + '<span class="mono" style="font-size:11px">' + esc(activeModel) + ' · ' + esc(activeEff) + '</span>'
          + '</div>';
      }
      return;
    }

    qMeta.className = 'sec-meta live';
    qMeta.textContent = active.length + ' 路运行中';
    const activeWatching = streamOpen && active.some(function (j) { return j.taskId === selectedStreamTaskId; })
      ? selectedStreamTaskId : '';
    const activeSig = JSON.stringify({
      items: active.map(function (job) {
        return [
          job.taskId, job.label, job.displayTitle, job.model, job.readOnly, job.turns,
          job.lastActivity, job.summary, job.status,
          busyJobOps.has('stop:' + job.taskId) ? 1 : 0,
          pendingConfirms.has('stop:' + job.taskId) ? 1 : 0,
        ];
      }),
      watching: activeWatching,
    });
    if (activeSig === lastActiveListSig) {
      container.querySelectorAll('[data-started]').forEach(function (el, idx) {
        const job = active[idx];
        if (!job) return;
        const liveSec = Math.max(0, nowSec - (job.startedAt || nowSec));
        el.textContent = job.turns + ' 步 · ' + fmtDur(liveSec);
      });
      return;
    }
    lastActiveListSig = activeSig;
    captureFeedScroll();

    container.innerHTML = '<div class="active-list">' + active.map(function (job) {
      const liveSec = Math.max(0, nowSec - (job.startedAt || nowSec));
      const modeTag = job.readOnly ? '只读' : '隔离';
      const isWatching = streamOpen && selectedStreamTaskId === job.taskId;
      return '<div class="active-wrap">'
        + '<div class="active-card' + (isWatching ? ' watching' : '')
        + '" data-watch-card="' + esc(job.taskId) + '" data-tip-id="' + esc(job.taskId) + '">'
        + '<div class="active-top">'
        + '<div class="active-id">'
        + '<span class="status-dot pulse"></span>'
        + '<span class="name mono">' + esc(job.label) + '</span>'
        + '<span class="tag">' + modeTag + '</span>'
        + '<span class="tag">' + esc(job.model) + '</span>'
        + '</div>'
        + '<span class="sec-meta" data-started="' + job.startedAt + '">'
        + job.turns + ' 步 · ' + fmtDur(liveSec) + '</span>'
        + '</div>'
        + '<div class="active-step">' + esc(job.lastActivity) + '</div>'
        + '<div class="active-foot">'
        + '<span style="font-size:10.5px;color:var(--muted)">点击展开实时事件流</span>'
        + '<div class="btn-pair">'
        + '<button class="ghost-btn" data-open-trace="' + esc(job.progressFile) + '">Trace</button>'
        + stopButtonHtml(job.taskId)
        + '</div>'
        + '</div>'
        + '</div>'
        + (isWatching ? inlineStreamHtml(job, true) : '')
        + '</div>';
    }).join('') + '</div>';
  }

  function renderLiveStream(snap) {
    if (!streamOpen || !selectedStreamTaskId) return;
    const allJobs = (snap.activeJobs || []).concat(snap.recentJobs || []);
    if (allJobs.length === 0) return;
    const job = allJobs.find(function (j) { return j.taskId === selectedStreamTaskId; });
    if (!job) return;
    let feed = null;
    document.querySelectorAll('[data-stream-feed]').forEach(function (el) {
      if (el.getAttribute('data-stream-feed') === selectedStreamTaskId) feed = el;
    });
    if (!feed) return;

    const stream = snap.liveStream && snap.liveStream.taskId === selectedStreamTaskId
      ? snap.liveStream
      : null;
    const evs = (stream && stream.events) || [];
    const filtered = evs.filter(function (ev) {
      if (streamFilter === 'thought') return Boolean(ev.thinking);
      if (streamFilter === 'tool') return ev.tools && ev.tools.length > 0;
      return true;
    });
    const lastEv = evs.length ? evs[evs.length - 1] : null;
    const renderSig = selectedStreamTaskId + '|' + streamFilter + '|' + evs.length + '|'
      + (lastEv ? (lastEv.turn + ':' + lastEv.time + ':' + lastEv.kind) : '');
    if (feed.dataset.sig === renderSig) return;

    const hasLiveDom = Boolean(feed.dataset.sig);
    const memo = feedScrollMemo[selectedStreamTaskId];
    const wasAtBottom = hasLiveDom
      ? (feed.scrollHeight - feed.scrollTop - feed.clientHeight < 36)
      : (memo ? memo.atBottom : true);
    const savedTop = hasLiveDom ? feed.scrollTop : (memo ? memo.scrollTop : 0);
    feed.dataset.sig = renderSig;

    if (filtered.length === 0) {
      feed.innerHTML = '<div style="color:var(--muted);font-size:11px;padding:6px 2px">等待流式事件写入…</div>';
    } else {
      feed.innerHTML = filtered.map(function (ev) {
        if (ev.kind === 'start') {
          return '<div class="ev-row">'
            + '<div class="ev-meta"><span>START</span><span>' + esc(ev.time) + '</span></div>'
            + '<div class="ev-body mono">' + esc(ev.model || 'default')
            + ' (' + esc(ev.effort || 'default') + ')</div></div>';
        }
        if (ev.kind === 'done') {
          const st = (ev.status || 'done').toLowerCase();
          const stCls = st === 'completed' ? '' : (st === 'timeout' ? ' timeout' : ' failed');
          const errHtml = ev.error
            ? '<div class="ev-err mono">' + esc(ev.error.length > 260 ? ev.error.slice(0, 259) + '…' : ev.error) + '</div>'
            : '';
          return '<div class="ev-row done' + stCls + '">'
            + '<div class="ev-meta"><span>' + esc((ev.status || 'DONE').toUpperCase()) + '</span><span>'
            + esc(ev.time) + (ev.elapsedSeconds != null ? ' · ' + fmtDur(ev.elapsedSeconds) : '')
            + '</span></div>' + errHtml + '</div>';
        }
        const hasThought = Boolean(ev.thinking);
        const hasTools = ev.tools && ev.tools.length > 0;
        const cls = hasThought ? 'thought' : (hasTools ? 'tool' : '');
        const stepLabel = ev.turn != null ? ('#' + ev.turn) : esc(ev.kind);
        let bodyHtml = '';
        if (hasThought) {
          bodyHtml = '<div class="ev-body">'
            + esc(ev.thinking.length > 180 ? ev.thinking.slice(0, 179) + '…' : ev.thinking) + '</div>';
        } else if (ev.text) {
          bodyHtml = '<div class="ev-body">'
            + esc(ev.text.length > 160 ? ev.text.slice(0, 159) + '…' : ev.text) + '</div>';
        }
        const toolsHtml = hasTools
          ? '<div class="tool-chips">' + ev.tools.slice(0, 4).map(function (t) {
              return '<span class="tool-chip">' + esc(t) + '</span>';
            }).join('') + '</div>'
          : '';
        const fallbackHtml = (!bodyHtml && !toolsHtml && ev.activity)
          ? '<div class="ev-body mono">' + esc(ev.activity) + '</div>'
          : '';
        return '<div class="ev-row ' + cls + '">'
          + '<div class="ev-meta"><span>' + stepLabel + '</span><span>' + esc(ev.time) + '</span></div>'
          + bodyHtml + toolsHtml + fallbackHtml + '</div>';
      }).join('');
    }

    if (wasAtBottom) feed.scrollTop = feed.scrollHeight;
    else feed.scrollTop = savedTop;
    feedScrollMemo[selectedStreamTaskId] = {
      scrollTop: feed.scrollTop,
      atBottom: feed.scrollHeight - feed.scrollTop - feed.clientHeight < 36,
    };
  }

  function renderRecentJobs(snap) {
    const recList = document.getElementById('recentList');
    const recent = snap.recentJobs || [];
    const total = snap.totalRunsCount != null ? snap.totalRunsCount : recent.length;
    const filtered = snap.filteredRunsCount != null ? snap.filteredRunsCount : recent.length;
    const q = snap.recentQuery || { limit: recentLimit, filter: recentFilter, search: recentSearch };

    recentLimit = q.limit || recentLimit;
    recentFilter = q.filter || 'all';
    recentSearch = q.search || '';

    document.querySelectorAll('#recentFilterGroup .seg-btn').forEach((b) =>
      b.classList.toggle('active', b.getAttribute('data-recent-filter') === recentFilter)
    );
    const searchInput = document.getElementById('recentSearchInput');
    const searchWrap = document.getElementById('recentSearchWrap');
    const searchToggle = document.getElementById('toggleRecentSearchBtn');
    const clearBtn = document.getElementById('clearRecentSearchBtn');
    if (document.activeElement !== searchInput && searchInput.value !== recentSearch) {
      searchInput.value = recentSearch;
    }
    const showSearch = recentSearchOpen || recentSearch.length > 0;
    searchWrap.classList.toggle('hidden', !showSearch);
    searchToggle.classList.toggle('active', showSearch);
    clearBtn.classList.toggle('hidden', !searchInput.value);

    const countEl = document.getElementById('recentCount');
    if (total === 0) {
      countEl.textContent = '';
    } else if (filtered !== total) {
      countEl.textContent = recent.length + ' / ' + filtered + ' (共 ' + total + ')';
    } else {
      countEl.textContent = recent.length + ' / ' + total;
    }

    const pager = document.getElementById('recentPager');
    const pagerMeta = document.getElementById('recentPagerMeta');
    const pagerBtns = document.getElementById('recentPagerBtns');
    const hasMore = recent.length < filtered;
    const canCollapse = recent.length > 6 || (recentLimit > 6 && filtered > 6);
    if (total === 0 || (!hasMore && !canCollapse)) {
      pager.classList.add('hidden');
    } else {
      pager.classList.remove('hidden');
      pagerMeta.textContent = '已显示 ' + recent.length + ' / ' + filtered + ' 条';
      let btnsHtml = '';
      if (hasMore) {
        const remain = filtered - recent.length;
        const step = Math.min(20, remain);
        btnsHtml += '<button class="ghost-btn" data-pager="more">加载更多 (+' + step + ')</button>';
        if (remain > 20) {
          btnsHtml += '<button class="ghost-btn" data-pager="all">查看全部 (' + filtered + ')</button>';
        }
      }
      if (canCollapse) {
        btnsHtml += '<button class="ghost-btn" data-pager="collapse">收起</button>';
      }
      pagerBtns.innerHTML = btnsHtml;
    }

    if (recent.length === 0) {
      const emptyKey = 'empty|' + recentFilter + '|' + recentSearch;
      if (lastRecentListSig !== emptyKey) {
        lastRecentListSig = emptyKey;
        const emptyText = (recentFilter === 'issues' || recentSearch)
          ? '没有匹配的记录'
          : '暂无记录';
        recList.innerHTML = '<div style="color:var(--muted);font-size:11px;padding:6px 2px">' + emptyText + '</div>';
      }
      return;
    }
    const recentWatching = streamOpen && recent.some(function (j) { return j.taskId === selectedStreamTaskId; })
      ? selectedStreamTaskId : '';
    const recSig = JSON.stringify({
      items: recent.map(function (j) {
        return [
          j.taskId, j.label, j.displayTitle, j.status, j.timeoutReason, j.model, j.turns, j.durationSeconds,
          j.error, j.offloadHint, j.summary, j.summaryDetail, j.progressFile, j.startedAt,
        ];
      }),
      watching: recentWatching,
    });
    if (recSig === lastRecentListSig) return;
    lastRecentListSig = recSig;
    captureFeedScroll();

    function statusBadge(j) {
      if (j.status === 'completed') return null;
      if (j.status === 'timeout') {
        const map = {
          max_turns: '步数触顶',
          no_edit_spin: '无改动止损',
          idle_timeout: '空闲超时',
          max_runtime: '时长触顶',
        };
        return { text: map[j.timeoutReason] || '超时', cls: 'amber' };
      }
      if (j.status === 'cancelled') return { text: '已取消', cls: 'amber' };
      if (j.status === 'crashed') return { text: '已中断', cls: 'rose' };
      return { text: '失败', cls: 'rose' };
    }

    recList.innerHTML = recent.map(function (j) {
      const dotCls = j.status === 'completed' ? '' : ((j.status === 'timeout' || j.status === 'cancelled') ? 'amber' : 'rose');
      const badge = statusBadge(j);
      const badgeHtml = badge ? '<span class="tag ' + badge.cls + '">' + esc(badge.text) + '</span>' : '';
      const errSnippet = (j.status !== 'completed' && j.error)
        ? (' · ' + (j.error.length > 52 ? j.error.slice(0, 51) + '…' : j.error))
        : '';
      const hint = j.offloadHint ? (' · ' + j.offloadHint) : errSnippet;
      const stamp = fmtStamp(j.startedAt);
      const stampPrefix = stamp ? (stamp + ' · ') : '';
      const isWatching = streamOpen && selectedStreamTaskId === j.taskId;
      return '<div class="row-wrap">'
        + '<div class="row-item' + (isWatching ? ' watching' : '') + '">'
        + '<div class="row-main" data-stream-row="' + esc(j.taskId) + '" data-tip-id="' + esc(j.taskId) + '">'
        + '<div class="row-title">'
        + '<span class="status-dot ' + dotCls + '"></span>'
        + '<span class="mono">' + esc(j.label) + '</span>'
        + '<span class="tag">' + esc(j.model) + '</span>'
        + badgeHtml
        + '</div>'
        + '<div class="row-sub">' + esc(stampPrefix) + j.turns + ' 步 · ' + fmtDur(j.durationSeconds) + esc(hint) + '</div>'
        + '</div>'
        + '<div class="btn-pair">'
        + '<button class="ghost-btn" data-stream-btn="' + esc(j.taskId) + '">流</button>'
        + '<button class="ghost-btn" data-progress-btn="' + esc(j.progressFile) + '">Trace</button>'
        + '</div>'
        + '</div>'
        + (isWatching ? inlineStreamHtml(j, false) : '')
        + '</div>';
    }).join('');
  }

  function shiftDateKey(dateKey, deltaDays) {
    const parts = String(dateKey || '').split('-').map(Number);
    if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) return '';
    const d = new Date(parts[0], parts[1] - 1, parts[2] + deltaDays);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return y + '-' + m + '-' + day;
  }

  function renderStatsBreakdown(snap) {
    if (!statsExpanded) return;
    const bucket = (statsRange === 'days30' ? snap.days30Stats : (statsRange === 'allTime' ? snap.allTimeStats : snap.days7Stats))
      || { tasks: 0, completed: 0, timeouts: 0, turns: 0, toolCalls: 0, durationSeconds: 0, contextTokens: 0, savedTokens: 0, savedTasks: 0, savingPct: null, byModel: [] };
    const okPct = bucket.tasks > 0 ? Math.round((bucket.completed / bucket.tasks) * 100) : 100;
    const leftSummary = bucket.savedTasks > 0 && bucket.savedTokens > 0
      ? ('省 ~' + fmtTok(bucket.savedTokens) + (bucket.savingPct != null ? ' (~' + bucket.savingPct + '%)' : '') + ' · 完成 ' + okPct + '%')
      : ('完成率 ' + okPct + '% (' + bucket.completed + '/' + bucket.tasks + ')');
    document.getElementById('statsSummaryLine').innerHTML = \`
      <span>\${esc(leftSummary)}</span>
      <span>\${bucket.tasks} 单 · 耗时 \${fmtDur(bucket.durationSeconds)}</span>
    \`;

    const listEl = document.getElementById('modelBreakdownList');
    if (statsTab === 'daily') {
      const daily7 = snap.daily7 || [];
      const todayKey = daily7.length ? daily7[daily7.length - 1].key : '';
      const allDays = snap.dailyAll || daily7.slice().reverse().filter((d) => d.tasks > 0);
      let rows = allDays;
      if (statsRange === 'days7' && daily7.length) {
        const minKey = daily7[0].key;
        rows = allDays.filter((d) => d.key >= minKey);
      } else if (statsRange === 'days30' && todayKey) {
        const minKey = shiftDateKey(todayKey, -29);
        if (minKey) rows = allDays.filter((d) => d.key >= minKey);
      }
      if (!rows || rows.length === 0) {
        listEl.innerHTML = '<div style="color:var(--muted);font-size:11px">暂无记录</div>';
        return;
      }
      const maxDayTok = Math.max(1000, ...rows.map((d) => d.contextTokens || 0));
      listEl.innerHTML = rows.map((d) => {
        const hasSaved = d.savedTasks > 0 && d.savedTokens > 0;
        const pctTag = d.savingPct != null ? ('<span class="kpi-pct">~' + d.savingPct + '%</span>') : '';
        const rightMeta = hasSaved
          ? ('<span class="day-save">省 ~' + fmtTok(d.savedTokens) + '</span>' + pctTag)
          : ('<span>分担 ~' + fmtTok(d.contextTokens) + '</span>');
        const fillPct = d.contextTokens > 0 ? Math.max(4, Math.round((d.contextTokens / maxDayTok) * 100)) : 2;
        const dateText = d.label === '今日' ? (d.key.slice(5) + ' 今日') : d.key.slice(5);
        return \`
          <div class="model-row-stat">
            <div class="model-row-top">
              <span class="mono" style="font-weight:500">\${esc(dateText)} <span style="color:var(--muted);font-weight:400">· \${d.tasks} 单</span></span>
              <span class="model-row-meta">\${rightMeta}</span>
            </div>
            <div class="model-track">
              <div class="model-fill\${hasSaved ? '' : ' legacy'}" style="width:\${fillPct}%"></div>
            </div>
          </div>
        \`;
      }).join('');
      return;
    }

    if (!bucket.byModel || bucket.byModel.length === 0) {
      listEl.innerHTML = '<div style="color:var(--muted);font-size:11px">暂无记录</div>';
      return;
    }
    listEl.innerHTML = bucket.byModel.map((m) => {
      const hasSaved = m.savedTasks > 0 && m.savedTokens > 0;
      const pctTag = m.savingPct != null ? ('<span class="kpi-pct">~' + m.savingPct + '%</span>') : '';
      const meta = hasSaved
        ? (m.tasks + ' 单 · <span class="day-save">省 ' + fmtTok(m.savedTokens) + '</span>' + pctTag)
        : (m.tasks + ' 单 · ' + fmtTok(m.contextTokens) + ' (' + m.sharePct + '%)');
      return \`
        <div class="model-row-stat">
          <div class="model-row-top">
            <span class="mono" style="font-weight:500">\${esc(m.model)}</span>
            <span class="model-row-meta">\${meta}</span>
          </div>
          <div class="model-track">
            <div class="model-fill" style="width:\${Math.max(3, m.sharePct)}%"></div>
          </div>
        </div>
      \`;
    }).join('');
  }

  function renderTelemetry(snap) {
    const today = snap.todayStats || { tasks: 0, turns: 0, contextTokens: 0, savedTokens: 0, savedTasks: 0, savingPct: null };
    const all = snap.allTimeStats || { tasks: 0, contextTokens: 0, savedTokens: 0, savedTasks: 0, savingPct: null };

    const todayTokEl = document.getElementById('kpiTodayTok');
    const todayPctEl = document.getElementById('kpiTodayPct');
    const todaySubEl = document.getElementById('kpiTodaySub');
    const todayCellEl = document.getElementById('kpiTodayCell');
    if (today.savedTasks > 0 && today.savedTokens > 0) {
      todayTokEl.textContent = fmtTok(today.savedTokens);
      if (today.savingPct != null) {
        todayPctEl.textContent = today.savingPct + '%';
        todayPctEl.classList.remove('hidden');
      } else {
        todayPctEl.classList.add('hidden');
      }
      todaySubEl.textContent = '今日省额';
      todayCellEl.title = '今日省 ~' + fmtTok(today.savedTokens) + ' tok'
        + (today.savingPct != null ? (' (~' + today.savingPct + '%)') : '')
        + ' · 分担 ~' + fmtTok(today.contextTokens) + ' tok';
    } else {
      todayTokEl.textContent = fmtTok(today.contextTokens);
      todayPctEl.classList.add('hidden');
      todaySubEl.textContent = '今日分担 tok';
      todayCellEl.title = '今日分担 ~' + fmtTok(today.contextTokens) + ' tok';
    }

    document.getElementById('kpiTodayTasks').textContent = today.tasks + ' 单';
    document.getElementById('kpiTodayTurns').textContent = '今日 ' + today.turns + ' 步';
    document.getElementById('kpiAllTok').textContent = fmtTok(all.contextTokens);
    document.getElementById('kpiAllTasks').textContent = '累计 ' + all.tasks + ' 单';
    document.getElementById('kpiAllCell').title = all.savedTasks > 0 && all.savedTokens > 0
      ? ('累计分担 ~' + fmtTok(all.contextTokens) + ' tok (' + all.tasks + ' 单) · 已统计省额 ~' + fmtTok(all.savedTokens) + ' tok' + (all.savingPct != null ? ' (~' + all.savingPct + '%)' : ''))
      : ('累计分担 ~' + fmtTok(all.contextTokens) + ' tok (' + all.tasks + ' 单)');

    const daily7 = snap.daily7 || [];
    if (!selectedDayKey || !daily7.some((d) => d.key === selectedDayKey)) {
      const latestActive = daily7.slice().reverse().find((d) => d.tasks > 0);
      selectedDayKey = (latestActive && latestActive.key) || (daily7.length ? daily7[daily7.length - 1].key : '');
    }

    const maxDay = Math.max(1000, ...daily7.map((d) => d.contextTokens || 0));
    document.getElementById('barsChart').innerHTML = daily7.map((d) => {
      const hasPct = d.savingPct != null;
      const hasSaved = d.savedTasks > 0 && d.savedTokens > 0;
      const topVal = hasPct ? (d.savingPct + '%') : (d.contextTokens > 0 ? fmtTok(d.contextTokens) : '');
      const h = d.contextTokens > 0 ? Math.max(14, Math.round((d.contextTokens / maxDay) * 100)) : 6;
      const tip = hasSaved
        ? (d.key + ' · ' + d.tasks + ' 单 · 省 ~' + fmtTok(d.savedTokens) + ' tok' + (hasPct ? ' (~' + d.savingPct + '%)' : ''))
        : (d.key + ' · ' + d.tasks + ' 单 · 分担 ~' + fmtTok(d.contextTokens) + ' tok');
      const cls = 'bar-col'
        + (d.contextTokens === 0 ? ' zero' : '')
        + (hasPct ? ' has-pct' : '')
        + (d.key === selectedDayKey ? ' selected' : '');
      return \`
        <button type="button" class="\${cls}" data-day-key="\${esc(d.key)}" title="\${esc(tip)}">
          <span class="bar-val\${hasPct ? ' pct' : ''}">\${esc(topVal)}</span>
          <span class="bar-slot"><span class="bar-rect" style="height:\${h}%"></span></span>
          <span class="bar-lbl">\${esc(d.label)}</span>
        </button>\`;
    }).join('');

    const detailEl = document.getElementById('dayDetailBar');
    const selectedDay = daily7.find((d) => d.key === selectedDayKey);
    if (!selectedDay) {
      detailEl.classList.add('hidden');
    } else {
      detailEl.classList.remove('hidden');
      const dayTitle = selectedDay.label === '今日'
        ? ('今日 (' + selectedDay.key.slice(5) + ')')
        : selectedDay.key.slice(5);
      if (selectedDay.tasks === 0) {
        detailEl.innerHTML = \`
          <span class="day-detail-left"><strong>\${esc(dayTitle)}</strong></span>
          <span class="day-detail-right" style="color:var(--muted)">当日无任务</span>
        \`;
      } else if (selectedDay.savedTasks > 0 && selectedDay.savedTokens > 0) {
        const pctBadge = selectedDay.savingPct != null ? ('<span class="kpi-pct">~' + selectedDay.savingPct + '%</span>') : '';
        detailEl.innerHTML = \`
          <span class="day-detail-left"><strong>\${esc(dayTitle)}</strong> · \${selectedDay.tasks} 单 · \${selectedDay.turns} 步</span>
          <span class="day-detail-right"><span class="day-save">省 ~\${fmtTok(selectedDay.savedTokens)}</span>\${pctBadge}</span>
        \`;
      } else {
        detailEl.innerHTML = \`
          <span class="day-detail-left"><strong>\${esc(dayTitle)}</strong> · \${selectedDay.tasks} 单 · \${selectedDay.turns} 步</span>
          <span class="day-detail-right" style="color:var(--muted)">分担 ~\${fmtTok(selectedDay.contextTokens)} tok</span>
        \`;
      }
    }

    renderStatsBreakdown(snap);
  }

  function render(snap) {
    currentSnap = snap;
    renderHeaderAndQueue(snap);

    // Pending Worktrees
    const pendingSource = Array.isArray(snap.pendingWorktrees) ? snap.pendingWorktrees : (snap.recentJobs || []);
    const pending = pendingSource.filter(
      (j) => j.hasPendingWorktree && !j.isRunning && j.status !== 'running'
    );
    const visiblePending = pending.slice(0, 4);
    const wtCard = document.getElementById('wtCard');
    const cleanAllBtn = document.getElementById('cleanAllWtBtn');
    cleanAllBtn.classList.toggle('hidden', !(visiblePending.length >= 2));
    cleanAllBtn.disabled = cleanAllPending;
    if (visiblePending.length > 0) {
      wtCard.classList.remove('hidden');
      document.getElementById('wtCount').textContent = String(pending.length);
      const wtList = document.getElementById('wtList');
      wtList.innerHTML = visiblePending.map((j) => \`
        <div class="row-item">
          <div class="row-main" data-progress="\${esc(j.progressFile)}">
            <div class="row-title"><span class="status-dot amber"></span><span class="mono">\${esc(j.branch)}</span></div>
            <div class="row-sub">\${esc(j.taskId)} · \${esc(j.model)} · \${j.turns} 步\${j.sharedWorktreeCount > 1 ? ' · ' + j.sharedWorktreeCount + ' 单共用' : ''}</div>
          </div>
          <div class="btn-pair">
            <button class="ghost-btn" data-diff="\${esc(j.taskId)}">Diff</button>
            <button class="ghost-btn primary" data-merge="\${esc(j.taskId)}">合并</button>
            <button class="ghost-btn danger" data-clean="\${esc(j.taskId)}">清理</button>
          </div>
        </div>\`).join('');
      wtList.querySelectorAll('[data-progress]').forEach((el) =>
        el.addEventListener('click', () => vscode.postMessage({ type: 'openProgress', filePath: el.getAttribute('data-progress') }))
      );
      wtList.querySelectorAll('[data-diff]').forEach((btn) =>
        btn.addEventListener('click', () => vscode.postMessage({ type: 'openDiff', taskId: btn.getAttribute('data-diff') }))
      );
      wtList.querySelectorAll('[data-merge]').forEach((btn) => {
        const taskId = btn.getAttribute('data-merge');
        bindTwoClickOp(btn, 'merge:' + taskId, '合并', '确认合并?', '处理中…', () => {
          vscode.postMessage({ type: 'mergeJobDirect', taskId });
        });
      });
      wtList.querySelectorAll('[data-clean]').forEach((btn) => {
        const taskId = btn.getAttribute('data-clean');
        bindTwoClickOp(btn, 'clean:' + taskId, '清理', '确认清理?', '处理中…', () => {
          vscode.postMessage({ type: 'cleanJobDirect', taskId });
        });
      });
    } else {
      wtCard.classList.add('hidden');
    }

    renderTelemetry(snap);
    renderRecentJobs(snap);
    renderLiveStream(snap);
    syncJobTipAfterRender();
  }

  window.addEventListener('message', (event) => {
    const msg = event.data;
    if (!msg) return;
    if (msg.type === 'snapshot') {
      render(msg.snapshot);
    } else if (msg.type === 'focusTask' && msg.taskId) {
      openStreamFor(msg.taskId);
    } else if (msg.type === 'expandStats') {
      statsExpanded = true;
      document.getElementById('statsDrawer').classList.remove('hidden');
      document.getElementById('toggleStatsBtn').textContent = '收起明细';
      if (currentSnap) renderStatsBreakdown(currentSnap);
    } else if (msg.type === 'opDone') {
      if (msg.opKey) busyJobOps.delete(msg.opKey);
      if (msg.opKey === 'cleanAll') {
        cleanAllPending = false;
        const cleanAllBtn = document.getElementById('cleanAllWtBtn');
        if (cleanAllBtn) cleanAllBtn.disabled = false;
      }
      showToast(msg.message, !msg.ok);
    }
  });

  setInterval(() => {
    if (!currentSnap || !currentSnap.activeJobs || currentSnap.activeJobs.length === 0) return;
    const nowSec = Date.now() / 1000;
    document.querySelectorAll('[data-started]').forEach((el, idx) => {
      const job = currentSnap.activeJobs[idx];
      if (!job) return;
      const liveSec = Math.max(0, nowSec - Number(el.getAttribute('data-started') || nowSec));
      el.textContent = job.turns + ' 步 · ' + fmtDur(liveSec);
    });
  }, 1000);

  vscode.postMessage({ type: 'ready' });
</script>
</body>
</html>`;
}

module.exports = { buildStudioHtml };
