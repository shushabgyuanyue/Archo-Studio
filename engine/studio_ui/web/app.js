/* Archo Studio — 纯只读单次运行策略工作台控制器
 * 支持：重点名单 + 二筛排除原因占比 + 全池任意股票搜索 + 日K(5原语)/5分钟切换 + 操作预演 + 跨刷新保留缩放与滚动
 */
(() => {
  const $ = (id) => document.getElementById(id);

  const _initParams = new URLSearchParams(window.location.search);
  const state = {
    view: _initParams.get("tab") || "view-workbench",
    runId: _initParams.get("run_id") || null,
    selectedDate: _initParams.get("date") || null,
    calYear: null,
    calMonth: null,
    run: null,
    runs: [],
    runsByDate: {},
    availableDates: [],
    previousSuccess: null,
    lastUpdatedAt: null,
    selectedSymbol: null,
    chartPeriod: "daily",
    zoomBySymbol: {},
    searchTimer: null,
  };

  function syncUrlState() {
    const u = new URL(window.location.href);
    u.searchParams.delete("run_id");
    if (state.selectedDate) u.searchParams.set("date", state.selectedDate);
    if (state.view && ["view-workbench", "view-triage", "view-pnl"].includes(state.view)) {
      u.searchParams.set("tab", state.view);
    }
    window.history.replaceState({}, "", u.toString());
  }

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

  function renderMiniCalendar() {
    const grid = $("calGrid");
    if (!grid) return;
    const activeDate = state.selectedDate || (state.availableDates[0] || "2026-12-21");
    if (state.calYear === null || state.calMonth === null) {
      const parts = activeDate.split("-");
      state.calYear = Number(parts[0]) || 2026;
      state.calMonth = (Number(parts[1]) || 12) - 1;
    }
    const y = state.calYear;
    const m = state.calMonth;
    $("calMonthLabel").textContent = `${y}年${m + 1}月`;

    const firstDay = new Date(y, m, 1);
    const startPad = (firstDay.getDay() + 6) % 7; // Monday = 0
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    const validSet = new Set(state.availableDates || []);
    const cells = [];
    for (let i = 0; i < startPad; i++) cells.push('<span class="cal-empty"></span>');
    for (let d = 1; d <= daysInMonth; d++) {
      const dtStr = `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      const hasData = validSet.has(dtStr);
      const isActive = dtStr === activeDate;
      if (hasData) {
        cells.push(
          `<button type="button" class="cal-day has-data${isActive ? " active" : ""}" data-dt="${dtStr}">${d}<i class="cal-dot"></i></button>`
        );
      } else {
        cells.push(`<button type="button" class="cal-day disabled" disabled>${d}</button>`);
      }
    }
    grid.innerHTML = cells.join("");
    grid.querySelectorAll(".cal-day.has-data").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("datePopover").classList.add("hidden");
        selectTradeDate(btn.dataset.dt);
      });
    });
  }

  function renderTopBar() {
    const run = state.run;
    const byDate = {};
    const dates = [];
    state.runs.forEach((r) => {
      if (r.trade_date && !byDate[r.trade_date]) {
        byDate[r.trade_date] = r.run_id;
        dates.push(r.trade_date);
      }
    });
    dates.sort((a, b) => (a < b ? 1 : -1));
    state.runsByDate = byDate;
    state.availableDates = dates;

    const activeDate = (run && run.trade_date) || state.selectedDate || dates[0] || "";
    state.selectedDate = activeDate;
    $("dateTriggerLabel").textContent = activeDate || "选择日期";
    renderMiniCalendar();

    const idx = dates.indexOf(activeDate);
    $("btnPrevDate").disabled = !dates.length || (idx >= 0 && idx >= dates.length - 1);
    $("btnNextDate").disabled = !dates.length || (idx >= 0 && idx <= 0);

    const srcEl = $("sourceBadge");
    const stPill = $("runStatusPill");
    if (!run) {
      srcEl.classList.add("hidden");
      stPill.classList.add("hidden");
      $("strategyBadge").textContent = "未加载运行";
      return;
    }

    if (run.is_demo) {
      srcEl.className = "source-badge src-demo";
      srcEl.textContent = "演示";
      srcEl.classList.remove("hidden");
    } else {
      srcEl.classList.add("hidden");
    }

    const st = run.strategy || {};
    $("strategyBadge").textContent = `${st.name || st.id || "--"} ${st.version || ""} ⚙`.trim();

    if (run.status === "failed") {
      stPill.textContent = run.status_label || "失败";
      stPill.className = "status-pill st-fail";
      stPill.classList.remove("hidden");
    } else {
      stPill.classList.add("hidden");
    }
  }

  function selectTradeDate(dt) {
    if (!dt) return;
    const targetId = state.runsByDate && state.runsByDate[dt];
    if (!targetId) return; // 无记录日期不可选
    state.selectedDate = dt;
    const parts = dt.split("-");
    state.calYear = Number(parts[0]);
    state.calMonth = Number(parts[1]) - 1;
    syncUrlState();
    loadRun(targetId, true);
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
      $("stage1CountText").textContent = "一筛候选：0 只";
      $("topInsightsBar").classList.add("hidden");
      $("breakdownBox").classList.add("hidden");
      $("sectorBox").classList.add("hidden");
      return;
    }

    const counts = run.counts || {};
    const focusItems = (run.candidates || []).filter((c) => c.decision === "入选");
    $("cntFocus").textContent = String(focusItems.length);
    $("stage1CountText").textContent = `一筛 ${counts.stage1_candidates || 0} 只 → 重点 ${counts.focus || 0} 只`;

    if (!focusItems.length) {
      listEl.innerHTML = `<div class="muted-text" style="padding:8px 4px;">本次运行暂无入选重点标的</div>`;
    } else {
      focusItems.forEach((c) => {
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
    }

    function renderCalloutDonut(container, segments, centerNum, centerSub, onSliceClick) {
      const W = 480;
      const H = 122;
      const cx = W / 2;
      const cy = H / 2;
      const r = 40;
      const strokeW = 10;
      const circ = 2 * Math.PI * r;
      const total = segments.reduce((acc, s) => acc + (s.value || 0), 0) || 1;

      let accVal = 0;
      const enriched = segments.map((seg, idx) => {
        const startFrac = accVal / total;
        const frac = (seg.value || 0) / total;
        const midFrac = startFrac + frac / 2;
        accVal += seg.value || 0;
        const midAngle = -Math.PI / 2 + midFrac * Math.PI * 2;
        return { ...seg, idx, startFrac, frac, midAngle };
      });

      const circles = enriched
        .map((seg) => {
          const dash = Math.max(0, seg.frac * circ - 1.3);
          const off = seg.startFrac * circ;
          return `<circle class="donut-seg${seg.key ? " clickable" : ""}" data-idx="${seg.idx}" cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${seg.color}" stroke-width="${strokeW}" stroke-dasharray="${dash.toFixed(2)} ${(circ - dash).toFixed(2)}" stroke-dashoffset="${(-off).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})"><title>${seg.label}：${seg.value}只 (${seg.pct}%)</title></circle>`;
        })
        .join("");

      // Only draw clean callout leader lines for clickable named segments (max 3 right + 3 left, zero overlap)
      const labeled = enriched.filter((s) => s.key).slice(0, 6);
      const rightItems = [];
      const leftItems = [];
      labeled.forEach((s, i) => {
        if (i < Math.ceil(labeled.length / 2)) rightItems.push(s);
        else leftItems.push(s);
      });

      const ySlots = (n) => (n === 1 ? [cy] : n === 2 ? [34, 88] : [20, 61, 102]);
      const callouts = [];

      const buildSide = (items, isRight) => {
        const slots = ySlots(items.length);
        // Sort vertically by natural arc anchor y so leader lines never cross
        const ordered = [...items].sort((a, b) => Math.sin(a.midAngle) - Math.sin(b.midAngle));
        ordered.forEach((seg, i) => {
          const ty = slots[i];
          const outerR = r + strokeW / 2 + 2;
          const ax = cx + Math.cos(seg.midAngle) * outerR;
          const ay = cy + Math.sin(seg.midAngle) * outerR;
          const bendX = isRight ? cx + outerR + 18 : cx - outerR - 18;
          const endX = isRight ? cx + outerR + 40 : cx - outerR - 40;
          const textX = isRight ? endX + 6 : endX - 6;
          const anchor = isRight ? "start" : "end";
          const shortLbl = seg.label.length > 8 ? seg.label.slice(0, 8) : seg.label;
          callouts.push(`
            <g class="callout-group" data-idx="${seg.idx}">
              <polyline points="${ax.toFixed(1)},${ay.toFixed(1)} ${bendX.toFixed(1)},${ty.toFixed(1)} ${endX.toFixed(1)},${ty.toFixed(1)}" fill="none" stroke="#a1a1aa" stroke-width="0.9" />
              <circle cx="${endX.toFixed(1)}" cy="${ty.toFixed(1)}" r="2.2" fill="${seg.color}" />
              <text x="${textX.toFixed(1)}" y="${(ty - 2).toFixed(1)}" text-anchor="${anchor}" class="callout-name">${shortLbl}</text>
              <text x="${textX.toFixed(1)}" y="${(ty + 11).toFixed(1)}" text-anchor="${anchor}" class="callout-val">${seg.value}只 · ${seg.pct}%</text>
            </g>
          `);
        });
      };

      buildSide(rightItems, true);
      buildSide(leftItems, false);

      container.innerHTML = `
        <svg viewBox="0 0 ${W} ${H}" class="callout-donut-svg" role="img" aria-label="${centerSub} ${centerNum}">
          <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#f0f0f3" stroke-width="${strokeW}" />
          ${circles}
          ${callouts.join("")}
          <text x="${cx}" y="${cy - 2}" text-anchor="middle" class="donut-center-num">${centerNum}</text>
          <text x="${cx}" y="${cy + 13}" text-anchor="middle" class="donut-center-sub">${centerSub}</text>
        </svg>
      `;

      const bindClick = (el) => {
        const seg = enriched[Number(el.dataset.idx)];
        if (seg && seg.key && onSliceClick) onSliceClick(seg.key);
      };
      container.querySelectorAll(".donut-seg.clickable, .callout-group").forEach((el) => {
        el.addEventListener("click", () => bindClick(el));
      });
    }

    // 克制低饱和金融色盘（区分清晰但不刺眼，与黑白灰底板协调）
    const mutedDonutPalette = ["#9f3a38", "#b47329", "#3b5b7a", "#5c667a", "#3d7468", "#7d8590"];
    const treemapPalette = [
      { bg: "#2f4858", ink: "#ffffff" },
      { bg: "#466373", ink: "#ffffff" },
      { bg: "#7d4f47", ink: "#ffffff" },
      { bg: "#5b6d5b", ink: "#ffffff" },
      { bg: "#8c6d46", ink: "#ffffff" },
      { bg: "#64697d", ink: "#ffffff" },
      { bg: "#7c858e", ink: "#ffffff" },
      { bg: "#9aa1a9", ink: "#1c1d20" },
    ];

    function renderSectorTreemap(container, items, totalS1, onTileClick) {
      if (!container || !items.length) return;
      const top = items.slice(0, 8);
      // Row 1: Top 3 sectors; Row 2: Next up to 5 sectors (area proportional via flex-grow)
      const row1 = top.slice(0, 3);
      const row2 = top.slice(3, 8);
      const sum1 = row1.reduce((a, b) => a + (b.count || 0), 0) || 1;
      const sum2 = row2.reduce((a, b) => a + (b.count || 0), 0);

      const renderRow = (rowItems, offsetIdx, rowGrow) => {
        const tiles = rowItems
          .map((s, idx) => {
            const pal = treemapPalette[(offsetIdx + idx) % treemapPalette.length];
            return `
              <button type="button" class="treemap-tile" data-sector="${s.sector}" style="flex:${Math.max(1, s.count)} 1 0;background:${pal.bg};color:${pal.ink};" title="${s.sector}：${s.count} 只（占初筛 ${s.pct}%）">
                <span class="tm-name">${s.sector}</span>
                <span class="tm-meta">${s.count}只 · ${s.pct}%</span>
              </button>
            `;
          })
          .join("");
        return `<div class="treemap-row" style="flex:${rowGrow} 1 0;">${tiles}</div>`;
      };

      const rowsHtml = row2.length
        ? renderRow(row1, 0, Math.max(52, Math.round((sum1 / (sum1 + sum2)) * 100))) +
          renderRow(row2, 3, Math.max(40, Math.round((sum2 / (sum1 + sum2)) * 100)))
        : renderRow(row1, 0, 100);

      container.innerHTML = `<div class="treemap-grid">${rowsHtml}</div>`;
      container.querySelectorAll(".treemap-tile").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (onTileClick && btn.dataset.sector) onTileClick(btn.dataset.sector);
        });
      });
    }

    // 1. 近期涨停热点板块（矩形热力方块图，面积按家数，点击穿透看全部）
    const secDist = ((run.stage1 && run.stage1.sector_distribution) || []).slice(0, 8);
    const secBox = $("sectorBox");
    if (secDist.length) {
      secBox.classList.remove("hidden");
      const totalS1 = counts.stage1_candidates || 0;
      $("cntStage1Sec").textContent = `初筛 ${totalS1} 只 · 面积按家数 · 点击看全部`;
      renderSectorTreemap($("sectorTreemapWrap"), secDist, totalS1, (secKey) => openDrilldown("sector", secKey));
    } else {
      secBox.classList.add("hidden");
    }

    // 2. 二筛排除原因（低饱和金融色盘外拉折线环形图）
    const summary = run.stage2_summary || {};
    const bd = summary.breakdown || [];
    const bdBox = $("breakdownBox");
    if (bd.length) {
      bdBox.classList.remove("hidden");
      const totalEx = summary.excluded_or_unverified_count || 0;
      $("cntNonFocus").textContent = "点击扇区或标签看全部";
      const bdSegs = bd.slice(0, 6).map((it, i) => ({
        key: it.reason,
        label: it.reason.replace(/（.*?）/g, ""),
        value: it.count,
        pct: it.pct_of_pool,
        color: mutedDonutPalette[i % mutedDonutPalette.length],
      }));
      renderCalloutDonut($("bdDonutWrap"), bdSegs, String(totalEx), "二筛排除", (reasonKey) => openDrilldown("reason", reasonKey));
    } else {
      bdBox.classList.add("hidden");
    }

    $("topInsightsBar").classList.toggle("hidden", !bd.length && !secDist.length);

    scrollEl.scrollTop = prevScroll;
  }

  function findActiveCandidate() {
    const run = state.run;
    if (!run || !(run.candidates || []).length) return null;
    let found = (run.candidates || []).find((c) => c.symbol === state.selectedSymbol);
    if (!found) {
      found = (run.candidates || []).find((c) => c.decision === "入选") || run.candidates[0];
      state.selectedSymbol = found.symbol;
    }
    return found;
  }

  function drawChartForCandidate(cand) {
    const canvas = $("mainChartCanvas");
    const emptyEl = $("chartEmptyState");

    if (state.chartPeriod === "5m") {
      const bars5m = (cand && cand.bars_5m) || [];
      if (!bars5m.length) {
        emptyEl.classList.remove("hidden");
        $("chartEmptyTitle").textContent = `${cand.name}（${cand.symbol}）5分钟K线未获取`;
        $("chartEmptySub").textContent = (cand.m5_analysis && cand.m5_analysis.summary) || "可在运行筛选时开启 5 分钟维度补充，或切换回日K。";
        canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
        return;
      }
      emptyEl.classList.add("hidden");
      ArchoChart.draw(canvas, {
        period: "5m",
        bars5m,
        vwapProxy: cand.m5_analysis ? cand.m5_analysis.vwap_proxy : null,
      });
      return;
    }

    const allBars = (cand && cand.bars) || [];
    if (!allBars.length) {
      emptyEl.classList.remove("hidden");
      $("chartEmptyTitle").textContent = `${cand.name}（${cand.symbol}）${cand.decision === "排除" ? "非重点已跳过画线" : "未获取完整日K"}`;
      $("chartEmptySub").textContent = cand.exclude_reason || "缺数据按规则标为待核实，不猜测、不用 0 替代。";
      canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
      return;
    }

    emptyEl.classList.add("hidden");
    const defaultVis = Math.min(allBars.length, 135);
    const z = state.zoomBySymbol[cand.symbol];
    const visCount = z ? Math.max(15, Math.min(allBars.length, z.count)) : defaultVis;
    const sliced = allBars.slice(allBars.length - visCount);

    // Update top MA legend bar
    const maVal = (n) => {
      if (allBars.length < n) return "--";
      let s = 0;
      for (let i = allBars.length - n; i < allBars.length; i++) s += allBars[i].close;
      return (s / n).toFixed(2);
    };
    const lastB = allBars[allBars.length - 1];
    const amtStr = lastB.amount ? `${(lastB.amount / 1e8).toFixed(2)}亿` : "未获取";
    const turnVal =
      cand.triage && cand.triage.quote && Number(cand.triage.quote.turnover_pct) > 0
        ? Number(cand.triage.quote.turnover_pct)
        : Number(lastB.turnover_pct) > 0
        ? Number(lastB.turnover_pct)
        : null;
    $("maLegendRow").innerHTML = `
      <span style="color:#d97706">MA5: ${maVal(5)}</span>
      <span style="color:#2563eb">MA10: ${maVal(10)}</span>
      <span style="color:#c026d3">MA20: ${maVal(20)}</span>
      <span style="color:#0d9488">MA60: ${maVal(60)}</span>
      <span style="color:#dc2626">MA120: ${maVal(120)}</span>
      <span style="color:#6e6e73">成交额: ${amtStr}</span>
      <span style="color:#6e6e73">换手: ${turnVal !== null ? turnVal.toFixed(2) + "%" : "未获取"}</span>
    `;

    ArchoChart.draw(canvas, {
      allBars,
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

    const cand = findActiveCandidate();
    if (!cand) {
      $("activeStockName").textContent = "无候选标的";
      $("activeStockCode").textContent = "------";
      $("chartEmptyState").classList.remove("hidden");
      $("chartEmptyTitle").textContent = run.error || "本次运行无候选标的";
      return;
    }

    $("activeStockName").textContent = cand.name;
    $("activeStockCode").textContent = cand.symbol;
    const focusItems = (run.candidates || []).filter((c) => c.decision === "入选");
    const curFocusIdx = focusItems.findIndex((c) => c.symbol === cand.symbol);
    const navGroup = $("focusNavGroup");
    if (focusItems.length > 1) {
      navGroup.classList.remove("hidden");
      $("focusCounter").textContent = curFocusIdx >= 0 ? `${curFocusIdx + 1} / ${focusItems.length}` : `- / ${focusItems.length}`;
    } else {
      navGroup.classList.add("hidden");
    }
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

    const evScroll = $("evidenceScroll");
    const prevEvTop = evScroll.scrollTop;

    // 操作预演 + 绝对数字作战卡（仅重点标的展示）
    const rh = cand.operation_rehearsal;
    const bc = cand.battle_card;
    const tr = cand.triage;
    $("rehearsalSection").classList.toggle("hidden", !rh && !bc);
    $("rehearsalDivider").classList.toggle("hidden", !rh && !bc);
    const bn = $("battleNumbers");
    const copyBtn = $("btnCopyAlert");
    if (bc) {
      bn.classList.remove("hidden");
      $("bcBreakout").textContent = bc.breakout_alert_price ? Number(bc.breakout_alert_price).toFixed(2) : "--";
      $("bcStop").textContent = bc.stop_alert_price ? Number(bc.stop_alert_price).toFixed(2) : "--";
      $("bcAmt15").textContent = bc.target_15m_amount_yi ? `${bc.target_15m_amount_yi}亿` : "--";
      copyBtn.classList.toggle("hidden", !bc.alert_copy_text);
      copyBtn.onclick = () => {
        if (navigator.clipboard && bc.alert_copy_text) {
          navigator.clipboard.writeText(bc.alert_copy_text);
          copyBtn.textContent = "已复制";
          setTimeout(() => { copyBtn.textContent = "复制预警价"; }, 1400);
        }
      };
    } else {
      bn.classList.add("hidden");
      copyBtn.classList.add("hidden");
    }
    // 策略工作台专注盘前准备，不展示开盘15分竞价判定（竞价结果仅在「开盘15分检测」页查看）
    const tb = $("triageBanner");
    if (tb) tb.classList.add("hidden");

    // 现价相对区间位置条（防守 — 分水岭 — 突破）
    const gaugeBox = $("priceGaugeBox");
    const curP = cand.latest_price ? Number(cand.latest_price) : null;
    const stpP = bc && bc.stop_alert_price ? Number(bc.stop_alert_price) : null;
    const supP = bc && bc.support_price ? Number(bc.support_price) : null;
    const brkP = bc && bc.breakout_alert_price ? Number(bc.breakout_alert_price) : null;
    if (curP && stpP && brkP && brkP > stpP) {
      gaugeBox.classList.remove("hidden");
      $("gaugeStopLbl").textContent = `防守 ${stpP.toFixed(2)}`;
      $("gaugeMidLbl").textContent = supP ? `分水岭 ${supP.toFixed(2)}` : "";
      $("gaugeBrkLbl").textContent = `突破 ${brkP.toFixed(2)}`;
      const span = brkP - stpP;
      const pctCur = Math.max(2, Math.min(98, ((curP - stpP) / span) * 100));
      $("gaugeDot").style.left = `${pctCur}%`;
      if (supP) {
        const pctMid = Math.max(5, Math.min(95, ((supP - stpP) / span) * 100));
        $("gaugeMidTick").style.left = `${pctMid}%`;
        $("gaugeMidTick").classList.remove("hidden");
      } else {
        $("gaugeMidTick").classList.add("hidden");
      }
      const distStop = ((stpP - curP) / curP * 100).toFixed(1);
      const distBrk = ((brkP - curP) / curP * 100).toFixed(1);
      $("gaugeDistStop").textContent = `距防守 ${distStop}%`;
      $("gaugeDistBrk").textContent = `距突破 +${Math.max(0, Number(distBrk)).toFixed(1)}%`;
    } else {
      gaugeBox.classList.add("hidden");
    }

    // 4 行极简核对指标
    $("rhEntry").textContent = (rh && rh.entry_zone) || "--";
    const m5 = cand.m5_analysis;
    if (m5 && m5.available && m5.vwap_proxy) {
      $("rhVwap").innerHTML = `${Number(m5.vwap_proxy).toFixed(2)} <span class="vwap-tag ${m5.above_vwap ? "up" : "down"}">${m5.above_vwap ? "站上" : "跌破"}</span>`;
    } else {
      $("rhVwap").textContent = "未获取";
    }
    $("rhPattern").textContent = cand.short_reason || "--";
    $("rhNoAct").textContent = stpP ? `破 ${stpP.toFixed(2)} 或跌破分时均价线` : ((rh && rh.no_action_or_stop) || "--");

    $("whyHeading").textContent = cand.decision === "入选" ? "为什么入选" : cand.decision === "排除" ? "为什么排除" : "为何待核实";
    $("whyBodyText").textContent = cand.why_included || cand.exclude_reason || cand.short_reason || "--";

    const m5El = $("m5SummaryText");
    if (cand.m5_analysis && cand.m5_analysis.available && cand.m5_analysis.summary) {
      m5El.classList.remove("hidden");
      m5El.textContent = `5分钟维度：${cand.m5_analysis.summary}`;
    } else {
      m5El.classList.add("hidden");
    }

    $("evidenceRefsList").innerHTML = (cand.evidence_refs || []).map((r) => `<li>${r}</li>`).join("");
    const confirms = cand.still_to_confirm || [];
    $("stillConfirmList").innerHTML = confirms.length
      ? confirms.map((x) => `<li>${x}</li>`).join("")
      : '<li class="muted-text">暂无额外待核实项</li>';

    const s1 = run.stage1 || {};
    $("rawSourceVal").textContent = `${s1.source_label || "--"}（${s1.source_mode || "--"}）`;
    $("rawTimeVal").textContent = s1.queried_at || "--";
    const cmp = s1.local_vs_iwencai;
    $("rawCompareVal").textContent = cmp
      ? `一致 ${cmp.overlap_count} 只（问财召回 ${cmp.iwencai_recall_pct}% · ${cmp.verdict}）`
      : "本次未开启自建库对照";
    $("rawQueryVal").textContent = s1.query || "--";
    const raw = cand.stage1_raw || {};
    $("rawCandVal").textContent = raw.ths_stage1_reason || `${cand.name} (${cand.symbol})`;

    evScroll.scrollTop = prevEvTop;
  }

  async function runPoolSearch(q) {
    const box = $("poolSearchBox");
    if (!q.trim() || !state.run) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    const res = await apiGet(`/api/runs/${encodeURIComponent(state.run.run_id)}/search?q=${encodeURIComponent(q.trim())}&limit=12`);
    if (!res.ok) return;
    box.classList.remove("hidden");
    if (!res.matches.length) {
      box.innerHTML = `<div class="muted-text" style="padding:4px;">全池（${res.total_pool}只）中未找到「${q}」</div>`;
      return;
    }
    box.innerHTML = "";
    res.matches.forEach((m) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "pool-hit";
      b.innerHTML = `<strong>${m.name} ${m.symbol}</strong> <span class="muted-text">[${m.decision}]</span><div class="muted-text">${m.short_reason || ""}</div>`;
      b.addEventListener("click", () => {
        state.selectedSymbol = m.symbol;
        box.classList.add("hidden");
        renderWatchlist();
        renderDetail();
        closeDrawers();
      });
      box.appendChild(b);
    });
  }

  async function loadRun(runId = null, force = false) {
    const target = runId ? `/api/runs/${encodeURIComponent(runId)}` : "/api/runs/latest";
    const qs = !force && state.lastUpdatedAt && (!runId || runId === (state.run && state.run.run_id))
      ? `?since_updated=${encodeURIComponent(state.lastUpdatedAt)}`
      : "";
    try {
      let res = await apiGet(target + qs);
      // 若旧 URL 里的 run_id 已被同日终版覆盖删除，自动平滑回退到最新有效运行，绝不留空白页
      if (!res.ok && runId) {
        res = await apiGet("/api/runs/latest");
      }
      if (!res.ok || res.unchanged) return;
      const prevRunId = state.run && state.run.run_id;
      state.run = res.run || null;
      state.runs = res.runs || [];
      state.previousSuccess = res.previous_success || null;
      state.lastUpdatedAt = state.run ? state.run.updated_at : null;
      if (state.run) {
        state.runId = state.run.run_id;
        state.selectedDate = state.run.trade_date || state.selectedDate;
        syncUrlState();
        if (prevRunId !== state.run.run_id) state.selectedSymbol = null;
      }
      renderTopBar();
      renderFailedBanner();
      renderWatchlist();
      renderDetail();
      if (state.view === "view-triage") renderTriageConsole();
    } catch (err) {
      console.error("Read-only run fetch failed:", err);
    }
  }

  function drawPnlCurve(analysis) {
    const card = $("pnlCurveCard");
    const validPts = (analysis && analysis.series ? analysis.series : []).filter((p) => !p.missing && p.cum_return_pct !== null);
    if (!validPts.length) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    $("pnlReviewHint").textContent = analysis.review_hint || "";
    const metaParts = [];
    if (analysis.cum_return_pct !== null) metaParts.push(`累计 ${fmtPct(analysis.cum_return_pct)}`);
    if (analysis.win_rate_pct !== null) metaParts.push(`胜率 ${analysis.win_rate_pct}%`);
    if (analysis.max_drawdown_pct !== null) metaParts.push(`最大回撤 ${analysis.max_drawdown_pct}%`);
    if (analysis.avg_win_loss_ratio !== null) metaParts.push(`均盈亏比 ${analysis.avg_win_loss_ratio}`);
    $("pnlCurveMeta").textContent = metaParts.join(" · ");

    const canvas = $("pnlCurveCanvas");
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);

    const pad = { top: 18, right: 20, bottom: 24, left: 48 };
    const w = rect.width - pad.left - pad.right;
    const h = rect.height - pad.top - pad.bottom;
    const vals = validPts.map((p) => p.cum_return_pct).concat([0]);
    let minV = Math.min(...vals);
    let maxV = Math.max(...vals);
    const span = Math.max(maxV - minV, 2);
    minV -= span * 0.15;
    maxV += span * 0.15;
    const xOf = (i) => pad.left + (validPts.length === 1 ? w / 2 : (i / (validPts.length - 1)) * w);
    const yOf = (v) => pad.top + ((maxV - v) / (maxV - minV)) * h;

    // 零轴虚线
    const y0 = yOf(0);
    ctx.save();
    ctx.strokeStyle = "#d4d4d8";
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(pad.left, y0);
    ctx.lineTo(pad.left + w, y0);
    ctx.stroke();
    ctx.restore();

    ctx.fillStyle = "#6e6e73";
    ctx.font = '11px "Segoe UI", system-ui';
    ctx.textAlign = "right";
    ctx.fillText(maxV.toFixed(1) + "%", pad.left - 6, pad.top + 4);
    ctx.fillText("0.0%", pad.left - 6, y0 + 4);
    ctx.fillText(minV.toFixed(1) + "%", pad.left - 6, pad.top + h + 4);

    // 连续累计收益折线
    ctx.strokeStyle = "#1c1d20";
    ctx.lineWidth = 2;
    ctx.beginPath();
    validPts.forEach((p, i) => {
      const x = xOf(i);
      const y = yOf(p.cum_return_pct);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    validPts.forEach((p, i) => {
      const x = xOf(i);
      const y = yOf(p.cum_return_pct);
      ctx.fillStyle = p.return_pct >= 0 ? "#c93b3b" : "#187a4e";
      ctx.beginPath();
      ctx.arc(x, y, 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#6e6e73";
      ctx.textAlign = "center";
      ctx.fillText((p.period || "").slice(-5), x, rect.height - 6);
    });
  }

  async function loadPnlReadonly() {
    const d = await apiGet("/api/pnl");
    if (!d.ok) return;
    const latest = (d.records || [])[0];
    $("pnlReturnVal").textContent = (latest && latest.return_pct) || "未填写";
    $("pnlRatioVal").textContent = (latest && latest.win_loss_ratio) || "未填写";
    $("pnlPeriodVal").textContent = (latest && latest.period) || "未填写";
    const an = d.analysis;
    if (an && an.valid_return_count > 0) {
      const st = an.streak || {};
      $("pnlContinuousBadge").textContent = `已录 ${an.valid_return_count} 期 · ${st.type || ""}${st.length || 0} · 累计 ${fmtPct(an.cum_return_pct)}`;
    } else {
      $("pnlContinuousBadge").textContent = "发一张账户截图给 Agent 即可开始连续收益复盘";
    }
    drawPnlCurve(an);
    const logs = d.logs || [];
    $("operationLogList").innerHTML = logs.length
      ? logs.map((lg) => `<article class="log-entry"><div class="log-entry-head">${lg.timestamp || ""}${lg.symbol ? " · " + lg.symbol : ""}</div><div class="log-entry-title">${lg.title || "操作日志"}</div><p class="log-entry-text">${lg.text || ""}</p></article>`).join("")
      : '<div class="muted-text">暂无操作日志</div>';
  }

  function closeDrawers() {
    $("appShell").classList.remove("mobile-nav-open");
    $("evidenceRail").classList.remove("open");
    $("sidebarBackdrop").classList.add("hidden");
  }

  function _bucketOfReason(cand) {
    if (cand.decision === "待核实") return "缺行情或K线数据（待核实）";
    const r = cand.exclude_reason || "";
    if (r.includes("跌破涨停实体中位")) return "跌破涨停实体中位（支撑失效）";
    if (r.includes("未充分缩量") || r.includes("量能比")) return "整理期未充分缩量";
    if (r.includes("振幅")) return "近5日振幅超阈值（波动未收窄）";
    if (r.includes("成交额")) return "日成交额未达门槛";
    if (r.includes("整理") && r.includes("超出")) return "涨停后整理天数超出区间";
    if (r.includes("未检测到有效涨停")) return "近22日未检测到有效涨停";
    return "其他策略规则排除";
  }

  function openDrilldown(mode, key) {
    if (!state.run) return;
    const all = state.run.candidates || [];
    let items = [];
    if (mode === "reason") {
      items = all.filter((c) => c.decision !== "入选" && _bucketOfReason(c) === key);
      $("drillTitle").textContent = key;
      $("drillCountPill").textContent = `${items.length} 只`;
      $("drillSub").textContent = `二筛按该规则淘汰的全部标的，可搜索或点击「看图」回工作台复核`;
    } else {
      items = all.filter((c) => (c.stage1_raw && c.stage1_raw.sector) === key || c.sector === key);
      $("drillTitle").textContent = `热点板块 · ${key}`;
      $("drillCountPill").textContent = `${items.length} 只`;
      $("drillSub").textContent = `本次初筛中属于「${key}」的全部标的`;
    }
    state.drillItems = items;
    $("drillFilterInput").value = "";
    state.view = "view-drilldown";
    document.querySelectorAll(".view-pane").forEach((p) => p.classList.toggle("active", p.id === "view-drilldown"));
    $("sidebarWatchlist").classList.add("hidden");
    $("pageTitle").textContent = mode === "reason" ? "排除原因明细" : "热点板块明细";
    renderDrilldownRows();
  }

  function renderDrilldownRows() {
    const tbody = $("drillTableBody");
    const kw = ($("drillFilterInput").value || "").trim().toLowerCase();
    const list = (state.drillItems || []).filter((c) => !kw || c.symbol.includes(kw) || (c.name || "").toLowerCase().includes(kw));
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted-text" style="text-align:center;padding:24px;">无匹配股票</td></tr>';
      return;
    }
    tbody.innerHTML = "";
    list.forEach((c) => {
      const tr = document.createElement("tr");
      const badgeCls = c.decision === "入选" ? "d-focus" : c.decision === "待核实" ? "d-unverified" : "d-excluded";
      const pctCls = pctClass(c.change_pct);
      const rawReason = c.exclude_reason || c.short_reason || c.why_included || "--";
      const tagsHtml = rawReason
        .split(/[；;]/)
        .map((t) => t.trim())
        .filter(Boolean)
        .map((t) => `<span class="reason-tag">${t}</span>`)
        .join("");
      tr.innerHTML = `
        <td>
          <div class="drill-stock-cell">
            <span class="drill-stock-name">${c.name}</span>
            <span class="drill-stock-code">${c.symbol}</span>
          </div>
        </td>
        <td><span class="decision-badge ${badgeCls}">${c.decision}</span></td>
        <td style="text-align:right;font-weight:600;font-variant-numeric:tabular-nums;">${c.latest_price !== null && c.latest_price !== undefined ? Number(c.latest_price).toFixed(2) : "--"}</td>
        <td style="text-align:right;"><span class="pct-pill ${pctCls}">${fmtPct(c.change_pct)}</span></td>
        <td><div class="reason-tags-wrap">${tagsHtml || "--"}</div></td>
        <td style="text-align:right;"><button type="button" class="drill-jump-btn" data-jump="${c.symbol}">看图 ›</button></td>
      `;
      tr.querySelector("[data-jump]").addEventListener("click", () => {
        state.selectedSymbol = c.symbol;
        document.querySelector('[data-view="view-workbench"]').click();
      });
      tbody.appendChild(tr);
    });
  }

  function renderTriageConsole() {
    const run = state.run;
    const triage = run && run.preopen_triage;
    const emptyEl = $("triageEmptyState");
    const splitEl = $("triageSplitWrap");
    const pillsEl = $("triageSummaryPills");
    const phaseEl = $("triagePhaseBadge");
    const resBar = $("triageResonanceBar");
    const focusListEl = $("triageFocusList");
    const anomListEl = $("triageAnomalyList");

    if (!triage) {
      emptyEl.classList.remove("hidden");
      splitEl.classList.add("hidden");
      phaseEl.classList.add("hidden");
      resBar.classList.add("hidden");
      pillsEl.innerHTML = "";
      return;
    }
    emptyEl.classList.add("hidden");
    splitEl.classList.remove("hidden");

    const phase = triage.session_phase || {};
    if (phase.label) {
      phaseEl.textContent = phase.label;
      phaseEl.className = "triage-phase-badge " + (phase.is_live_window ? "live" : "closed");
      phaseEl.classList.remove("hidden");
    } else {
      phaseEl.classList.add("hidden");
    }

    const anomalies = triage.anomalies || [];
    const anomMeta = triage.anomaly_meta || {};
    const resCount = triage.resonance_count || 0;

    $("triageConsoleSub").textContent = `快照时间：${anomMeta.quote_time || triage.evaluated_at || "--"} · 数据源：${anomMeta.source || "腾讯公开行情(只读 · 约3-5秒延迟 · 0费用)"}`;
    pillsEl.innerHTML = `
      <span class="status-pill ${resCount > 0 ? "st-res" : ""}">双向共振 ${resCount}</span>
      <span class="status-pill st-ok">保留作战 ${triage.kept_count}</span>
      <span class="status-pill st-fail">直接挂掉 ${triage.dropped_count}</span>
      <span class="status-pill">≥+7%异动 ${anomalies.length}</span>
    `;

    // 双向共振高亮条
    const resItems = [...(triage.kept || []), ...(triage.dropped || []), ...(triage.unverified || [])].filter((x) => x.is_resonance);
    if (resItems.length) {
      resBar.classList.remove("hidden");
      resBar.innerHTML = `
        <span class="res-bar-label">双向共振（昨日重点 ∩ 今日 ≥+7% 异动）</span>
        <div class="res-bar-chips">
          ${resItems
            .map((it) => {
              const chg = (it.quote && (it.quote.change_pct ?? it.quote.open_pct)) ?? null;
              return `<button type="button" class="res-chip" data-jump="${it.symbol}"><strong>${it.name}</strong> ${it.symbol} <span>${fmtPct(chg)}</span></button>`;
            })
            .join("")}
        </div>
      `;
      resBar.querySelectorAll("[data-jump]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.selectedSymbol = btn.dataset.jump;
          document.querySelector('[data-view="view-workbench"]').click();
        });
      });
    } else {
      resBar.classList.add("hidden");
    }

    // 左栏：昨日重点标的 + 绝对数字作战卡
    const allFocus = [...(triage.kept || []), ...(triage.unverified || []), ...(triage.dropped || [])];
    $("triageFocusCount").textContent = `${allFocus.length} 只（保留 ${triage.kept_count} · 挂掉 ${triage.dropped_count}）`;
    focusListEl.innerHTML = "";
    allFocus.forEach((it) => {
      const q = it.quote || {};
      const bc = it.battle_card || {};
      const card = document.createElement("div");
      card.className = "triage-item-card" + (it.triage_code === "dropped" ? " is-dropped" : "") + (it.is_resonance ? " is-resonance" : "");
      card.innerHTML = `
        <div class="ti-top">
          <div class="ti-id">
            <strong>${it.name}</strong>
            <span class="muted-text">${it.symbol}</span>
            ${it.is_resonance ? '<span class="res-badge">双向共振</span>' : ""}
            <span class="triage-chip ${it.triage_code}" style="margin:0;">${it.triage_status}</span>
          </div>
          <div class="ti-quote">
            <span>${q.open_price ? Number(q.open_price).toFixed(2) : "未获取"}</span>
            <strong class="${pctClass(q.open_pct)}">${fmtPct(q.open_pct)}</strong>
          </div>
        </div>
        <div class="ti-nums">
          <span>突破 <b>${bc.breakout_alert_price ? Number(bc.breakout_alert_price).toFixed(2) : "--"}</b></span>
          <span>防守 <b>${bc.stop_alert_price ? Number(bc.stop_alert_price).toFixed(2) : "--"}</b></span>
          <span>前15分额 <b>${bc.target_15m_amount_yi ? bc.target_15m_amount_yi + "亿" : "--"}</b></span>
        </div>
        <div class="ti-foot">
          <span class="ti-reason">${it.reason || ""}</span>
          <div class="ti-actions">
            <button type="button" class="btn btn-subtle btn-xs" data-jump="${it.symbol}">看图</button>
            <button type="button" class="btn btn-subtle btn-xs" data-copy="${bc.alert_copy_text || ""}">复制预警</button>
          </div>
        </div>
      `;
      card.querySelector("[data-jump]").addEventListener("click", () => {
        state.selectedSymbol = it.symbol;
        document.querySelector('[data-view="view-workbench"]').click();
      });
      const cpBtn = card.querySelector("[data-copy]");
      cpBtn.addEventListener("click", () => {
        if (navigator.clipboard && bc.alert_copy_text) {
          navigator.clipboard.writeText(bc.alert_copy_text);
          cpBtn.textContent = "已复制";
          setTimeout(() => { cpBtn.textContent = "复制预警"; }, 1200);
        }
      });
      focusListEl.appendChild(card);
    });

    // 右栏：今日 >= +7% 异动池
    $("triageAnomalyMeta").textContent = `扫描 ${anomMeta.scanned_count || 0} 只 · 命中 ≥+${anomMeta.min_change_pct || 7}% 共 ${anomalies.length} 只`;
    anomListEl.innerHTML = "";
    if (!anomalies.length) {
      anomListEl.innerHTML = `<div class="muted-text" style="padding:28px 16px;text-align:center;">当前快照暂无涨幅 ≥ +${anomMeta.min_change_pct || 7}% 的异动标的</div>`;
    } else {
      anomalies.forEach((a) => {
        const row = document.createElement("div");
        row.className = "triage-anom-row" + (a.is_resonance ? " is-resonance" : "");
        row.innerHTML = `
          <div class="anom-main">
            <div class="ti-id">
              <strong>${a.name}</strong>
              <span class="muted-text">${a.symbol}</span>
              <span class="anom-sector">${a.sector || "未分类"}</span>
              ${a.is_resonance ? '<span class="res-badge">双向共振</span>' : ""}
            </div>
            <div class="anom-sub">
              <span>成交额 ${a.amount_yi != null ? a.amount_yi.toFixed(2) + "亿" : "--"}</span>
              <span>换手 ${a.turnover_pct != null ? Number(a.turnover_pct).toFixed(1) + "%" : "--"}</span>
              <span>开盘 ${fmtPct(a.open_pct)}</span>
            </div>
          </div>
          <div class="anom-right">
            <div class="anom-price">${a.latest_price != null ? Number(a.latest_price).toFixed(2) : "--"}</div>
            <span class="pct-pill pct-up">${fmtPct(a.change_pct)}</span>
          </div>
        `;
        anomListEl.appendChild(row);
      });
    }
  }

  function bindEvents() {
    document.querySelectorAll(".side-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.dataset.view;
        document.querySelectorAll(".side-nav-btn").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".view-pane").forEach((p) => p.classList.toggle("active", p.id === state.view));
        const isWb = state.view === "view-workbench";
        const isPnl = state.view === "view-pnl";
        $("sidebarWatchlist").classList.toggle("hidden", !isWb);
        $("dateBarWrap").classList.toggle("hidden", isPnl);
        $("sourceBadge").classList.toggle("hidden", isPnl || !state.run || !state.run.is_demo);
        $("strategyBadge").classList.toggle("hidden", isPnl);
        $("runStatusPill").classList.toggle("hidden", isPnl || !state.run || state.run.status !== "failed");
        $("pageTitle").textContent = isWb ? "策略工作台" : state.view === "view-triage" ? "开盘15分检测" : "盈亏与日志";
        syncUrlState();
        closeDrawers();
        if (isPnl) loadPnlReadonly();
        else if (state.view === "view-triage") renderTriageConsole();
        else {
          renderWatchlist();
          renderDetail();
          setTimeout(() => { const c = findActiveCandidate(); if (c) drawChartForCandidate(c); }, 30);
        }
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

    $("btnDateTrigger").addEventListener("click", (e) => {
      e.stopPropagation();
      renderMiniCalendar();
      $("datePopover").classList.toggle("hidden");
    });
    $("calPrevMonth").addEventListener("click", (e) => {
      e.stopPropagation();
      state.calMonth -= 1;
      if (state.calMonth < 0) { state.calMonth = 11; state.calYear -= 1; }
      renderMiniCalendar();
    });
    $("calNextMonth").addEventListener("click", (e) => {
      e.stopPropagation();
      state.calMonth += 1;
      if (state.calMonth > 11) { state.calMonth = 0; state.calYear += 1; }
      renderMiniCalendar();
    });
    document.addEventListener("click", (e) => {
      const pop = $("datePopover");
      if (pop && !pop.classList.contains("hidden") && !$("dateBarWrap").contains(e.target)) {
        pop.classList.add("hidden");
      }
    });
    $("btnPrevDate").addEventListener("click", () => {
      const dates = state.availableDates || [];
      if (!dates.length) return;
      const idx = dates.indexOf(state.selectedDate);
      const nextDt = idx < 0 ? dates[0] : dates[Math.min(dates.length - 1, idx + 1)];
      if (nextDt && nextDt !== state.selectedDate) selectTradeDate(nextDt);
    });
    $("btnNextDate").addEventListener("click", () => {
      const dates = state.availableDates || [];
      if (!dates.length) return;
      const idx = dates.indexOf(state.selectedDate);
      const nextDt = idx < 0 ? dates[0] : dates[Math.max(0, idx - 1)];
      if (nextDt && nextDt !== state.selectedDate) selectTradeDate(nextDt);
    });

    $("watchlistSearch").addEventListener("input", (e) => {
      clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(() => runPoolSearch(e.target.value), 180);
    });

    document.querySelectorAll(".seg-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.chartPeriod = btn.dataset.period;
        document.querySelectorAll(".seg-item").forEach((b) => b.classList.toggle("active", b === btn));
        const c = findActiveCandidate();
        if (c) drawChartForCandidate(c);
      });
    });

    $("chartStage").addEventListener(
      "wheel",
      (e) => {
        if (state.chartPeriod !== "daily") return;
        const cand = findActiveCandidate();
        if (!cand || !(cand.bars || []).length) return;
        e.preventDefault();
        const total = cand.bars.length;
        const cur = (state.zoomBySymbol[cand.symbol] && state.zoomBySymbol[cand.symbol].count) || total;
        state.zoomBySymbol[cand.symbol] = { count: Math.max(10, Math.min(total, cur + (e.deltaY > 0 ? 4 : -4))) };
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

    function stepFocus(delta) {
      if (!state.run) return;
      const focusItems = (state.run.candidates || []).filter((c) => c.decision === "入选");
      if (focusItems.length <= 1) return;
      const curIdx = focusItems.findIndex((c) => c.symbol === state.selectedSymbol);
      const nextIdx = curIdx < 0 ? 0 : (curIdx + delta + focusItems.length) % focusItems.length;
      state.selectedSymbol = focusItems[nextIdx].symbol;
      renderWatchlist();
      renderDetail();
    }
    $("btnPrevStock").addEventListener("click", () => stepFocus(-1));
    $("btnNextStock").addEventListener("click", () => stepFocus(1));
    $("btnBackWorkbench").addEventListener("click", () => {
      document.querySelector('[data-view="view-workbench"]').click();
    });
    $("strategyBadge").addEventListener("click", () => {
      if (!state.run) return;
      const st = state.run.strategy || {};
      const rules = st.stage2_rules || {};
      $("stratModalTitle").textContent = `${st.name || st.id || "当前策略"} ${st.version || ""}`.trim();
      $("stratModalBody").innerHTML = `
        <div class="strat-steps">
          <div class="strat-step">
            <div class="strat-step-badge">01</div>
            <div class="strat-step-body">
              <div class="strat-step-title">全市场初筛（沪深主板 + 创业板，排除 ST / 科创 / 北交）</div>
              <div class="strat-tags">
                <span class="strat-tag">近 ${rules.lookback_days ?? 22} 个交易日精确涨停</span>
                <span class="strat-tag">全量 4,424 只底库</span>
              </div>
            </div>
          </div>
          <div class="strat-step">
            <div class="strat-step-badge">02</div>
            <div class="strat-step-body">
              <div class="strat-step-title">技术面二筛（5 项量价形态标准，全满足才进重点）</div>
              <div class="strat-tags">
                <span class="strat-tag">整理 ${rules.min_consolidation_days ?? 2}~${rules.max_consolidation_days ?? 12} 日</span>
                <span class="strat-tag">近5日振幅 ≤ ${rules.max_tight_amplitude_pct ?? 15}%</span>
                <span class="strat-tag">缩量比 ≤ ${rules.max_volume_shrink_ratio ?? 0.75}x</span>
                <span class="strat-tag">${rules.require_above_limit_up_mid === false ? "不限中位" : "全程守住涨停实体中位"}</span>
                <span class="strat-tag">日成交额 ≥ ${rules.min_daily_amount_yi ?? 3} 亿</span>
              </div>
            </div>
          </div>
          <div class="strat-step">
            <div class="strat-step-badge">03</div>
            <div class="strat-step-body">
              <div class="strat-step-title">画线作战卡 & 次日 09:15–09:30 竞价复核</div>
              <div class="strat-tags">
                <span class="strat-tag">260日均线(MA20/60/120)</span>
                <span class="strat-tag">5分钟均价线(VWAP)</span>
                <span class="strat-tag">竞价破防守直接放弃</span>
              </div>
            </div>
          </div>
        </div>
        <p class="strat-foot-note">如需调整任意阈值或新增策略，直接在桌面 Agent 对话下达即可自动生成新版本，不覆盖旧版。</p>
      `;
      $("strategyModal").classList.remove("hidden");
    });
    $("btnCloseStratModal").addEventListener("click", () => $("strategyModal").classList.add("hidden"));
    $("strategyModal").addEventListener("click", (e) => { if (e.target === $("strategyModal")) $("strategyModal").classList.add("hidden"); });
    $("drillFilterInput").addEventListener("input", () => renderDrilldownRows());
    window.addEventListener("keydown", (e) => {
      if (state.view !== "view-workbench" || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
      if (e.key === "ArrowLeft") stepFocus(-1);
      else if (e.key === "ArrowRight") stepFocus(1);
    });

    window.addEventListener("resize", () => {
      if (state.view === "view-workbench") {
        const c = findActiveCandidate();
        if (c) drawChartForCandidate(c);
      }
    });
  }

  bindEvents();
  if (state.view && state.view !== "view-workbench") {
    const navBtn = document.querySelector(`.side-nav-btn[data-view="${state.view}"]`);
    if (navBtn) navBtn.click();
  }
  loadRun(state.runId, true);
})();
