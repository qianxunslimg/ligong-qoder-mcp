"use strict";

const STUDIO_CSS = `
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
  .icon-btn.sm { width: 22px; height: 22px; border-radius: 5px; }
  .icon-btn.active {
    color: var(--sky);
    border-color: rgba(56, 189, 248, 0.45);
    background: rgba(56, 189, 248, 0.10);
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
  .tag.amber {
    background: rgba(245, 158, 11, 0.15); color: var(--amber);
  }
  .tag.rose {
    background: rgba(244, 63, 94, 0.15); color: #fb7185;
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
    padding: 7px 8px; border-radius: 6px; min-width: 0;
    background: var(--surface-subtle); border: 1px solid var(--border);
  }
  .kpi-val-row { display: flex; align-items: baseline; gap: 4px; flex-wrap: wrap; }
  .kpi-num { font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; line-height: 1.25; }
  .kpi-num.accent { color: #34d399; }
  .kpi-pct {
    font-size: 10px; font-weight: 600; font-variant-numeric: tabular-nums;
    padding: 0 5px; border-radius: 999px; line-height: 1.5;
    background: rgba(16, 185, 129, 0.14); color: #34d399;
    white-space: nowrap;
  }
  .kpi-sub {
    font-size: 10px; color: var(--muted); margin-top: 2px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  .chart-bars {
    display: grid; grid-template-columns: repeat(7, 1fr); gap: 4px;
    align-items: stretch; height: 66px; padding-top: 2px;
  }
  .bar-col {
    appearance: none; border: none; background: transparent;
    cursor: pointer; border-radius: 6px; padding: 3px 2px 3px;
    display: flex; flex-direction: column; align-items: center; gap: 3px;
    height: 100%; min-width: 0; color: inherit; font-family: inherit;
    transition: background 0.14s ease;
  }
  .bar-col:hover { background: rgba(148, 163, 184, 0.08); }
  .bar-col.selected {
    background: rgba(148, 163, 184, 0.11);
  }
  .bar-val {
    font-size: 9px; line-height: 1.1; min-height: 10px;
    color: var(--muted); font-variant-numeric: tabular-nums;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
  }
  .bar-val.pct { color: #34d399; font-weight: 500; opacity: 0.88; }
  .bar-col.selected .bar-val.pct { opacity: 1; font-weight: 600; }
  .bar-slot {
    flex: 1; width: 100%; min-height: 18px;
    display: flex; align-items: flex-end; justify-content: center;
  }
  .bar-rect {
    width: 100%; max-width: 16px; min-height: 3px; border-radius: 3px 3px 2px 2px;
    background: rgba(52, 211, 153, 0.36);
    transition: height 0.25s ease, background 0.15s ease;
  }
  .bar-col.has-pct .bar-rect { background: rgba(16, 185, 129, 0.54); }
  .bar-col:hover .bar-rect { background: rgba(52, 211, 153, 0.78); }
  .bar-col.selected .bar-rect { background: #34d399; }
  .bar-col.zero .bar-rect { background: rgba(148, 163, 184, 0.16); }
  .bar-lbl { font-size: 9.5px; color: var(--muted); font-variant-numeric: tabular-nums; line-height: 1.15; }
  .bar-col.selected .bar-lbl { color: var(--fg); font-weight: 600; }

  .day-detail {
    margin-top: 7px; padding: 6px 8px; border-radius: 6px;
    background: var(--surface-subtle); border: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    font-size: 11px; font-variant-numeric: tabular-nums;
  }
  .day-detail-left {
    min-width: 0; color: var(--muted);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .day-detail-left strong { color: var(--fg); font-weight: 600; }
  .day-detail-right { display: inline-flex; align-items: center; gap: 5px; flex-shrink: 0; }
  .day-save { color: #34d399; font-weight: 600; }

  .breakdown-list {
    display: flex; flex-direction: column; gap: 6px;
    max-height: 220px; overflow-y: auto; padding-right: 2px;
  }
  .model-row-stat { display: flex; flex-direction: column; gap: 3px; }
  .model-row-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 11px; }
  .model-row-meta {
    display: inline-flex; align-items: center; gap: 5px;
    color: var(--muted); font-variant-numeric: tabular-nums; flex-shrink: 0;
  }
  .model-track { height: 4px; border-radius: 999px; background: rgba(148, 163, 184, 0.14); overflow: hidden; }
  .model-fill { height: 100%; border-radius: 999px; background: #34d399; }
  .model-fill.legacy { background: rgba(52, 211, 153, 0.48); }

  /* 4. Compact Lists (Worktrees & Recent Runs) */
  .sec-title-group { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
  .recent-controls { display: inline-flex; align-items: center; gap: 5px; flex-shrink: 0; }
  .search-row {
    display: flex; align-items: center; gap: 5px; margin-bottom: 8px;
  }
  .search-input { padding: 4px 8px; font-size: 11px; }
  .pager-bar {
    margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap;
  }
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

  .job-tip {
    position: fixed; z-index: 90; pointer-events: none;
    max-width: min(300px, calc(100vw - 18px)); min-width: 180px;
    padding: 8px 10px; border-radius: 8px;
    background: color-mix(in srgb, var(--vscode-editorHoverWidget-background, #181b21) 96%, transparent);
    color: var(--vscode-editorHoverWidget-foreground, var(--fg));
    border: 1px solid var(--border-strong);
    box-shadow: 0 10px 26px rgba(0, 0, 0, 0.42);
    backdrop-filter: blur(8px);
    font-size: 11.5px; line-height: 1.45;
    opacity: 0; transform: translateY(3px);
    transition: opacity 0.14s ease, transform 0.14s ease;
    word-break: break-word;
  }
  .job-tip.show { opacity: 1; transform: translateY(0); }
  .job-tip-title {
    font-weight: 500; color: var(--fg); margin-bottom: 5px;
    display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
  }
  .job-tip-meta {
    display: flex; align-items: center; flex-wrap: wrap; gap: 3px 6px;
    font-size: 10px; color: var(--muted); font-family: var(--mono);
  }
  .job-tip-meta span + span::before {
    content: '·'; margin-right: 6px; opacity: 0.45;
  }
  .job-tip-err {
    margin-top: 6px; padding-top: 5px; border-top: 1px solid var(--border);
    font-size: 10.5px; color: #fda4af; font-family: var(--mono);
    display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
  }
  .hidden { display: none !important; }
`;

module.exports = { STUDIO_CSS };
