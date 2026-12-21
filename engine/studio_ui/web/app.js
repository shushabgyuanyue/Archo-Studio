/* Archo Studio frontend controller — 局部增量更新，保留选中标的、图表周期与滚动位置 */
(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    view: "view-workbench",
    session: null,
    revision: null,
    selectedSymbol: null,
    chartPeriod: "daily",
    highlightDate: null,
    highlightTime: null,
    activeAlertId: null,
    searchQuery: "",
    compareData: null,
    compareSelectedSymbol: null,
    pnlData: null,
  };

  function fmtPct(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "未获取";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  }

  function pctClass(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "pct-flat";
    const n = Number(v);
    return n > 0 ? "pct-up" : n < 0 ? "pct-down" : "pct-flat";
  }

  function showToast(msg) {
    const t = $("toast");
    t.textContent = msg;
    t.classList.remove("hidden");
    clearTimeout(t._timer);
    t._timer = setTimeout(() => t.classList.add("hidden"), 2600);
  }

  async function apiGet(url) {
    const r = await fetch(url, { cache: "no-store" });
    return r.json();
  }

  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return r.json();
  }

  function getAllSelectableStocks() {
    if (!state.session) return [];
    const map = new Map();
    for (const s of state.session.stage2_focus || []) map.set(s.symbol, s);
    for (const s of state.session.new_anomalies || []) {
      if (!map.has(s.symbol)) map.set(s.symbol, s);
    }
    for (const s of state.session.stage2_excluded || []) {
      if (!map.has(s.symbol)) map.set(s.symbol, s);
    }
    for (const s of state.session.stage2_unverified || []) {
      if (!map.has(s.symbol)) map.set(s.symbol, s);
    }
    return Array.from(map.values());
  }

  function findStock(symbol) {
    return getAllSelectableStocks().find((s) => s.symbol === symbol) || null;
  }

  function renderTopBar() {
    const s = state.session;
    if (!s) return;
    const titles = {
      "view-workbench": "工作台",
      "view-replay": "策略回放",
      "view-pnl": "盈亏日志",
    };
    $("pageTitle").textContent = titles[state.view] || "工作台";
    $("tradeDateBadge").textContent = s.trade_date || "--";
    $("demoBadge").classList.toggle("hidden", !s.is_demo);
    $("taskPillText").textContent = s.task_status || "就绪";

    const st = s.strategy || {};
    $("strategyBadge").textContent = `${st.name || "未选策略"} ${st.version || ""}`.trim();

    const modeEl = $("modeBadge");
    modeEl.classList.remove("mode-replay", "mode-premarket", "mode-live");
    if (s.mode === "replay") {
      modeEl.classList.add("mode-replay");
      modeEl.textContent = `回放 · ${s.replay_time || "--:--"}`;
    } else if (s.mode === "live") {
      modeEl.classList.add("mode-live");
      modeEl.textContent = "实盘";
    } else {
      modeEl.classList.add("mode-premarket");
      modeEl.textContent = "盘前";
    }

    const staleAlert = (s.alerts || []).find((a) => a.is_stale);
    if (staleAlert && state.selectedSymbol === staleAlert.symbol) {
      $("dataTimeText").textContent = staleAlert.delay_label || "延迟";
      $("dataTimeText").style.color = "#9a6100";
    } else {
      const t = (s.updated_at || "").slice(11, 19) || "--:--:--";
      $("dataTimeText").textContent = `更新 ${t}`;
      $("dataTimeText").style.color = "";
    }
  }

  function renderWatchlist() {
    const s = state.session;
    if (!s) return;
    const scrollEl = $("watchlistScroll");
    const prevScroll = scrollEl.scrollTop;
    const q = state.searchQuery.trim().toLowerCase();

    const hitSet = new Set((s.alerts || []).filter((a) => a.is_focus_hit && !a.is_stale).map((a) => a.symbol));
    const staleSet = new Set((s.alerts || []).filter((a) => a.is_stale).map((a) => a.symbol));

    const filterFn = (item) =>
      !q || item.symbol.toLowerCase().includes(q) || (item.name || "").toLowerCase().includes(q);

    const focusItems = (s.stage2_focus || []).filter(filterFn);
    const anomalyItems = (s.new_anomalies || []).filter(filterFn);

    $("focusCount").textContent = String(focusItems.length);
    $("anomalyCount").textContent = String(anomalyItems.length);

    const buildRow = (item, isFocus) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "stock-row" + (state.selectedSymbol === item.symbol ? " active" : "");
      const pctText = fmtPct(item.change_pct);
      const pctCls = pctClass(item.change_pct);
      const badges = [];
      if (isFocus && hitSet.has(item.symbol)) badges.push('<span class="mini-badge hit">命中重点</span>');
      if (staleSet.has(item.symbol)) badges.push('<span class="mini-badge warn">延迟</span>');
      btn.innerHTML = `
        <div class="stock-row-top">
          <span class="stock-row-left">
            <span class="stock-row-name">${item.name}</span>
            <span class="stock-row-code">${item.symbol}</span>
          </span>
          <span class="stock-row-pct ${pctCls}">${pctText}</span>
        </div>
        <div class="stock-row-reason">${item.short_reason || item.why_included || ""}</div>
        ${badges.length ? `<div class="stock-row-badges">${badges.join("")}</div>` : ""}
      `;
      btn.addEventListener("click", () => {
        state.selectedSymbol = item.symbol;
        state.highlightDate = null;
        state.highlightTime = null;
        state.activeAlertId = null;
        renderWatchlist();
        renderCenterChart();
        renderAlerts();
        renderTopBar();
        closeMobileSidebars();
      });
      return btn;
    };

    const focusWrap = $("focusList");
    focusWrap.innerHTML = "";
    if (!focusItems.length) {
      focusWrap.innerHTML = '<div class="muted-text" style="padding:6px;">暂无盘前重点标的</div>';
    } else {
      focusItems.forEach((it) => focusWrap.appendChild(buildRow(it, true)));
    }

    const anomWrap = $("anomalyList");
    anomWrap.innerHTML = "";
    if (!anomalyItems.length) {
      anomWrap.innerHTML = '<div class="muted-text" style="padding:6px;">暂无盘中新异动</div>';
    } else {
      anomalyItems.forEach((it) => anomWrap.appendChild(buildRow(it, false)));
    }

    const c1 = (s.stage1_candidates || []).length;
    const ce = (s.stage2_excluded || []).length;
    const cu = (s.stage2_unverified || []).length;
    $("auditSummaryText").textContent = `一筛 ${c1} · 排除 ${ce} · 未验证 ${cu}`;

    scrollEl.scrollTop = prevScroll;
  }

  function renderCenterChart() {
    const s = state.session;
    if (!s) return;
    let stock = findStock(state.selectedSymbol);
    if (!stock && (s.stage2_focus || []).length) {
      stock = s.stage2_focus[0];
      state.selectedSymbol = stock.symbol;
    }
    if (!stock) return;

    $("activeStockName").textContent = stock.name || stock.symbol;
    $("activeStockCode").textContent = stock.symbol;
    $("activeStockSector").textContent = stock.sector || "未获取";

    const isHit = (s.alerts || []).some((a) => a.symbol === stock.symbol && a.is_focus_hit && !a.is_stale);
    $("activeStockHitBadge").classList.toggle("hidden", !isHit);

    $("activeStockPrice").textContent =
      stock.latest_price !== null && stock.latest_price !== undefined ? Number(stock.latest_price).toFixed(2) : "未获取";
    const pctEl = $("activeStockPct");
    pctEl.textContent = fmtPct(stock.change_pct);
    pctEl.className = "stock-pct " + pctClass(stock.change_pct);
    $("activeStockTime").textContent = `资料时间：${stock.data_time || "未获取"}`;

    const bars = stock.bars || [];
    const canvas = $("mainChartCanvas");
    const emptyEl = $("chartEmptyState");

    if (!bars.length) {
      emptyEl.classList.remove("hidden");
      $("chartEmptyTitle").textContent = `${stock.name}（${stock.symbol}）未获取完整行情`;
      $("chartEmptySub").textContent = stock.exclude_reason || "按策略规则标记为未验证，不猜测、不用 0 替代。";
      const ctx = canvas.getContext("2d");
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    } else {
      emptyEl.classList.add("hidden");
      ArchoChart.draw(canvas, {
        bars,
        annotations: stock.annotations || [],
        highlightDate: state.highlightDate,
        highlightTime: state.highlightTime,
        period: state.chartPeriod,
        ticks: stock.intraday_ticks || [],
      });
    }

    $("whyIncludedText").textContent = stock.why_included || stock.exclude_reason || "暂无说明";

    const cf = $("stillConfirmList");
    cf.innerHTML = "";
    const confirms = stock.still_to_confirm || [];
    if (!confirms.length) {
      cf.innerHTML = '<li class="muted-text">无额外待确认项</li>';
    } else {
      confirms.forEach((c) => {
        const li = document.createElement("li");
        li.textContent = c;
        cf.appendChild(li);
      });
    }

    const pos = (s.positions || []).find((p) => p.symbol === stock.symbol);
    const posBox = $("positionReviewBox");
    if (pos) {
      posBox.classList.remove("hidden");
      $("positionReviewText").textContent = `入场策略：${pos.entry_strategy_id} ${pos.entry_strategy_version}（${pos.entry_date}）｜入场依据：${pos.entry_basis}｜今日证据：${pos.today_evidence}`;
    } else {
      posBox.classList.add("hidden");
    }

    $("stage1SourceNote").textContent = `一筛来源：${(s.stage1 && s.stage1.source_label) || "同花顺问财"}`;
  }

  function renderRehearsalPlan() {
    const s = state.session;
    if (!s) return;
    const list = $("rehearsalList");
    list.innerHTML = "";
    const branches = s.rehearsal_plan || [];
    if (!branches.length) {
      list.innerHTML = '<div class="empty-rail">暂无盘前预演计划</div>';
    } else {
      branches.forEach((b) => {
        const div = document.createElement("div");
        div.className = "rehearsal-item" + (b.source === "session_voice_override" ? " is-override" : "");
        div.innerHTML = `
          <div class="rh-line"><span class="rh-tag">触发</span><span>${b.trigger}</span></div>
          <div class="rh-line"><span class="rh-tag">核对</span><span>${b.check}</span></div>
          <div class="rh-line"><span class="rh-tag noact">不做</span><span>${b.no_action}</span></div>
        `;
        list.appendChild(div);
      });
    }

    const removed = s.removed_by_user || [];
    const rn = $("removedNotice");
    if (removed.length) {
      rn.classList.remove("hidden");
      rn.textContent = `当日移出重点：${removed.map((r) => `${r.name}(${r.symbol})`).join("、")} · 仅影响今日计划，策略原版未改动`;
    } else {
      rn.classList.add("hidden");
    }
  }

  function renderAlerts() {
    const s = state.session;
    if (!s) return;
    const wrap = $("alertTimeline");
    const prevScroll = wrap.scrollTop;
    wrap.innerHTML = "";

    const alerts = s.alerts || [];
    const supCount = (s.suppressed_alerts || []).length;
    $("suppressedBadge").textContent = supCount ? `已去重/抑制 ${supCount} 条` : "强相关事件";

    if (!alerts.length) {
      wrap.innerHTML = '<div class="empty-rail">暂无需要复看的变化</div>';
      return;
    }

    alerts.forEach((a) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "alert-card" +
        (state.activeAlertId === a.event_id ? " active" : "") +
        (a.is_stale ? " is-stale" : "");
      btn.innerHTML = `
        <div class="alert-what">${a.name}（${a.symbol}）· ${a.what}</div>
        <div class="alert-rule">${a.rule_hit}</div>
        <div class="alert-meta">
          <span>${a.is_stale ? a.delay_label : a.time}</span>
          <span>${a.source}</span>
        </div>
      `;
      btn.addEventListener("click", () => {
        state.selectedSymbol = a.symbol;
        state.activeAlertId = a.event_id;
        state.highlightDate = a.chart_date || s.trade_date;
        state.highlightTime = a.time;
        renderWatchlist();
        renderCenterChart();
        renderAlerts();
        renderTopBar();
      });
      wrap.appendChild(btn);
    });

    wrap.scrollTop = prevScroll;
  }

  async function refreshSession(force = false) {
    try {
      const url = force || state.revision === null ? "/api/session" : `/api/session?since_rev=${state.revision}`;
      const res = await apiGet(url);
      if (!res.ok || res.unchanged) return;
      state.session = res.session;
      state.revision = res.session.revision;
      if (!state.selectedSymbol && (res.session.stage2_focus || []).length) {
        state.selectedSymbol = res.session.stage2_focus[0].symbol;
      }
      renderTopBar();
      renderWatchlist();
      renderCenterChart();
      renderRehearsalPlan();
      renderAlerts();
    } catch (e) {
      console.error(e);
    }
  }

  /* 视图 2：策略回放 */
  async function loadCompareView() {
    const date = $("replayDateInput").value || "2026-12-18";
    const time = $("replayTimeSelect").value || "09:42:00";
    const va = $("versionASelect").value || "v1.0";
    const vb = $("versionBSelect").value || "v1.1";
    const data = await apiGet(`/api/compare?date=${encodeURIComponent(date)}&time=${encodeURIComponent(time)}&strategy=limit-up-tight&version_a=${encodeURIComponent(va)}&version_b=${encodeURIComponent(vb)}`);
    if (!data.ok) return;
    state.compareData = data;
    renderCompareView();
  }

  function renderCompareView() {
    const d = state.compareData;
    if (!d) return;
    $("onlyACount").textContent = String((d.only_a || []).length);
    $("onlyBCount").textContent = String((d.only_b || []).length);
    const bothAll = [...(d.both_divergent || []), ...(d.both_same || [])];
    $("bothCount").textContent = String(bothAll.length);

    const renderCol = (elId, items, mode) => {
      const el = $(elId);
      el.innerHTML = "";
      if (!items.length) {
        el.innerHTML = '<div class="muted-text">无标的</div>';
        return;
      }
      items.forEach((it) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "compare-item" + (state.compareSelectedSymbol === it.symbol ? " active" : "");
        const reason =
          mode === "only_a"
            ? `A(${d.version_a}) 入选；B(${d.version_b}) 排除：${it.reason_b}`
            : mode === "only_b"
            ? `B(${d.version_b}) 入选；A(${d.version_a}) 排除：${it.reason_a}`
            : it.divergence || `两版均命中 · ${it.stock?.short_reason || ""}`;
        btn.innerHTML = `
          <div class="compare-item-title"><span>${it.name} ${it.symbol}</span><span class="muted-num">${fmtPct(it.stock?.change_pct)}</span></div>
          <div class="compare-item-reason">${reason}</div>
        `;
        btn.addEventListener("click", () => {
          state.compareSelectedSymbol = it.symbol;
          renderCompareView();
          drawCompareChart(it);
        });
        el.appendChild(btn);
      });
    };

    renderCol("onlyAList", d.only_a || [], "only_a");
    renderCol("onlyBList", d.only_b || [], "only_b");
    renderCol("bothList", bothAll, "both");

    // 规则差异 & 不可验证项
    const rd = $("ruleDiffsList");
    rd.innerHTML = (d.rule_diffs || [])
      .map((r) => `<div><strong>${r.label}</strong>：${d.version_a} = ${r.a} vs ${d.version_b} = ${r.b}</div>`)
      .join("") +
      (d.alert_diffs || []).map((a) => `<div><strong>提醒变化</strong>（${a.time} ${a.name}）：${a.diff}</div>`).join("");

    const uv = $("unverifiableList");
    uv.innerHTML = (d.unverifiable_items || [])
      .map((u) => `<div class="unverifiable-item"><strong>[${u.status}] ${u.name} ${u.item}</strong>：${u.reason}</div>`)
      .join("");

    const sr = d.switch_review || {};
    $("switchWindowNote").textContent = sr.window_note || "";
    const se = $("switchEvidenceList");
    se.innerHTML = (sr.recent_evidence || []).map((x) => `<li>${x}</li>`).join("");

    const first = (d.only_a || [])[0] || bothAll[0];
    if (first && !state.compareSelectedSymbol) {
      state.compareSelectedSymbol = first.symbol;
      drawCompareChart(first);
    } else if (state.compareSelectedSymbol) {
      const cur = [...(d.only_a || []), ...(d.only_b || []), ...bothAll].find((x) => x.symbol === state.compareSelectedSymbol);
      if (cur) drawCompareChart(cur);
    }
  }

  function drawCompareChart(item) {
    if (!item || !item.stock) return;
    $("replayChartTitle").textContent = `${item.name}（${item.symbol}）· 回放联动图`;
    $("replayChartSub").textContent = ` ${state.compareData.trade_date} ${state.compareData.replay_time}`;
    ArchoChart.draw($("replayChartCanvas"), {
      bars: item.stock.bars || [],
      annotations: item.stock.annotations || [],
      highlightDate: state.compareData.trade_date,
      period: "daily",
    });
  }

  /* 视图 3：盈亏日志 */
  async function loadPnlView() {
    const data = await apiGet("/api/pnl");
    if (!data.ok) return;
    state.pnlData = data;
    renderPnlView();
  }

  function renderPnlView() {
    const d = state.pnlData;
    if (!d) return;
    const recs = d.records || [];
    const latest = recs[0];
    $("pnlReturnVal").textContent = latest && latest.return_pct ? latest.return_pct : "未填写";
    $("pnlReturnVal").className = "pnl-stat-value " + (latest && latest.return_pct ? (latest.return_pct.startsWith("-") ? "pct-down" : "pct-up") : "");
    $("pnlRatioVal").textContent = latest && latest.win_loss_ratio ? latest.win_loss_ratio : "未填写";
    $("pnlPeriodVal").textContent = latest && latest.period ? latest.period : "未填写";

    const recWrap = $("pnlRecordsList");
    recWrap.innerHTML = "";
    recs.forEach((r) => {
      const card = document.createElement("div");
      card.className = "pnl-record-card";
      card.innerHTML = `
        <div class="pnl-rec-top">
          <span>${r.period || "未填区间"}${r.is_demo ? " · 演示" : ""}</span>
          <button type="button" class="btn btn-subtle btn-sm" data-edit-pnl="${r.id}">纠正</button>
        </div>
        <div class="pnl-rec-nums">
          <span>收益：<strong>${r.return_pct || "留空"}</strong></span>
          <span>盈亏比：<strong>${r.win_loss_ratio || "留空"}</strong></span>
        </div>
        ${r.screenshot_url ? `<img class="pnl-rec-thumb" src="${r.screenshot_url}" alt="盈亏截图" />` : ""}
        ${r.note ? `<div class="muted-text">${r.note}</div>` : ""}
      `;
      card.querySelector("[data-edit-pnl]").addEventListener("click", () => {
        $("pnlDialogTitle").textContent = "纠正盈亏数值";
        $("pnlEditId").value = r.id;
        $("pnlReturnInput").value = r.return_pct || "";
        $("pnlRatioInput").value = r.win_loss_ratio || "";
        $("pnlPeriodInput").value = r.period || "";
        $("pnlNoteInput").value = r.note || "";
        $("pnlDialog").showModal();
      });
      recWrap.appendChild(card);
    });

    const logWrap = $("operationLogList");
    logWrap.innerHTML = "";
    (d.logs || []).forEach((lg) => {
      const div = document.createElement("article");
      div.className = "log-entry";
      div.innerHTML = `
        <div class="log-entry-head">
          <span>${lg.timestamp}</span>
          ${lg.symbol ? `<span>${lg.symbol}</span>` : ""}
          ${lg.is_demo ? '<span class="demo-tag">演示</span>' : ""}
        </div>
        <div class="log-entry-title">${lg.title || "操作日志"}</div>
        <p class="log-entry-text">${lg.text}</p>
      `;
      logWrap.appendChild(div);
    });
  }

  /* 导航与窄屏抽屉 */
  function switchView(viewId) {
    state.view = viewId;
    document.querySelectorAll(".side-nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === viewId));
    document.querySelectorAll(".view-pane").forEach((p) => p.classList.toggle("active", p.id === viewId));
    $("sidebarWatchlist").classList.toggle("hidden", viewId !== "view-workbench");
    $("btnToggleEvidence").style.visibility = viewId === "view-workbench" ? "visible" : "hidden";
    renderTopBar();
    closeMobileSidebars();
    if (viewId === "view-workbench") setTimeout(renderCenterChart, 30);
    if (viewId === "view-replay") loadCompareView();
    if (viewId === "view-pnl") loadPnlView();
  }

  function closeMobileSidebars() {
    $("appShell").classList.remove("mobile-nav-open");
    $("evidenceRail").classList.remove("open");
    $("sidebarBackdrop").classList.add("hidden");
  }

  function openAuditDialog() {
    const s = state.session;
    if (!s) return;
    $("auditQueryText").textContent = `同花顺自然语言一筛：${(s.stage1 && s.stage1.ths_query) || "--"}`;
    const body = $("auditDialogBody");
    const sections = [
      { title: "二筛已排除", items: s.stage2_excluded || [] },
      { title: "缺数据 / 未验证", items: s.stage2_unverified || [] },
      { title: "一筛全部候选", items: s.stage1_candidates || [] },
    ];
    body.innerHTML = sections
      .map(
        (sec) => `
      <div>
        <div class="summary-label">${sec.title}（${sec.items.length}）</div>
        ${
          sec.items.length
            ? sec.items
                .map(
                  (it) =>
                    `<div class="audit-row"><strong>${it.name}（${it.symbol}）</strong> ${
                      it.stage2_status ? `<span class="mini-badge">${it.stage2_status}</span>` : ""
                    }<div class="muted-text" style="margin-top:3px;">${it.exclude_reason || it.ths_stage1_reason || ""}</div></div>`
                )
                .join("")
            : '<div class="muted-text">无</div>'
        }
      </div>
    `
      )
      .join("");
    $("auditDialog").showModal();
  }

  function bindEvents() {
    document.querySelectorAll(".side-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    $("btnToggleSidebar").addEventListener("click", () => {
      if (window.innerWidth <= 800) {
        const open = $("appShell").classList.toggle("mobile-nav-open");
        $("sidebarBackdrop").classList.toggle("hidden", !open);
      } else {
        $("appShell").classList.toggle("folded");
        setTimeout(renderCenterChart, 120);
      }
    });

    $("btnToggleEvidence").addEventListener("click", () => {
      const open = $("evidenceRail").classList.toggle("open");
      $("sidebarBackdrop").classList.toggle("hidden", !open);
    });
    $("btnCloseEvidence").addEventListener("click", closeMobileSidebars);
    $("sidebarBackdrop").addEventListener("click", closeMobileSidebars);

    $("watchlistSearch").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      renderWatchlist();
    });

    document.querySelectorAll(".seg-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.chartPeriod = btn.dataset.period;
        document.querySelectorAll(".seg-item").forEach((b) => b.classList.toggle("active", b === btn));
        renderCenterChart();
      });
    });

    $("btnResetZoom").addEventListener("click", () => {
      state.highlightDate = null;
      state.highlightTime = null;
      state.activeAlertId = null;
      renderCenterChart();
      renderAlerts();
    });

    $("btnInspectAudit").addEventListener("click", openAuditDialog);

    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => $(btn.dataset.close).close());
    });

    // 策略回放切换
    ["replayTimeSelect", "versionASelect", "versionBSelect"].forEach((id) => {
      $(id).addEventListener("change", () => {
        state.compareSelectedSymbol = null;
        loadCompareView();
      });
    });

    $("btnRunWhatif").addEventListener("click", async () => {
      const [param, val] = $("whatifParamSelect").value.split(":");
      const date = $("replayDateInput").value || "2026-12-18";
      const time = $("replayTimeSelect").value || "09:42:00";
      const va = $("versionASelect").value || "v1.0";
      const res = await apiGet(`/api/whatif?date=${encodeURIComponent(date)}&time=${encodeURIComponent(time)}&strategy=limit-up-tight&version=${encodeURIComponent(va)}&param=${encodeURIComponent(param)}&value=${encodeURIComponent(val)}`);
      if (!res.ok) return;
      const bar = $("whatifResultBar");
      bar.classList.remove("hidden");
      const ent = (res.entered || []).map((x) => `${x.name}(${x.symbol})`).join("、") || "无";
      const ext = (res.exited || []).map((x) => `${x.name}(${x.symbol})`).join("、") || "无";
      bar.innerHTML = `<strong>单规则推演（${param} = ${val}）</strong>：新进入 [${ent}] ｜ 移出 [${ext}] ｜ 提醒条数 ${res.base_alert_count} → ${res.sim_alert_count}。<span class="muted-text">（${res.disclaimer}）</span>`;
    });

    // 盈亏截图上传与纠正
    $("btnOpenPnlModal").addEventListener("click", () => {
      $("pnlDialogTitle").textContent = "上传盈亏截图";
      $("pnlEditId").value = "";
      $("pnlForm").reset();
      $("pnlDialog").showModal();
    });

    $("pnlForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const editId = $("pnlEditId").value.trim();
      const payload = {
        return_pct: $("pnlReturnInput").value.trim() || null,
        win_loss_ratio: $("pnlRatioInput").value.trim() || null,
        period: $("pnlPeriodInput").value.trim() || null,
        note: $("pnlNoteInput").value.trim(),
      };
      if (editId) {
        payload.id = editId;
        await apiPost("/api/pnl/correct", payload);
        showToast("已纠正盈亏记录");
      } else {
        const file = $("pnlFileInput").files[0];
        if (file) {
          payload.image_name = file.name;
          payload.image_base64 = await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.readAsDataURL(file);
          });
        }
        await apiPost("/api/pnl/record", payload);
        showToast("已记录盈亏（缺项留空）");
      }
      $("pnlDialog").close();
      loadPnlView();
    });

    // 新增自然语言日志
    $("btnOpenLogModal").addEventListener("click", () => {
      $("logForm").reset();
      $("logDialog").showModal();
    });

    $("logForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      await apiPost("/api/log/add", {
        title: $("logTitleInput").value.trim(),
        symbol: $("logSymbolInput").value.trim() || null,
        text: $("logTextInput").value.trim(),
      });
      $("logDialog").close();
      showToast("已写入操作日志");
      loadPnlView();
    });

    window.addEventListener("resize", () => {
      if (state.view === "view-workbench") renderCenterChart();
      if (state.view === "view-replay" && state.compareData) renderCompareView();
    });
  }

  bindEvents();
  refreshSession(true);
  // 增量轮询：Agent 通过 CLI 修改名单/计划/回放时，仅在 revision 变化时局部刷新，不打断当前查看
  setInterval(() => refreshSession(false), 2500);
})();
