(function () {
  "use strict";

  const POLL_INTERVAL_MS = 8000;
  const DEFAULT_DELIVERABLES_VISIBLE = 3;

  const state = {
    snapshot: null,
    filter: "all",
    generation: "all",
    search: "",
    sort: "default",
    autoRefresh: true,
    expandAllKRs: false,
    expandedCards: new Set(),
    expandedDeliverables: new Set(),
    pendingRoots: new Set(),
    pollTimer: null,
    isFetching: false,
    lastError: null,
  };

  const els = {
    weekBadge: document.getElementById("week-badge"),
    elapsedBadge: document.getElementById("elapsed-badge"),
    liveDot: document.getElementById("live-dot"),
    liveLabel: document.getElementById("live-label"),
    lastSync: document.getElementById("last-sync"),
    btnAutoRefresh: document.getElementById("btn-auto-refresh"),
    btnRefresh: document.getElementById("btn-refresh"),
    bannerArea: document.getElementById("banner-area"),
    kpiTotal: document.getElementById("kpi-total"),
    kpiTotalFoot: document.getElementById("kpi-total-foot"),
    kpiActiveCount: document.getElementById("kpi-active-count"),
    kpiAvgRate: document.getElementById("kpi-avg-rate"),
    kpiAvgFill: document.getElementById("kpi-avg-fill"),
    kpiElapsedMarker: document.getElementById("kpi-elapsed-marker"),
    kpiActiveFoot: document.getElementById("kpi-active-foot"),
    kpiMissingCount: document.getElementById("kpi-missing-count"),
    kpiMissingFoot: document.getElementById("kpi-missing-foot"),
    kpiProactiveOn: document.getElementById("kpi-proactive-on"),
    kpiProactivePaused: document.getElementById("kpi-proactive-paused"),
    kpiProactiveFoot: document.getElementById("kpi-proactive-foot"),
    cntAll: document.getElementById("cnt-all"),
    cntActive: document.getElementById("cnt-active"),
    cntMissing: document.getElementById("cnt-missing"),
    cntProactiveOn: document.getElementById("cnt-proactive-on"),
    cntProactivePaused: document.getElementById("cnt-proactive-paused"),
    searchInput: document.getElementById("search-input"),
    generationSelect: document.getElementById("generation-select"),
    sortSelect: document.getElementById("sort-select"),
    btnToggleAllKRs: document.getElementById("btn-toggle-all-krs"),
    contentRoot: document.getElementById("content-root"),
    footerMeta: document.getElementById("footer-meta"),
    toastContainer: document.getElementById("toast-container"),
  };

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isSafeHttpUrl(rawUrl) {
    if (typeof rawUrl !== "string") return false;
    const cleaned = rawUrl.trim();
    if (!cleaned || /[\u0000-\u0020\u007f]/.test(cleaned)) return false;
    try {
      const parsed = new URL(cleaned);
      return (
        (parsed.protocol === "http:" || parsed.protocol === "https:") &&
        Boolean(parsed.hostname)
      );
    } catch (_err) {
      return false;
    }
  }

  function formatPct(value, digits) {
    if (typeof value !== "number" || Number.isNaN(value)) {
      return "—";
    }
    const d = typeof digits === "number" ? digits : 1;
    const fixed = value.toFixed(d);
    return fixed.replace(/\.0+$/, "") + "%";
  }

  function toneClass(rate) {
    if (typeof rate !== "number") return "tone-low";
    if (rate >= 70) return "tone-high";
    if (rate >= 30) return "tone-mid";
    return "tone-low";
  }

  function cadenceBadgeClass(tier) {
    if (tier === "sprint") return "pill-sprint";
    if (tier === "cruise") return "pill-cruise";
    if (tier === "autopilot") return "pill-autopilot";
    if (tier === "paused") return "pill-paused";
    return "pill-pending";
  }

  function missingReasonBadgeClass(status) {
    if (status === "invalid_json" || status === "invalid_state") {
      return "pill-danger";
    }
    return "pill-pending";
  }

  function formatRelativeTime(isoStr) {
    if (!isoStr) return "未知时间";
    const parsed = Date.parse(isoStr);
    if (Number.isNaN(parsed)) return isoStr;
    const diffSec = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
    if (diffSec < 60) return "刚刚";
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`;
    return `${Math.floor(diffSec / 86400)} 天前`;
  }

  function shortTimestamp(isoStr) {
    if (!isoStr) return "";
    const match = String(isoStr).match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
    if (match) return `${match[1].slice(5)} ${match[2]}`;
    return String(isoStr).slice(0, 16);
  }

  function showToast(message, isError) {
    const node = document.createElement("div");
    node.className = "toast" + (isError ? " toast-error" : "");
    node.textContent = message;
    els.toastContainer.appendChild(node);
    window.setTimeout(() => {
      node.remove();
    }, 3200);
  }

  function setFilter(nextFilter) {
    state.filter = nextFilter;
    document.querySelectorAll(".filter-tabs .tab").forEach((btn) => {
      const active = btn.dataset.filter === nextFilter;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    renderProjects();
  }

  function matchesSearch(project, query) {
    if (!query) return true;
    const q = query.toLowerCase();
    if ((project.name || "").toLowerCase().includes(q)) return true;
    if ((project.state_project_slug || "").toLowerCase().includes(q)) return true;
    if ((project.root || "").toLowerCase().includes(q)) return true;
    if ((project.goal_status_short || "").toLowerCase().includes(q)) return true;
    for (const obj of project.objectives || []) {
      if ((obj.title || "").toLowerCase().includes(q)) return true;
      for (const kr of obj.key_results || []) {
        if ((kr.title || "").toLowerCase().includes(q)) return true;
      }
    }
    for (const deliv of project.recent_deliverables || []) {
      if ((deliv.task_id || "").toLowerCase().includes(q)) return true;
      if ((deliv.thread_title || "").toLowerCase().includes(q)) return true;
      if ((deliv.summary || "").toLowerCase().includes(q)) return true;
    }
    if ((project.main_control_generation_label || "").toLowerCase().includes(q)) return true;
    if ((project.main_control_title || "").toLowerCase().includes(q)) return true;
    const tb = project.truth_board;
    if (tb) {
      for (const line of [
        ...(tb.outcomes || []),
        ...(tb.blockers_and_pitfalls || []),
        ...(tb.highlights || []),
      ]) {
        if (String(line || "").toLowerCase().includes(q)) return true;
      }
    }
    return false;
  }

  function filterProjects(projects) {
    const q = state.search.trim();
    return projects.filter((p) => {
      if (state.filter === "active" && !p.goals_ready) return false;
      if (state.filter === "missing_goals" && p.goals_ready) return false;
      if (state.filter === "proactive_on" && !p.proactive_enabled) return false;
      if (state.filter === "proactive_paused" && p.proactive_enabled) return false;
      if (state.generation !== "all") {
        const gen = p.main_control_generation || "unknown";
        if (gen !== state.generation) return false;
      }
      return matchesSearch(p, q);
    });
  }

  function sortProjects(projects) {
    if (state.sort === "default") return projects;
    const copy = projects.slice();
    copy.sort((a, b) => {
      if (state.sort === "rate_desc") {
        const ra = typeof a.weighted_completion_rate === "number" ? a.weighted_completion_rate : -1;
        const rb = typeof b.weighted_completion_rate === "number" ? b.weighted_completion_rate : -1;
        if (rb !== ra) return rb - ra;
      } else if (state.sort === "rate_asc") {
        const ra = typeof a.weighted_completion_rate === "number" ? a.weighted_completion_rate : 999;
        const rb = typeof b.weighted_completion_rate === "number" ? b.weighted_completion_rate : 999;
        if (ra !== rb) return ra - rb;
      } else if (state.sort === "updated_desc") {
        const ta = Date.parse(a.updated_at || a.state_mtime || "") || 0;
        const tb = Date.parse(b.updated_at || b.state_mtime || "") || 0;
        if (tb !== ta) return tb - ta;
      }
      return (a.name || "").localeCompare(b.name || "", "zh-CN");
    });
    return copy;
  }

  function renderProactiveSwitch(project) {
    const enabled = Boolean(project.proactive_enabled);
    const pending = state.pendingRoots.has(project.root);
    const label = enabled ? "主动推进" : "已暂停";
    const title = enabled
      ? "点击暂停该项目的主动推进（保留周目标展示）"
      : "点击恢复该项目的主动推进";
    return `
      <button
        type="button"
        class="proactive-control"
        role="switch"
        aria-checked="${enabled ? "true" : "false"}"
        aria-label="切换 ${escapeHtml(project.name)} 的主动推进开关"
        data-toggle-root="${escapeHtml(project.root)}"
        data-next-enabled="${enabled ? "false" : "true"}"
        title="${escapeHtml(title)}"
        ${pending ? "disabled" : ""}
      >
        <span class="switch-text">${pending ? "保存中…" : label}</span>
        <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
      </button>
    `;
  }

  function renderObjectiveItem(obj, expanded) {
    const rate = typeof obj.completion_rate === "number" ? obj.completion_rate : 0;
    const clamped = Math.max(0, Math.min(100, rate));
    const tone = toneClass(rate);
    const stag = obj.stagnation || {};
    let stagHtml = "";
    if (stag.breaker_status === "tripped") {
      stagHtml = `<span class="stagnation-tag stagnation-tripped">🔴 停滞熔断 ${escapeHtml(stag.stagnation_hours)}h</span>`;
    } else if (stag.breaker_status === "completed") {
      stagHtml = `<span class="stagnation-tag">✅ 已达成</span>`;
    } else if (stag.breaker_status === "healthy") {
      stagHtml = `<span class="stagnation-tag">🟢 推进正常</span>`;
    }

    const krs = obj.key_results || [];
    let krHtml = "";
    if (krs.length > 0 && !expanded) {
      const chips = krs
        .map((kr) => {
          const doneCls = kr.completion_rate >= 100 ? " kr-chip-done" : "";
          return `<span class="kr-chip${doneCls} tabular" title="${escapeHtml(kr.title)}">${escapeHtml(kr.id)}: ${escapeHtml(kr.value_text)} (${formatPct(kr.completion_rate, 0)})</span>`;
        })
        .join("");
      krHtml = `<div class="kr-chips">${chips}</div>`;
    } else if (krs.length > 0 && expanded) {
      const rows = krs
        .map((kr) => {
          const krRate = typeof kr.completion_rate === "number" ? kr.completion_rate : 0;
          const krClamped = Math.max(0, Math.min(100, krRate));
          const krTone = toneClass(krRate);
          const evidenceHtml = kr.evidence
            ? `<div class="kr-evidence">实证：${escapeHtml(kr.evidence)}</div>`
            : "";
          return `
            <div class="kr-row">
              <div class="kr-row-top">
                <div class="kr-title">
                  <span class="kr-id">${escapeHtml(kr.id)}</span>${escapeHtml(kr.title)}
                </div>
                <div class="kr-metrics tabular">
                  <span class="obj-weight">权重 ${escapeHtml(kr.weight_pct)}%</span>
                  <span>${escapeHtml(kr.value_text)}</span>
                  <strong>${formatPct(krRate, 1)}</strong>
                </div>
              </div>
              <div class="kr-bar-wrap">
                <div class="kr-track"><div class="obj-fill progress-fill ${krTone}" style="width:${krClamped}%"></div></div>
              </div>
              ${evidenceHtml}
            </div>
          `;
        })
        .join("");
      krHtml = `<div class="kr-list">${rows}</div>`;
    }

    return `
      <div class="obj-item">
        <div class="obj-head">
          <div class="obj-title-wrap">
            <span class="obj-id">${escapeHtml(obj.id)}</span>
            <span class="obj-title">${escapeHtml(obj.title)}</span>
          </div>
          <div class="obj-stats tabular">
            <span class="obj-weight">权重 ${escapeHtml(obj.weight_pct)}%</span>
            <span class="obj-rate ${tone}">${formatPct(rate, 1)}</span>
          </div>
        </div>
        <div class="obj-bar-row">
          <div class="obj-track"><div class="obj-fill progress-fill ${tone}" style="width:${clamped}%"></div></div>
          <span class="obj-val tabular">${escapeHtml(obj.value_text)}</span>
          ${stagHtml}
        </div>
        ${krHtml}
      </div>
    `;
  }

  function shortThreadTitle(title) {
    const clean = String(title || "").trim();
    if (!clean) return "";
    const parts = clean.split(/[｜|]/);
    if (parts.length >= 2) {
      const tail = parts[parts.length - 1].trim();
      if (tail) return tail;
    }
    return clean;
  }

  function renderRecentDeliverables(project) {
    const allItems = Array.isArray(project.recent_deliverables)
      ? project.recent_deliverables
      : [];
    if (allItems.length === 0) return "";

    const showAll = state.expandedDeliverables.has(project.root);
    const visibleItems = showAll
      ? allItems
      : allItems.slice(0, DEFAULT_DELIVERABLES_VISIBLE);

    const rowsHtml = visibleItems
      .map((item) => {
        const taskBadge = item.task_id
          ? `<span class="deliverable-task tabular">${escapeHtml(item.task_id)}</span>`
          : "";
        const shortTitle = shortThreadTitle(item.thread_title);
        const containerBadge = shortTitle
          ? `<span class="deliverable-container" title="${escapeHtml(item.thread_title)}">${escapeHtml(shortTitle)}</span>`
          : "";
        const timeText = item.completed_at
          ? `<span class="deliverable-time tabular" title="${escapeHtml(shortTimestamp(item.completed_at) || item.completed_at)}">${escapeHtml(formatRelativeTime(item.completed_at))}</span>`
          : "";

        const safeLinks = (Array.isArray(item.links) ? item.links : []).filter(
          (lnk) => lnk && isSafeHttpUrl(lnk.url)
        );
        const linksHtml =
          safeLinks.length > 0
            ? `<div class="deliverable-links">${safeLinks
                .map(
                  (lnk) =>
                    `<a class="deliverable-link" href="${escapeHtml(lnk.url.trim())}" target="_blank" rel="noopener noreferrer">↗ ${escapeHtml(lnk.label || "查看产物")}</a>`
                )
                .join("")}</div>`
            : "";

        const summaryHtml = item.summary
          ? `<div class="deliverable-summary">${escapeHtml(item.summary)}</div>`
          : "";

        return `
          <div class="deliverable-item">
            <div class="deliverable-meta">
              <div class="deliverable-tags">
                ${taskBadge}
                ${containerBadge}
              </div>
              ${timeText}
            </div>
            ${summaryHtml}
            ${linksHtml}
          </div>
        `;
      })
      .join("");

    const moreToggleHtml =
      allItems.length > DEFAULT_DELIVERABLES_VISIBLE
        ? `<button type="button" class="link-btn link-btn-xs" data-deliverables-root="${escapeHtml(project.root)}">${
            showAll ? "收起" : `全部 ${allItems.length} 条`
          }</button>`
        : "";

    return `
      <div class="deliverables-section">
        <div class="deliverables-head">
          <span class="deliverables-title">最近交付 <span class="deliverables-count tabular">${allItems.length}</span></span>
          ${moreToggleHtml}
        </div>
        <div class="deliverables-list">
          ${rowsHtml}
        </div>
      </div>
    `;
  }

  function renderGenerationBadge(project) {
    const gen = project.main_control_generation || "unknown";
    const label = project.main_control_generation_label || (gen === "v3" ? "🧠 大衍3" : gen === "legacy" ? "⭐ 旧版" : "未标注");
    const cls =
      gen === "v3"
        ? "pill-gen-v3"
        : gen === "legacy"
          ? "pill-gen-legacy"
          : "pill-gen-unknown";
    const tip = project.main_control_title
      ? `主控标题：${project.main_control_title}`
      : gen === "unknown"
        ? "未检测到主控线程代际标注"
        : label;
    return `<span class="pill ${cls}" title="${escapeHtml(tip)}">${escapeHtml(label)}</span>`;
  }

  function renderTruthBoard(project) {
    const tb = project.truth_board;
    if (!tb || typeof tb !== "object") return "";
    const outcomes = Array.isArray(tb.outcomes) ? tb.outcomes : [];
    const blockers = Array.isArray(tb.blockers_and_pitfalls) ? tb.blockers_and_pitfalls : [];
    const highlights = Array.isArray(tb.highlights) ? tb.highlights : [];
    if (outcomes.length === 0 && blockers.length === 0 && highlights.length === 0) {
      return "";
    }

    const blocks = [];
    if (outcomes.length > 0) {
      const items = outcomes
        .map((line) => `<li>${escapeHtml(line)}</li>`)
        .join("");
      blocks.push(`
        <div class="truth-group">
          <div class="truth-group-label truth-label-outcome">真实结果 Outcome</div>
          <ul class="truth-list">${items}</ul>
        </div>
      `);
    }
    if (blockers.length > 0) {
      const items = blockers
        .map((line) => `<li>${escapeHtml(line)}</li>`)
        .join("");
      blocks.push(`
        <div class="truth-group">
          <div class="truth-group-label truth-label-blocker">卡点 / 已否决雷区</div>
          <ul class="truth-list">${items}</ul>
        </div>
      `);
    }
    if (blocks.length === 0 && highlights.length > 0) {
      const items = highlights
        .map((line) => `<li>${escapeHtml(line)}</li>`)
        .join("");
      blocks.push(`
        <div class="truth-group">
          <ul class="truth-list">${items}</ul>
        </div>
      `);
    }

    const updatedHtml = tb.updated_at
      ? `<span class="truth-time tabular" title="${escapeHtml(tb.path || "ops/ceo/truth-board.md")}">${escapeHtml(shortTimestamp(tb.updated_at) || tb.updated_at)}</span>`
      : "";

    return `
      <div class="truth-board-section" data-truth-board="true">
        <div class="truth-board-head">
          <span class="truth-board-title" title="${escapeHtml(tb.title || "一页纸真相板")}">📋 真相板</span>
          ${updatedHtml}
        </div>
        <div class="truth-board-body">
          ${blocks.join("")}
        </div>
      </div>
    `;
  }

  function renderActiveCard(project) {
    const rate = typeof project.weighted_completion_rate === "number" ? project.weighted_completion_rate : 0;
    const clampedRate = Math.max(0, Math.min(100, rate));
    const elapsed = typeof project.elapsed_week_ratio === "number" ? project.elapsed_week_ratio : 0;
    const clampedElapsed = Math.max(0, Math.min(100, elapsed));
    const delta = typeof project.schedule_delta === "number" ? project.schedule_delta : null;
    const tone = toneClass(rate);
    const expanded = state.expandAllKRs || state.expandedCards.has(project.root);
    const isPaused = !project.proactive_enabled;

    let deltaHtml = "";
    if (delta !== null) {
      const sign = delta >= 0 ? "+" : "";
      const cls = delta >= 5 ? "delta-ahead" : delta <= -15 ? "delta-behind" : "delta-even";
      const prefix = delta >= 5 ? "领先进度" : delta <= -15 ? "落后进度" : "进度偏差";
      deltaHtml = `<span class="delta-pill ${cls} tabular">${prefix} ${sign}${delta.toFixed(1)}%</span>`;
    }

    const sourceBadges = (project.source_labels || [])
      .slice(0, 2)
      .map((lbl) => `<span class="pill pill-source">${escapeHtml(lbl)}</span>`)
      .join("");

    const slugHtml =
      project.state_project_slug &&
      project.state_project_slug.toLowerCase() !== (project.name || "").toLowerCase()
        ? `<span class="card-slug">${escapeHtml(project.state_project_slug)}</span>`
        : "";

    const closedBadge =
      project.week_status === "closed_one_shot"
        ? `<span class="pill pill-done">一次性结项</span>`
        : "";

    const pausedBadge = isPaused
      ? `<span class="pill pill-paused">⏸ 已暂停主动推进</span>`
      : "";

    const cadenceChangeBadge =
      project.cadence_change_needed && project.recommended_cadence_tier
        ? `<span class="pill pill-neutral">建议切 ${escapeHtml(project.recommended_cadence_tier)}</span>`
        : "";

    const alerts = [];
    const tripped = project.stagnation_breakers_tripped || [];
    if (tripped.length > 0) {
      const items = tripped
        .map((t) => `${t.objective_id} 停滞 ${t.stagnation_hours}h（窗口 ${t.observation_window_hours}h）`)
        .join("；");
      alerts.push(`<div class="alert-strip alert-strip-danger">🔴 停滞熔断告警：${escapeHtml(items)}</div>`);
    }
    const cronFailed = Number((project.ops_health && project.ops_health.cron_failed) || 0);
    if (cronFailed > 0) {
      alerts.push(
        `<div class="alert-strip alert-strip-warn">⚠️ 定时任务异常：当前存在 ${escapeHtml(cronFailed)} 条失败定时（${escapeHtml((project.ops_health && project.ops_health.note) || "请巡检定时状态")}）</div>`
      );
    }
    for (const w of project.warnings || []) {
      alerts.push(`<div class="alert-strip alert-strip-warn">⚠️ ${escapeHtml(w)}</div>`);
    }

    const totalKRs = (project.objectives || []).reduce(
      (acc, o) => acc + ((o.key_results && o.key_results.length) || 0),
      0
    );

    const objectivesHtml = (project.objectives || [])
      .map((obj) => renderObjectiveItem(obj, expanded))
      .join("");

    let extraDetailHtml = "";
    if (expanded) {
      const note = project.ops_health && project.ops_health.note;
      const ledger = project.ledger_summary;
      const parts = [];
      if (note) {
        parts.push(`<div class="ledger-box"><div class="ledger-title">最近核验备注</div><div>${escapeHtml(note)}</div></div>`);
      }
      if (ledger && (ledger.highlights || []).length > 0) {
        const lis = ledger.highlights.map((line) => `<li>${escapeHtml(line)}</li>`).join("");
        parts.push(
          `<div class="ledger-box"><div class="ledger-title">台账摘要 · ${escapeHtml(ledger.heading)}</div><ul class="ledger-list">${lis}</ul></div>`
        );
      }
      extraDetailHtml = parts.join("");
    }

    const updatedLabel = project.updated_at
      ? `更新于 ${formatRelativeTime(project.updated_at)}（${shortTimestamp(project.updated_at)}）`
      : "暂无更新时间";

    return `
      <article class="project-card ${isPaused ? "is-paused" : ""}" data-root="${escapeHtml(project.root)}">
        <div class="card-head">
          <div class="card-title-wrap">
            <div class="card-title-row">
              <h3 class="card-title">${escapeHtml(project.name)}</h3>
              ${slugHtml}
              ${closedBadge}
            </div>
            <div class="card-badges">
              ${renderGenerationBadge(project)}
              <span class="pill ${cadenceBadgeClass(project.cadence_tier_display)}">${escapeHtml(project.cadence_tier_label)}</span>
              ${pausedBadge}
              ${cadenceChangeBadge}
              ${sourceBadges}
            </div>
          </div>
          ${renderProactiveSwitch(project)}
        </div>

        <div class="progress-hero">
          <div class="progress-hero-top">
            <div>
              <span class="progress-big ${tone} tabular">${formatPct(rate, 2)}</span>
              <span class="kpi-unit">周加权完成率</span>
            </div>
            ${deltaHtml}
          </div>
          <div class="progress-track">
            <div class="progress-fill ${tone}" style="width:${clampedRate}%"></div>
            <div class="elapsed-needle" style="left:${clampedElapsed}%" title="本周时间进度 ${elapsed.toFixed(1)}%"></div>
          </div>
        </div>

        ${alerts.join("")}

        <div class="objectives-list">
          ${objectivesHtml}
        </div>

        ${extraDetailHtml}

        ${renderTruthBoard(project)}

        ${renderRecentDeliverables(project)}

        <div class="card-foot">
          <span class="tabular" title="${escapeHtml(project.root)}">${escapeHtml(project.week_id || project.current_iso_week)} · ${escapeHtml(updatedLabel)}</span>
          <button type="button" class="link-btn" data-expand-root="${escapeHtml(project.root)}">
            ${expanded ? "收起明细" : `展开 KR 明细与摘要${totalKRs > 0 ? ` (${totalKRs} KR)` : ""}`}
          </button>
        </div>
      </article>
    `;
  }

  function renderMissingCard(project) {
    const isPaused = !project.proactive_enabled;
    const isError =
      project.goal_status === "invalid_json" || project.goal_status === "invalid_state";
    const expanded = state.expandedCards.has(project.root);
    const hasObjs = (project.objectives || []).length > 0;

    const reasons = (project.goal_issue_reasons || []).join("；") || project.goal_status_label || "待建立本周目标";
    const sourceBadges = (project.source_labels || [])
      .slice(0, 2)
      .map((lbl) => `<span class="pill pill-source">${escapeHtml(lbl)}</span>`)
      .join("");
    const pausedBadge = isPaused
      ? `<span class="pill pill-paused">⏸ 已暂停主动推进</span>`
      : "";

    let previewHtml = "";
    if (hasObjs && expanded) {
      const objs = project.objectives.map((o) => renderObjectiveItem(o, false)).join("");
      previewHtml = `<div class="objectives-list">${objs}</div>`;
    }

    return `
      <article class="project-card is-missing ${isPaused ? "is-paused" : ""}" data-root="${escapeHtml(project.root)}">
        <div class="card-head">
          <div class="card-title-wrap">
            <div class="card-title-row">
              <h3 class="card-title">${escapeHtml(project.name)}</h3>
            </div>
            <div class="card-badges">
              ${renderGenerationBadge(project)}
              <span class="pill ${missingReasonBadgeClass(project.goal_status)}">${escapeHtml(project.goal_status_short)}</span>
              ${pausedBadge}
              ${sourceBadges}
            </div>
          </div>
          ${renderProactiveSwitch(project)}
        </div>

        <div class="reason-box ${isError ? "is-error" : ""}">
          ${escapeHtml(reasons)}
        </div>

        ${previewHtml}

        ${renderTruthBoard(project)}

        ${renderRecentDeliverables(project)}

        <div class="card-foot">
          <span class="card-path" title="${escapeHtml(project.root)}">${escapeHtml(project.root)}</span>
          ${
            hasObjs
              ? `<button type="button" class="link-btn" data-expand-root="${escapeHtml(project.root)}">${
                  expanded ? "收起参考目标" : `查看旧周/草案目标 (${project.objectives.length})`
                }</button>`
              : ""
          }
        </div>
      </article>
    `;
  }

  function renderOverview() {
    const snap = state.snapshot;
    if (!snap) return;
    const ov = snap.overview || {};
    const meta = snap.meta || {};

    els.weekBadge.textContent = `${ov.current_iso_week || "—"} · ${ov.current_week_period || ""}`;
    els.elapsedBadge.textContent = `周时间进度 ${formatPct(ov.elapsed_week_ratio, 1)}`;
    els.lastSync.textContent = `更新于 ${shortTimestamp(ov.generated_at) || "刚刚"}`;

    els.kpiTotal.textContent = String(ov.total_projects ?? 0);
    const gc = ov.generation_counts || {};
    const totalNotes = [
      `🧠 大衍3 ${gc.v3 ?? 0}`,
      `⭐ 旧版 ${gc.legacy ?? 0}`,
      `未标注 ${gc.unknown ?? 0}`,
    ];
    if ((ov.projects_with_truth_board_count || 0) > 0) {
      totalNotes.push(`真相板 ${ov.projects_with_truth_board_count}`);
    }
    els.kpiTotalFoot.textContent = totalNotes.join(" · ");
    els.kpiActiveCount.textContent = String(ov.active_goals_count ?? 0);
    els.kpiAvgRate.textContent =
      typeof ov.average_completion_rate === "number"
        ? formatPct(ov.average_completion_rate, 1)
        : "—";
    const fillW =
      typeof ov.average_completion_rate === "number"
        ? Math.max(0, Math.min(100, ov.average_completion_rate))
        : 0;
    els.kpiAvgFill.style.width = `${fillW}%`;
    const elapsedW =
      typeof ov.elapsed_week_ratio === "number"
        ? Math.max(0, Math.min(100, ov.elapsed_week_ratio))
        : 0;
    els.kpiElapsedMarker.style.left = `${elapsedW}%`;

    const activeNotes = [];
    if (ov.completed_projects_count > 0) {
      activeNotes.push(`${ov.completed_projects_count} 个已达 100%`);
    }
    if (ov.stagnation_alert_projects_count > 0) {
      activeNotes.push(`🔴 ${ov.stagnation_alert_projects_count} 个停滞熔断`);
    }
    if (ov.cron_failed_projects_count > 0) {
      activeNotes.push(`⚠️ ${ov.cron_failed_projects_count} 个定时告警`);
    }
    els.kpiActiveFoot.textContent =
      activeNotes.length > 0
        ? `平均加权完成率 · ${activeNotes.join(" · ")}`
        : "平均加权完成率 · 竖线标记当前周时间进度";

    els.kpiMissingCount.textContent = String(ov.missing_goals_count ?? 0);
    const bd = ov.missing_breakdown || {};
    const bdParts = [];
    if (bd.missing_state_file) bdParts.push(`缺账本 ${bd.missing_state_file}`);
    if (bd.stale_week) bdParts.push(`滞后旧周 ${bd.stale_week}`);
    if (bd.empty_goals) bdParts.push(`目标为空 ${bd.empty_goals}`);
    if (bd.unconfirmed_goals) bdParts.push(`待确认 ${bd.unconfirmed_goals}`);
    if (bd.invalid_json || bd.invalid_state) {
      bdParts.push(`损坏 ${(bd.invalid_json || 0) + (bd.invalid_state || 0)}`);
    }
    els.kpiMissingFoot.textContent =
      bdParts.length > 0 ? bdParts.join(" · ") : "所有项目本周目标均已就位";

    els.kpiProactiveOn.textContent = String(ov.proactive_enabled_count ?? 0);
    els.kpiProactivePaused.textContent = String(ov.proactive_paused_count ?? 0);

    els.cntAll.textContent = String(ov.total_projects ?? 0);
    els.cntActive.textContent = String(ov.active_goals_count ?? 0);
    els.cntMissing.textContent = String(ov.missing_goals_count ?? 0);
    els.cntProactiveOn.textContent = String(ov.proactive_enabled_count ?? 0);
    els.cntProactivePaused.textContent = String(ov.proactive_paused_count ?? 0);

    const banners = [];
    if (state.lastError) {
      banners.push(`<div class="banner banner-error">刷新异常（保留上次快照）：${escapeHtml(state.lastError)}</div>`);
    }
    if (meta.proactive_config_warning) {
      banners.push(`<div class="banner banner-warn">${escapeHtml(meta.proactive_config_warning)}</div>`);
    }
    if (meta.deliverables_warning) {
      banners.push(`<div class="banner banner-warn">${escapeHtml(meta.deliverables_warning)}</div>`);
    }
    for (const w of meta.discovery_warnings || []) {
      banners.push(`<div class="banner banner-warn">${escapeHtml(w)}</div>`);
    }
    if (banners.length > 0) {
      els.bannerArea.innerHTML = banners.join("");
      els.bannerArea.hidden = false;
    } else {
      els.bannerArea.innerHTML = "";
      els.bannerArea.hidden = true;
    }

    els.footerMeta.textContent = `本次实时聚合耗时 ${meta.collector_ms ?? "—"} ms · 共享开关：${meta.proactive_config_path || ""}`;
  }

  function renderProjects() {
    const snap = state.snapshot;
    if (!snap) return;

    const filtered = sortProjects(filterProjects(snap.projects || []));
    if (filtered.length === 0) {
      els.contentRoot.innerHTML = `<div class="empty-state">当前筛选条件下没有匹配的项目。</div>`;
      return;
    }

    const activeList = filtered.filter((p) => p.goals_ready);
    const missingList = filtered.filter((p) => !p.goals_ready);

    const sections = [];
    if (activeList.length > 0) {
      sections.push(`
        <section>
          <div class="section-header">
            <h2 class="section-title">本周目标推进中（${activeList.length}）</h2>
            <span class="section-sub">展示每项目加权进度、各条子目标当前值/目标值、权重与主动推进控制</span>
          </div>
          <div class="cards-grid">
            ${activeList.map(renderActiveCard).join("")}
          </div>
        </section>
      `);
    }

    if (missingList.length > 0) {
      sections.push(`
        <section>
          <div class="section-header">
            <h2 class="section-title">本周未设目标 / 待补齐项目（${missingList.length}）</h2>
            <span class="section-sub">标出缺失账本、滞后旧周、空目标、待确认或损坏 JSON 原因，同样可一键暂停主动推进</span>
          </div>
          <div class="missing-grid">
            ${missingList.map(renderMissingCard).join("")}
          </div>
        </section>
      `);
    }

    els.contentRoot.innerHTML = sections.join("");
  }

  async function fetchSnapshot() {
    if (state.isFetching) return;
    state.isFetching = true;
    try {
      const resp = await fetch("/api/dashboard", { cache: "no-store" });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const data = await resp.json();
      state.snapshot = data;
      state.lastError = null;
      els.liveDot.classList.remove("is-offline");
      els.liveDot.classList.toggle("is-paused", !state.autoRefresh);
      renderOverview();
      renderProjects();
    } catch (err) {
      state.lastError = err instanceof Error ? err.message : String(err);
      els.liveDot.classList.add("is-offline");
      renderOverview();
    } finally {
      state.isFetching = false;
    }
  }

  async function toggleProactive(projectRoot, nextEnabled) {
    if (!projectRoot || state.pendingRoots.has(projectRoot)) return;
    state.pendingRoots.add(projectRoot);
    renderProjects();

    try {
      const resp = await fetch("/api/proactive", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          project_root: projectRoot,
          proactive_enabled: nextEnabled,
        }),
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || !payload.ok) {
        throw new Error(payload.error || `HTTP ${resp.status}`);
      }

      if (state.snapshot) {
        if (payload.overview) {
          state.snapshot.overview = payload.overview;
        }
        if (payload.project) {
          const idx = state.snapshot.projects.findIndex(
            (p) => p.root === payload.project.root
          );
          if (idx >= 0) {
            state.snapshot.projects[idx] = payload.project;
          }
        }
      }

      const name = (payload.updated && payload.updated.project_name) || projectRoot;
      showToast(
        nextEnabled
          ? `已开启「${name}」的主动推进`
          : `已暂停「${name}」的主动推进（已写入共享配置）`,
        false
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      showToast(`切换失败：${msg}`, true);
    } finally {
      state.pendingRoots.delete(projectRoot);
      renderOverview();
      renderProjects();
    }
  }

  function resetPollTimer() {
    if (state.pollTimer) {
      window.clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.autoRefresh) {
      state.pollTimer = window.setInterval(fetchSnapshot, POLL_INTERVAL_MS);
    }
    els.btnAutoRefresh.textContent = state.autoRefresh
      ? `自动刷新: 开 (${POLL_INTERVAL_MS / 1000}s)`
      : "自动刷新: 已暂停";
    els.liveDot.classList.toggle("is-paused", !state.autoRefresh);
  }

  // Wire up controls
  document.querySelectorAll(".filter-tabs .tab").forEach((btn) => {
    btn.addEventListener("click", () => setFilter(btn.dataset.filter || "all"));
  });

  document.querySelectorAll("[data-filter-jump]").forEach((btn) => {
    btn.addEventListener("click", () => setFilter(btn.dataset.filterJump || "all"));
  });

  els.searchInput.addEventListener("input", (e) => {
    state.search = e.target.value || "";
    renderProjects();
  });

  if (els.generationSelect) {
    els.generationSelect.addEventListener("change", (e) => {
      state.generation = e.target.value || "all";
      renderProjects();
    });
  }

  els.sortSelect.addEventListener("change", (e) => {
    state.sort = e.target.value || "default";
    renderProjects();
  });

  els.btnToggleAllKRs.addEventListener("click", () => {
    state.expandAllKRs = !state.expandAllKRs;
    if (!state.expandAllKRs) {
      state.expandedCards.clear();
    }
    els.btnToggleAllKRs.textContent = state.expandAllKRs ? "收起全部 KR" : "展开全部 KR";
    renderProjects();
  });

  els.btnRefresh.addEventListener("click", () => {
    fetchSnapshot();
  });

  els.btnAutoRefresh.addEventListener("click", () => {
    state.autoRefresh = !state.autoRefresh;
    resetPollTimer();
    if (state.autoRefresh) fetchSnapshot();
  });

  els.contentRoot.addEventListener("click", (event) => {
    const toggleBtn = event.target.closest("[data-toggle-root]");
    if (toggleBtn) {
      const root = toggleBtn.dataset.toggleRoot;
      const nextEnabled = toggleBtn.dataset.nextEnabled === "true";
      toggleProactive(root, nextEnabled);
      return;
    }

    const expandBtn = event.target.closest("[data-expand-root]");
    if (expandBtn) {
      const root = expandBtn.dataset.expandRoot;
      if (state.expandAllKRs) {
        state.expandAllKRs = false;
        els.btnToggleAllKRs.textContent = "展开全部 KR";
        state.expandedCards.clear();
      } else if (state.expandedCards.has(root)) {
        state.expandedCards.delete(root);
      } else {
        state.expandedCards.add(root);
      }
      renderProjects();
      return;
    }

    const delivBtn = event.target.closest("[data-deliverables-root]");
    if (delivBtn) {
      const root = delivBtn.dataset.deliverablesRoot;
      if (state.expandedDeliverables.has(root)) {
        state.expandedDeliverables.delete(root);
      } else {
        state.expandedDeliverables.add(root);
      }
      renderProjects();
    }
  });

  // Initial load + start polling
  fetchSnapshot();
  resetPollTimer();
})();
