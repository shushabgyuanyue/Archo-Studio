/* Archo Studio — 纯只读单次运行策略工作台控制器
 * 保证：打开或刷新仅调用 GET /api/runs/...，不联网取行情、不跑回测、不写归档；
 * 切换标的与刷新状态保留当前滚动位置和图表缩放窗口。
 */
(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    view: "view-workbench",
    runId: new URLSearchParams(window.location.search).get("run_id") || null,
    run: null,
    runs: [],
    previousSuccess: null,
    lastUpdatedAt: null,
    decisionFilter: "入选",
    searchQuery: "",
    selectedSymbol: null,
    // Per-symbol chart zoom window { count } preserved across refreshes
    zoomBySymbol: {},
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

  async function apiGet(url) {
    const r = await fetch(url, { cache: "no-store" });
    return r.json();
  }

  function renderTopBar() {
    const run = state.run;
    const sel = $("runSelect");
    const prevVal = sel.value;
    sel.innerHTML = "";
    if (!state.runs.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "暂无运行记录";
      sel.appendChild(opt);
    } else {
      state.runs.forEach((r) => {
        const opt = document.createElement("option");
        opt.value = r.run_id;
        opt.textContent = `${r.trade_date || "--"} · ${r.source_label} · ${r.run_id.slice(-6)}`;
        sel.appendChild(opt);
      });
      sel.value = (run && run.run_id) || prevVal || state.runs[0].run_id;
    }

    const srcEl = $("sourceBadge");
    if (!run) {
      srcEl.classList.add("hidden");
      $("strategyBadge").textContent = "未加载运行";
      $("dataAsOfText").textContent = "数据截至：--";
      $("runStatusPill").textContent = "等待任务";
      $("runStatusPill").className = "status-pill";
      return;
    }

    const sm = (run.stage1 && run.stage1.source_mode) || "";
    srcEl.className = "source-badge " + (sm === "iwencai_live" ? "src-live" : sm === "iwencai_import" ? "src-import" : "src-demo");
    srcEl.textContent = (run.stage1 && run.stage1.source_label) || "--";

    const st = run.strategy || {};
    $("strategyBadge").textContent = `${st.name || st.id || "--"} ${st.version || ""}`.trim();
    $("dataAsOfText").textContent = `数据截至：${run.data_as_of || "未获取"}`;

    const stPill = $("runStatusPill");
    stPill.textContent = run.status_label || run.status || "--";
    stPill.className =
      "status-pill " +
      (run.status === "completed" ? "st-ok" : run.status === "failed" ? "st-fail" : "st-wait");
  }

  function renderFailedBanner() {
    const run = state.run;
    const banner = $("failedBanner");
    if (!run || run.status !== "failed") {
      banner.classList.add("hidden");
      return;
    }
    banner.classList.remove("hidden");
    $("failedBannerTitle").textContent = `本次运行（${run.trade_date || "--"} · ${run.stage1?.source_label || "--"}）${run.status_label || "失败"}`;
    $("failedBannerError").textContent = run.error || "问财未取得结果";

    const btn = $("btnOpenPrevSuccess");
    const prev = state.previousSuccess;
    if (prev) {
      btn.classList.remove("hidden");
      btn.textContent = `查看上一份成功结果（${prev.trade_date} · ${prev.source_label} · ${prev.status_label}）`;
      btn.onclick = () => loadRun(prev.run_id, true);
    } else {
      btn.classList.add("hidden");
    }
  }

  function renderWatchlist() {
    const run = state.run;
    const scrollEl = $("watchlistScroll");
    const prevScroll = scrollEl.scrollTop;
    const listEl = $("candidateList");
    listEl.innerHTML = "";

    if (!run) {
      $("cntFocus").textContent = "0";
      $("cntUnverified").textContent = "0";
      $("cntExcluded").textContent = "0";
      $("stage1CountText").textContent = "一筛候选：0 只";
      return;
    }

    const counts = run.counts || {};
    $("cntFocus").textContent = String(counts.focus || 0);
    $("cntUnverified").textContent = String(counts.unverified || 0);
    $("cntExcluded").textContent = String(counts.excluded || 0);
    $("stage1CountText").textContent = `一筛候选：${counts.stage1_candidates || 0} 只`;

    const q = state.searchQuery.trim().toLowerCase();
    const items = (run.candidates || []).filter(
      (c) =>
        c.decision === state.decisionFilter &&
        (!q || c.symbol.toLowerCase().includes(q) || (c.name || "").toLowerCase().includes(q))
    );

    if (!items.length) {
      listEl.innerHTML = `<div class="muted-text" style="padding:10px 6px;">当前分类暂无标的</div>`;
      return;
    }

    items.forEach((c) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "stock-row" + (state.selectedSymbol === c.symbol ? " active" : "");
      btn.innerHTML = `
        <div class="stock-row-top">
          <span class="stock-row-left">
            <span class="stock-row-name">${c.name}</span>
            <span class="stock-row-code">${c.symbol}</span>
          </span>
          <span class="stock-row-pct ${pctClass(c.change_pct)}">${fmtPct(c.change_pct)}</span>
        </div>
        <div class="stock-row-reason">${c.short_reason || ""}</div>
      `;
      btn.addEventListener("click", () => {
        state.selectedSymbol = c.symbol;
        renderWatchlist();
        renderDetail();
        closeDrawers();
      });
      listEl.appendChild(btn);
    });

    scrollEl.scrollTop = prevScroll;
  }

  function findActiveCandidate() {
    const run = state.run;
    if (!run || !(run.candidates || []).length) return null;
    let found = (run.candidates || []).find((c) => c.symbol === state.selectedSymbol);
    if (!found) {
      found = (run.candidates || []).find((c) => c.decision === state.decisionFilter) || run.candidates[0];
      state.selectedSymbol = found.symbol;
    }
    return found;
  }

  function drawChartForCandidate(cand) {
    const canvas = $("mainChartCanvas");
    const emptyEl = $("chartEmptyState");
    const allBars = (cand && cand.bars) || [];

    if (!allBars.length) {
      emptyEl.classList.remove("hidden");
      $("chartEmptyTitle").textContent = `${cand.name}（${cand.symbol}）未获取完整 K 线`;
      $("chartEmptySub").textContent = cand.exclude_reason || "缺数据按规则标为待核实，不猜测、不用 0 替代。";
      const ctx = canvas.getContext("2d");
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      $("zoomHint").textContent = "无 K 线";
      return;
    }

    emptyEl.classList.add("hidden");
    const z = state.zoomBySymbol[cand.symbol];
    const visCount = z ? Math.max(10, Math.min(allBars.length, z.count)) : allBars.length;
    const sliced = allBars.slice(allBars.length - visCount);
    $("zoomHint").textContent = visCount < allBars.length ? `近 ${visCount} 日（滚轮缩放）` : `全部 ${allBars.length} 日（滚轮缩放）`;

    ArchoChart.draw(canvas, {
      bars: sliced,
      annotations: cand.annotations || [],
      period: "daily",
    });
  }

  function renderDetail() {
    const run = state.run;
    const emptyRun = $("emptyRunState");
    const grid = $("workbenchGrid");

    if (!run) {
      emptyRun.classList.remove("hidden");
      grid.classList.add("hidden");
      return;
    }
    emptyRun.classList.add("hidden");
    grid.classList.remove("hidden");
    $("runIdFoot").textContent = `run_id：${run.run_id}`;

    const cand = findActiveCandidate();
    if (!cand) {
      $("activeStockName").textContent = "无候选标的";
      $("activeStockCode").textContent = "------";
      $("activeDecisionBadge").textContent = run.status_label || "--";
      $("activeDecisionBadge").className = "decision-badge";
      $("activeStockPrice").textContent = "--";
      $("activeStockPct").textContent = "--";
      $("activeStockTime").textContent = `数据截至：${run.data_as_of || "--"}`;
      $("chartEmptyState").classList.remove("hidden");
      $("chartEmptyTitle").textContent = run.error || "本次运行无候选标的";
      $("chartEmptySub").textContent = "请查看顶栏运行状态或切换其他已保存的 run_id。";
      $("whyBodyText").textContent = run.error || "--";
      $("evidenceRefsList").innerHTML = "";
      $("stillConfirmList").innerHTML = "";
      renderRawEvidence(run, null);
      return;
    }

    $("activeStockName").textContent = cand.name;
    $("activeStockCode").textContent = cand.symbol;
    const db = $("activeDecisionBadge");
    db.textContent = cand.decision;
    db.className =
      "decision-badge " +
      (cand.decision === "入选" ? "d-focus" : cand.decision === "待核实" ? "d-unverified" : "d-excluded");

    $("activeStockPrice").textContent =
      cand.latest_price !== null && cand.latest_price !== undefined ? Number(cand.latest_price).toFixed(2) : "未获取";
    const pctEl = $("activeStockPct");
    pctEl.textContent = fmtPct(cand.change_pct);
    pctEl.className = "stock-pct " + pctClass(cand.change_pct);
    $("activeStockTime").textContent = `K线截至：${cand.data_time || "未获取"}`;

    drawChartForCandidate(cand);

    // 右侧证据栏（保留滚动位置）
    const evScroll = $("evidenceScroll");
    const prevEvTop = evScroll.scrollTop;

    $("whyHeading").textContent = cand.decision === "入选" ? "为什么入选" : cand.decision === "排除" ? "为什么排除" : "为何待核实";
    $("whyBodyText").textContent = cand.why_included || cand.exclude_reason || cand.short_reason || "--";

    const refsEl = $("evidenceRefsList");
    refsEl.innerHTML = (cand.evidence_refs || []).map((r) => `<li>${r}</li>`).join("");

    const cfEl = $("stillConfirmList");
    const confirms = cand.still_to_confirm || [];
    cfEl.innerHTML = confirms.length
      ? confirms.map((x) => `<li>${x}</li>`).join("")
      : '<li class="muted-text">暂无额外待核实项</li>';

    renderRawEvidence(run, cand);
    evScroll.scrollTop = prevEvTop;
  }

  function renderRawEvidence(run, cand) {
    const s1 = run.stage1 || {};
    $("rawSourceVal").textContent = `${s1.source_label || "--"}（${s1.source_mode || "--"}）`;
    $("rawTimeVal").textContent = s1.queried_at || "--";
    $("rawQueryVal").textContent = s1.query || "--";
    const raw = (cand && cand.stage1_raw) || {};
    $("rawCandVal").textContent = cand
      ? raw.ths_stage1_reason || `${cand.name} (${cand.symbol})`
      : "无";
  }

  async function loadRun(runId = null, force = false) {
    const target = runId ? `/api/runs/${encodeURIComponent(runId)}` : "/api/runs/latest";
    const qs = !force && state.lastUpdatedAt && (!runId || runId === (state.run && state.run.run_id))
      ? `?since_updated=${encodeURIComponent(state.lastUpdatedAt)}`
      : "";
    try {
      const res = await apiGet(target + qs);
      if (!res.ok) return;
      if (res.unchanged) return;

      const prevRunId = state.run && state.run.run_id;
      state.run = res.run || null;
      state.runs = res.runs || [];
      state.previousSuccess = res.previous_success || null;
      state.lastUpdatedAt = state.run ? state.run.updated_at : null;
      if (state.run) {
        state.runId = state.run.run_id;
        // Sync URL query param without reloading page so refresh keeps exact run_id
        const u = new URL(window.location.href);
        if (u.searchParams.get("run_id") !== state.run.run_id) {
          u.searchParams.set("run_id", state.run.run_id);
          window.history.replaceState({}, "", u.toString());
        }
        if (prevRunId !== state.run.run_id) {
          state.selectedSymbol = null;
        }
      }
      renderTopBar();
      renderFailedBanner();
      renderWatchlist();
      renderDetail();
    } catch (err) {
      console.error("Read-only run fetch failed:", err);
    }
  }

  async function loadPnlReadonly() {
    try {
      const d = await apiGet("/api/pnl");
      if (!d.ok) return;
      const latest = (d.records || [])[0];
      $("pnlReturnVal").textContent = (latest && latest.return_pct) || "未填写";
      $("pnlRatioVal").textContent = (latest && latest.win_loss_ratio) || "未填写";
      $("pnlPeriodVal").textContent = (latest && latest.period) || "未填写";
      const wrap = $("operationLogList");
      const logs = d.logs || [];
      wrap.innerHTML = logs.length
        ? logs
            .map(
              (lg) => `<article class="log-entry">
                <div class="log-entry-head">${lg.timestamp || ""}${lg.symbol ? " · " + lg.symbol : ""}</div>
                <div class="log-entry-title">${lg.title || "操作日志"}</div>
                <p class="log-entry-text">${lg.text || ""}</p>
              </article>`
            )
            .join("")
        : '<div class="muted-text">暂无操作日志</div>';
    } catch (e) {
      console.error(e);
    }
  }

  function closeDrawers() {
    $("appShell").classList.remove("mobile-nav-open");
    $("evidenceRail").classList.remove("open");
    $("sidebarBackdrop").classList.add("hidden");
  }

  function bindEvents() {
    document.querySelectorAll(".side-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.dataset.view;
        document.querySelectorAll(".side-nav-btn").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".view-pane").forEach((p) => p.classList.toggle("active", p.id === state.view));
        $("sidebarWatchlist").classList.toggle("hidden", state.view !== "view-workbench");
        $("pageTitle").textContent = state.view === "view-workbench" ? "策略工作台" : "盈亏与日志";
        closeDrawers();
        if (state.view === "view-pnl") loadPnlReadonly();
        else setTimeout(() => { const c = findActiveCandidate(); if (c) drawChartForCandidate(c); }, 30);
      });
    });

    $("btnToggleSidebar").addEventListener("click", () => {
      if (window.innerWidth <= 800) {
        const open = $("appShell").classList.toggle("mobile-nav-open");
        $("sidebarBackdrop").classList.toggle("hidden", !open);
      } else {
        $("appShell").classList.toggle("folded");
        setTimeout(() => { const c = findActiveCandidate(); if (c) drawChartForCandidate(c); }, 120);
      }
    });

    $("btnToggleEvidence").addEventListener("click", () => {
      const open = $("evidenceRail").classList.toggle("open");
      $("sidebarBackdrop").classList.toggle("hidden", !open);
    });
    $("btnCloseEvidence").addEventListener("click", closeDrawers);
    $("sidebarBackdrop").addEventListener("click", closeDrawers);

    $("runSelect").addEventListener("change", (e) => {
      if (e.target.value) loadRun(e.target.value, true);
    });

    $("btnRefreshRun").addEventListener("click", () => loadRun(state.runId, false));

    $("watchlistSearch").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      renderWatchlist();
    });

    document.querySelectorAll(".d-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        state.decisionFilter = tab.dataset.decision;
        document.querySelectorAll(".d-tab").forEach((t) => t.classList.toggle("active", t === tab));
        renderWatchlist();
      });
    });

    // 图表滚轮缩放（跨刷新保留）
    $("chartStage").addEventListener(
      "wheel",
      (e) => {
        const cand = findActiveCandidate();
        if (!cand || !(cand.bars || []).length) return;
        e.preventDefault();
        const total = cand.bars.length;
        const cur = (state.zoomBySymbol[cand.symbol] && state.zoomBySymbol[cand.symbol].count) || total;
        const delta = e.deltaY > 0 ? 4 : -4;
        state.zoomBySymbol[cand.symbol] = { count: Math.max(10, Math.min(total, cur + delta)) };
        drawChartForCandidate(cand);
      },
      { passive: false }
    );

    $("btnResetZoom").addEventListener("click", () => {
      const cand = findActiveCandidate();
      if (!cand) return;
      delete state.zoomBySymbol[cand.symbol];
      drawChartForCandidate(cand);
    });

    window.addEventListener("resize", () => {
      if (state.view === "view-workbench") {
        const cand = findActiveCandidate();
        if (cand) drawChartForCandidate(cand);
      }
    });
  }

  bindEvents();
  loadRun(state.runId, true);
})();
