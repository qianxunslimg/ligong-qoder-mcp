"use strict";

function buildStudioHtml(nonce) {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-${nonce}';" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Ligong Console</title>
<style>
  :root {
    --surface: color-mix(in srgb, var(--vscode-editor-background) 92%, var(--vscode-sideBar-background) 8%);
    --surface-subtle: rgba(148, 163, 184, 0.045);
    --border: color-mix(in srgb, var(--vscode-panel-border, #3f3f46) 58%, transparent);
    --border-strong: color-mix(in srgb, var(--vscode-panel-border, #52525b) 85%, transparent);
    --input-bg: color-mix(in srgb, var(--vscode-input-background, #18181b) 92%, transparent);
    --fg: var(--vscode-foreground);
    --muted: var(--vscode-descriptionForeground, #94a3b8);
    --mono: var(--vscode-editor-font-family, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace);
    --emerald: #10b981;
    --sky: #38bdf8;
    --amber: #f59e0b;
    --rose: #f43f5e;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: var(--vscode-font-family, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
    font-size: 12px;
    line-height: 1.45;
    color: var(--fg);
    background: transparent;
    padding: 10px 11px 16px;
    user-select: none;
    overflow-x: hidden;
    -webkit-font-smoothing: antialiased;
  }
  .stack { display: flex; flex-direction: column; gap: 10px; max-width: 560px; margin: 0 auto; }

  /* Subtle Top Toast */
  .toast {
    position: fixed; top: 8px; left: 50%; transform: translateX(-50%) translateY(-12px);
    z-index: 99; opacity: 0; pointer-events: none;
    padding: 5px 12px; border-radius: 6px; font-size: 11.5px; font-weight: 500;
    background: var(--vscode-notifications-background, #18181b);
    color: var(--fg);
    border: 1px solid var(--border-strong);
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.28);
    transition: all 0.18s ease;
    max-width: 92%; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }
  .toast.err { border-color: rgba(244, 63, 94, 0.55); color: var(--rose); }

  .panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 11px 12px;
  }

  .svg-ic { width: 13px; height: 13px; flex-shrink: 0; display: inline-block; vertical-align: -2px; }

  /* 1. Top Header & Engine Deck */
  .header-row {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
  }
  .brand { display: flex; align-items: center; gap: 9px; min-width: 0; }
  .logo-box {
    width: 28px; height: 28px; border-radius: 7px;
    background: rgba(16, 185, 129, 0.10);
    border: 1px solid rgba(16, 185, 129, 0.28);
    display: grid; place-items: center; color: #34d399; flex-shrink: 0;
  }
  .logo-box.off {
    background: var(--surface-subtle);
    border-color: var(--border);
    color: var(--muted);
  }
  .brand-name { font-size: 13px; font-weight: 600; letter-spacing: 0.1px; }
  .brand-sub { font-size: 11px; color: var(--muted); margin-top: 1px; }

  .mode-toggle {
    cursor: pointer;
    display: inline-flex; align-items: center; gap: 6px;
    border-radius: 6px; padding: 4px 10px;
    font-size: 11.5px; font-weight: 500;
    border: 1px solid rgba(16, 185, 129, 0.36);
    background: rgba(16, 185, 129, 0.11);
    color: #34d399;
    transition: all 0.15s ease;
    flex-shrink: 0;
  }
  .mode-toggle:hover { border-color: rgba(16, 185, 129, 0.65); }
  .mode-toggle.off {
    border-color: var(--border);
    background: var(--surface-subtle);
    color: var(--muted);
  }
  .mode-toggle.off:hover { border-color: var(--border-strong); color: var(--fg); }
  .status-dot {
    width: 6px; height: 6px; border-radius: 50%;
    background: var(--emerald);
  }
  .status-dot.pulse { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.6); animation: pulse 1.8s infinite; }
  .status-dot.amber { background: var(--amber); }
  .status-dot.sky { background: var(--sky); }
  .status-dot.rose { background: var(--rose); }
  .status-dot.muted { background: #71717a; }
  @keyframes pulse {
    0% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.55); }
    70% { box-shadow: 0 0 0 5px rgba(16, 185, 129, 0); }
    100% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); }
  }

  .divider { height: 1px; background: var(--border); margin: 10px 0; }

  .engine-grid { display: flex; flex-direction: column; gap: 7px; }
  .ctrl-row { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .ctrl-lbl { font-size: 11px; color: var(--muted); font-weight: 500; flex-shrink: 0; }

  .seg {
    display: inline-flex; padding: 2px; border-radius: 6px;
    background: var(--surface-subtle); border: 1px solid var(--border);
  }
  .seg-btn {
    cursor: pointer; border: none; background: transparent;
    color: var(--muted); font-size: 11px; font-weight: 500;
    padding: 2px 8px; border-radius: 4px; transition: all 0.12s ease;
  }
  .seg-btn:hover { color: var(--fg); }
  .seg-btn.active {
    background: rgba(255, 255, 255, 0.09);
    color: var(--fg);
    font-weight: 600;
  }

  /* Collaboration Strategy Card (Sliding 3-Tier Control + Live Balance Track) */
  .policy-head {
    display: flex; align-items: center; justify-content: space-between;
    margin-top: 10px; margin-bottom: 6px;
  }
  .policy-title { font-size: 11px; font-weight: 600; color: var(--muted); }
  .policy-badge {
    font-size: 10.5px; font-weight: 500; font-variant-numeric: tabular-nums;
    padding: 1px 6px; border-radius: 999px;
    background: rgba(16, 185, 129, 0.12); color: #34d399;
    transition: all 0.2s ease;
  }
  .policy-badge.heavy { background: rgba(56, 189, 248, 0.13); color: var(--sky); }
  .policy-badge.eco { background: rgba(245, 158, 11, 0.14); color: var(--amber); }
  .policy-badge.off { background: var(--surface-subtle); color: var(--muted); }

  .balance-track {
    position: relative; height: 4px; border-radius: 999px; overflow: hidden;
    background: rgba(148, 163, 184, 0.14);
    display: flex; margin-bottom: 8px;
  }
  .balance-brain {
    height: 100%; background: rgba(148, 163, 184, 0.45);
    transition: width 0.3s cubic-bezier(0.22, 1, 0.36, 1), background 0.25s ease;
  }
  .balance-worker {
    height: 100%; background: linear-gradient(90deg, #10b981, #38bdf8);
    transition: width 0.3s cubic-bezier(0.22, 1, 0.36, 1), background 0.25s ease;
  }
  .balance-track.heavy .balance-worker { background: linear-gradient(90deg, #38bdf8, #818cf8); }
  .balance-track.eco .balance-worker { background: linear-gradient(90deg, #f59e0b, #10b981); }
  .balance-track.off .balance-worker { background: transparent; }

  .profile-bar {
    position: relative;
    display: grid; grid-template-columns: repeat(3, 1fr);
    padding: 3px; border-radius: 7px;
    background: var(--surface-subtle); border: 1px solid var(--border);
    transition: opacity 0.2s ease;
  }
  .profile-bar.paused { opacity: 0.62; }
  .profile-bar.paused:hover { opacity: 0.92; }
  .profile-thumb {
    position: absolute; top: 3px; left: 3px; bottom: 3px;
    width: calc((100% - 6px) / 3);
    border-radius: 5px;
    background: rgba(16, 185, 129, 0.14);
    border: 1px solid rgba(16, 185, 129, 0.42);
    transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1), background 0.2s ease, border-color 0.2s ease, opacity 0.2s ease;
    pointer-events: none;
  }
  .profile-thumb.heavy {
    background: rgba(56, 189, 248, 0.14);
    border-color: rgba(56, 189, 248, 0.42);
  }
  .profile-thumb.eco {
    background: rgba(245, 158, 11, 0.15);
    border-color: rgba(245, 158, 11, 0.45);
  }
  .profile-thumb.off { opacity: 0; }
  .profile-btn {
    position: relative; z-index: 1;
    cursor: pointer; border: none; background: transparent;
    color: var(--muted); font-size: 11px; font-weight: 500;
    padding: 5px 2px; border-radius: 5px; text-align: center;
    transition: color 0.16s ease;
  }
  .profile-btn:hover { color: var(--fg); }
  .profile-btn.active { color: #34d399; font-weight: 600; }
  .profile-btn.active[data-profile="heavy"] { color: var(--sky); }
  .profile-btn.active[data-profile="eco"] { color: var(--amber); }

  .policy-desc {
    margin-top: 7px; font-size: 11px; line-height: 1.45; color: var(--muted);
  }

  .saved-hint {
    font-size: 10.5px; color: #34d399; opacity: 0; transition: opacity 0.18s ease;
  }
  .saved-hint.visible { opacity: 1; }

  .select-ctrl, .text-ctrl {
    flex: 1; min-width: 0;
    background: var(--input-bg);
    color: var(--vscode-input-foreground, var(--fg));
    border: 1px solid var(--border);
    border-radius: 6px; padding: 4px 8px;
    font-size: 11.5px; font-family: inherit;
    outline: none;
  }
  .select-ctrl:focus, .text-ctrl:focus { border-color: var(--sky); }

  .icon-btn {
    cursor: pointer; width: 26px; height: 26px; border-radius: 6px;
    border: 1px solid var(--border); background: var(--surface-subtle);
    color: var(--muted); display: grid; place-items: center; flex-shrink: 0;
    transition: all 0.14s ease;
  }
  .icon-btn:hover { color: var(--fg); border-color: var(--border-strong); }
  .icon-btn.spinning svg { animation: spin 0.8s linear infinite; color: var(--sky); }
  @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }

  .eff-group { display: flex; gap: 4px; flex-wrap: wrap; justify-content: flex-end; }
  .eff-pill {
    cursor: pointer; border: 1px solid var(--border);
    background: transparent; color: var(--muted);
    border-radius: 5px; padding: 2px 7px; font-size: 10.5px;
    font-family: var(--mono);
    transition: all 0.12s ease;
  }
  .eff-pill:hover { color: var(--fg); border-color: var(--border-strong); }
  .eff-pill.active {
    border-color: rgba(56, 189, 248, 0.55);
    background: rgba(56, 189, 248, 0.12);
    color: var(--sky);
    font-weight: 600;
  }

  /* Section Headers */
  .sec-head {
    display: flex; align-items: center; justify-content: space-between;
    margin-bottom: 8px;
  }
  .sec-title {
    font-size: 11px; font-weight: 600; color: var(--muted);
    letter-spacing: 0.2px; text-transform: uppercase;
  }
  .sec-meta { font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .sec-meta.live { color: #34d399; font-weight: 500; }
  .wt-head-actions { display: inline-flex; align-items: center; gap: 6px; }

  .ghost-btn {
    cursor: pointer; border: 1px solid var(--border);
    background: var(--surface-subtle); color: var(--muted);
    border-radius: 5px; padding: 2px 7px; font-size: 10.5px; font-weight: 500;
    display: inline-flex; align-items: center; gap: 4px;
    transition: all 0.12s ease;
  }
  .ghost-btn:hover { color: var(--fg); border-color: var(--border-strong); }
  .ghost-btn.primary { color: #34d399; border-color: rgba(16, 185, 129, 0.35); background: rgba(16, 185, 129, 0.08); }
  .ghost-btn.confirm { color: var(--amber); border-color: rgba(245, 158, 11, 0.55); background: rgba(245, 158, 11, 0.12); }
  .ghost-btn.danger:hover { color: var(--rose); border-color: rgba(244, 63, 94, 0.45); }
  .ghost-btn:disabled { opacity: 0.45; cursor: wait; }

  /* 2. Active Queue */
  .idle-bar {
    display: flex; align-items: center; justify-content: space-between;
    padding: 7px 9px; border-radius: 6px;
    background: var(--surface-subtle); border: 1px solid var(--border);
    font-size: 11.5px; color: var(--muted);
  }
  .mono { font-family: var(--mono); }
  .tag {
    font-family: var(--mono); font-size: 10px; padding: 1px 5px; border-radius: 4px;
    background: rgba(148, 163, 184, 0.10); color: var(--muted);
  }

  .active-list { display: flex; flex-direction: column; gap: 7px; }
  .active-wrap { display: flex; flex-direction: column; gap: 5px; }
  .active-card {
    cursor: pointer;
    padding: 8px 10px; border-radius: 7px;
    background: var(--surface-subtle);
    border: 1px solid rgba(16, 185, 129, 0.32);
    display: flex; flex-direction: column; gap: 5px;
    transition: border-color 0.15s ease;
  }
  .active-card:hover { border-color: rgba(16, 185, 129, 0.6); }
  .active-card.watching { border-color: var(--sky); }
  .active-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .active-id { display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1; font-weight: 600; font-size: 11.5px; }
  .active-id span.name { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: 1; min-width: 0; }
  .active-id .tag { flex-shrink: 0; }
  .active-step {
    font-family: var(--mono); font-size: 10.5px; color: var(--muted);
    padding: 3px 6px; border-radius: 4px; background: rgba(0, 0, 0, 0.16);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .active-foot { display: flex; align-items: center; justify-content: space-between; gap: 6px; }

  /* Live Event Stream Drawer (inline beneath the selected row/card) */
  .drawer {
    margin-top: 9px; padding-top: 9px; border-top: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 7px;
  }
  .inline-stream {
    padding: 8px 9px; border-radius: 7px;
    background: rgba(0, 0, 0, 0.12);
    border: 1px solid var(--border);
    border-left: 2px solid var(--sky);
    display: flex; flex-direction: column; gap: 7px;
  }
  .drawer-bar { display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap; }
  .stream-feed {
    max-height: 220px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px;
    padding-right: 2px; user-select: text;
  }
  .ev-row {
    padding: 5px 8px; border-radius: 5px; font-size: 11px;
    background: rgba(0, 0, 0, 0.14);
    border-left: 2px solid var(--border-strong);
  }
  .ev-row.thought { border-left-color: #8b5cf6; }
  .ev-row.tool { border-left-color: var(--sky); }
  .ev-row.done { border-left-color: var(--emerald); }
  .ev-row.done.failed { border-left-color: var(--rose); }
  .ev-row.done.timeout { border-left-color: var(--amber); }
  .ev-err { color: #fda4af; font-size: 10.5px; margin-top: 3px; word-break: break-word; }
  .ev-meta {
    display: flex; justify-content: space-between; font-size: 10px; color: var(--muted);
    font-family: var(--mono); margin-bottom: 2px;
  }
  .ev-body { color: var(--fg); opacity: 0.92; word-break: break-word; }
  .tool-chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 3px; }
  .tool-chip {
    font-family: var(--mono); font-size: 10px; padding: 1px 5px; border-radius: 4px;
    background: rgba(56, 189, 248, 0.10); color: #7dd3fc;
    max-width: 100%; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  /* 3. Telemetry & Bar Chart */
  .kpi-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-bottom: 9px; }
  .kpi-cell {
    padding: 7px 8px; border-radius: 6px;
    background: var(--surface-subtle); border: 1px solid var(--border);
  }
  .kpi-num { font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; }
  .kpi-num.accent { color: #34d399; }
  .kpi-sub { font-size: 10px; color: var(--muted); margin-top: 1px; font-variant-numeric: tabular-nums; }

  .chart-bars {
    display: grid; grid-template-columns: repeat(7, 1fr); gap: 6px;
    align-items: end; height: 44px; padding-top: 4px;
  }
  .bar-col { display: flex; flex-direction: column; align-items: center; gap: 4px; height: 100%; justify-content: flex-end; }
  .bar-rect {
    width: 100%; max-width: 18px; min-height: 2px; border-radius: 3px;
    background: rgba(52, 211, 153, 0.72);
    transition: height 0.25s ease;
  }
  .bar-col.zero .bar-rect { background: rgba(148, 163, 184, 0.16); }
  .bar-lbl { font-size: 9.5px; color: var(--muted); font-variant-numeric: tabular-nums; }

  .model-row-stat { display: flex; flex-direction: column; gap: 3px; }
  .model-row-top { display: flex; justify-content: space-between; font-size: 11px; }
  .model-track { height: 4px; border-radius: 999px; background: rgba(148, 163, 184, 0.14); overflow: hidden; }
  .model-fill { height: 100%; border-radius: 999px; background: #34d399; }

  /* 4. Compact Lists (Worktrees & Recent Runs) */
  .list { display: flex; flex-direction: column; gap: 5px; }
  .row-wrap { display: flex; flex-direction: column; gap: 5px; }
  .row-item {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 6px 8px; border-radius: 6px;
    background: var(--surface-subtle); border: 1px solid var(--border);
  }
  .row-item.watching { border-color: var(--sky); }
  .row-main { min-width: 0; flex: 1; cursor: pointer; }
  .row-main:hover .row-title { color: var(--sky); }
  .row-title {
    display: flex; align-items: center; gap: 6px;
    font-size: 11.5px; font-weight: 500;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .row-title .tag { flex-shrink: 0; }
  .row-title .mono { flex-shrink: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
  .row-sub {
    font-size: 10.5px; color: var(--muted); margin-top: 1px; padding-left: 12px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    font-variant-numeric: tabular-nums;
  }
  .btn-pair { display: flex; gap: 4px; flex-shrink: 0; }
  .hidden { display: none !important; }
</style>
</head>
<body>
  <div class="toast" id="toastBar"></div>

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
        <span class="policy-badge" id="policyBadge">编码省 ~50–65%</span>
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
        <button class="ghost-btn" id="toggleStatsBtn">模型明细</button>
      </div>
      <div class="kpi-grid">
        <div class="kpi-cell">
          <div class="kpi-num accent" id="kpiTodayTok">0</div>
          <div class="kpi-sub">今日分担 tok</div>
        </div>
        <div class="kpi-cell">
          <div class="kpi-num" id="kpiTodayTasks">0</div>
          <div class="kpi-sub" id="kpiTodayTurns">今日 0 步</div>
        </div>
        <div class="kpi-cell">
          <div class="kpi-num" id="kpiAllTok">0</div>
          <div class="kpi-sub" id="kpiAllTasks">累计 0 单</div>
        </div>
      </div>
      <div class="chart-bars" id="barsChart"></div>

      <div class="drawer hidden" id="statsDrawer">
        <div class="ctrl-row">
          <span class="ctrl-lbl">按模型分布</span>
          <div class="seg" id="statsRangeGroup">
            <button class="seg-btn active" data-range="days7">7天</button>
            <button class="seg-btn" data-range="days30">30天</button>
            <button class="seg-btn" data-range="allTime">全部</button>
          </div>
        </div>
        <div style="display:flex;justify-content:space-between;font-size:10.5px;color:var(--muted)" id="statsSummaryLine"></div>
        <div style="display:flex;flex-direction:column;gap:6px" id="modelBreakdownList"></div>
      </div>
    </div>

    <!-- 5. Recent Runs -->
    <div class="panel">
      <div class="sec-head">
        <span class="sec-title">最近记录</span>
      </div>
      <div class="list" id="recentList"></div>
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
  let statsRange = 'days7';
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
  function esc(s) {
    return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }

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
      badge: '编码省 ~30–45%',
      desc: '日常开发与文档由主模型直做，大日志与跨仓审计交 Ligong',
      brainPct: 60,
      idx: 0,
    },
    balanced: {
      badge: '编码省 ~50–65%',
      desc: '主模型负责方案、小改与验收，重开发与审计交 Ligong',
      brainPct: 42,
      idx: 1,
    },
    eco: {
      badge: '编码省 ~65–80%',
      desc: '主模型专注决策、定方案与看 Diff，重读写与长文档全交 Ligong',
      brainPct: 25,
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
    const visiblePending = (currentSnap.recentJobs || [])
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
    document.getElementById('toggleStatsBtn').textContent = statsExpanded ? '收起明细' : '模型明细';
    if (statsExpanded && currentSnap) renderStatsBreakdown(currentSnap);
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

  function jobHoverTitle(j) {
    const parts = [];
    if (j && j.summaryDetail) parts.push(j.summaryDetail);
    if (j && j.error && j.status !== 'completed') parts.push(j.error);
    return parts.join('\\n');
  }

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
      const tip = jobHoverTitle(job);
      return '<div class="active-wrap">'
        + '<div class="active-card' + (isWatching ? ' watching' : '')
        + '" data-watch-card="' + esc(job.taskId) + '"'
        + (tip ? ' title="' + esc(tip) + '"' : '') + '>'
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
    if (!job) {
      selectedStreamTaskId = (snap.liveStream && snap.liveStream.taskId) || allJobs[0].taskId;
      vscode.postMessage({ type: 'selectStreamTask', taskId: selectedStreamTaskId });
      return;
    }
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
    const recent = (snap.recentJobs || []).slice(0, 6);
    if (recent.length === 0) {
      if (lastRecentListSig !== 'empty') {
        lastRecentListSig = 'empty';
        recList.innerHTML = '<div style="color:var(--muted);font-size:11px;padding:4px 2px">暂无记录</div>';
      }
      return;
    }
    const recentWatching = streamOpen && recent.some(function (j) { return j.taskId === selectedStreamTaskId; })
      ? selectedStreamTaskId : '';
    const recSig = JSON.stringify({
      items: recent.map(function (j) {
        return [
          j.taskId, j.label, j.displayTitle, j.status, j.model, j.turns, j.durationSeconds,
          j.error, j.offloadHint, j.summary, j.summaryDetail, j.progressFile,
        ];
      }),
      watching: recentWatching,
    });
    if (recSig === lastRecentListSig) return;
    lastRecentListSig = recSig;
    captureFeedScroll();

    recList.innerHTML = recent.map(function (j) {
      const dotCls = j.status === 'completed' ? '' : (j.status === 'timeout' ? 'amber' : 'rose');
      const statusNote = j.status === 'crashed' ? ' · 已中断' : (j.status === 'timeout' ? ' · 超时' : (j.status === 'failed' ? ' · 失败' : ''));
      const errSnippet = (j.status !== 'completed' && j.error)
        ? (' · ' + (j.error.length > 52 ? j.error.slice(0, 51) + '…' : j.error))
        : '';
      const hint = j.offloadHint ? (' · ' + j.offloadHint) : (errSnippet || statusNote);
      const tip = jobHoverTitle(j) || '点击展开事件流';
      const isWatching = streamOpen && selectedStreamTaskId === j.taskId;
      return '<div class="row-wrap">'
        + '<div class="row-item' + (isWatching ? ' watching' : '') + '">'
        + '<div class="row-main" data-stream-row="' + esc(j.taskId) + '" title="' + esc(tip) + '">'
        + '<div class="row-title">'
        + '<span class="status-dot ' + dotCls + '"></span>'
        + '<span class="mono">' + esc(j.label) + '</span>'
        + '<span class="tag">' + esc(j.model) + '</span>'
        + '</div>'
        + '<div class="row-sub">' + j.turns + ' 步 · ' + fmtDur(j.durationSeconds) + esc(hint) + '</div>'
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

  function renderStatsBreakdown(snap) {
    if (!statsExpanded) return;
    const bucket = (statsRange === 'days30' ? snap.days30Stats : (statsRange === 'allTime' ? snap.allTimeStats : snap.days7Stats))
      || { tasks: 0, completed: 0, timeouts: 0, turns: 0, toolCalls: 0, durationSeconds: 0, contextTokens: 0, byModel: [] };
    const okPct = bucket.tasks > 0 ? Math.round((bucket.completed / bucket.tasks) * 100) : 100;
    document.getElementById('statsSummaryLine').innerHTML = \`
      <span>完成率 \${okPct}% (\${bucket.completed}/\${bucket.tasks})</span>
      <span>工具 \${bucket.toolCalls || 0} 次 · 耗时 \${fmtDur(bucket.durationSeconds)}</span>
    \`;

    const listEl = document.getElementById('modelBreakdownList');
    if (!bucket.byModel || bucket.byModel.length === 0) {
      listEl.innerHTML = '<div style="color:var(--muted);font-size:11px">暂无记录</div>';
      return;
    }
    listEl.innerHTML = bucket.byModel.map((m) => \`
      <div class="model-row-stat">
        <div class="model-row-top">
          <span class="mono" style="font-weight:500">\${esc(m.model)}</span>
          <span style="color:var(--muted);font-variant-numeric:tabular-nums">\${m.tasks} 单 · \${fmtTok(m.contextTokens)} (\${m.sharePct}%)</span>
        </div>
        <div class="model-track">
          <div class="model-fill" style="width:\${Math.max(3, m.sharePct)}%"></div>
        </div>
      </div>
    \`).join('');
  }

  function render(snap) {
    currentSnap = snap;
    renderHeaderAndQueue(snap);

    // Pending Worktrees
    const pending = (snap.recentJobs || []).filter(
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

    // KPIs & 7-Day Chart
    document.getElementById('kpiTodayTok').textContent = fmtTok(snap.todayStats.contextTokens);
    document.getElementById('kpiTodayTasks').textContent = snap.todayStats.tasks + ' 单';
    document.getElementById('kpiTodayTurns').textContent = '今日 ' + snap.todayStats.turns + ' 步';
    document.getElementById('kpiAllTok').textContent = fmtTok(snap.allTimeStats.contextTokens);
    document.getElementById('kpiAllTasks').textContent = '累计 ' + snap.allTimeStats.tasks + ' 单';

    const maxDay = Math.max(1000, ...(snap.daily7 || []).map((d) => d.contextTokens || 0));
    document.getElementById('barsChart').innerHTML = (snap.daily7 || []).map((d) => {
      const h = d.contextTokens > 0 ? Math.max(12, Math.round((d.contextTokens / maxDay) * 100)) : 5;
      const tip = d.key + ' · ' + d.tasks + ' 单 / ' + fmtTok(d.contextTokens) + ' tok';
      return \`
        <div class="bar-col \${d.contextTokens === 0 ? 'zero' : ''}" title="\${esc(tip)}">
          <div class="bar-rect" style="height:\${h}%"></div>
          <div class="bar-lbl">\${esc(d.label)}</div>
        </div>\`;
    }).join('');
    renderStatsBreakdown(snap);

    renderRecentJobs(snap);
    renderLiveStream(snap);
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
