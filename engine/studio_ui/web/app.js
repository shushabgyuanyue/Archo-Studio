/* Archo Studio — 纯只读单次运行策略工作台控制器
 * 支持：重点名单 + 二筛排除原因占比 + 全池任意股票搜索 + 日K(5原语)/5分钟切换 + 操作预演 + 跨刷新保留缩放与滚动
 */
(() => {
  const $ = (id) => document.getElementById(id);

  const _initParams = new URLSearchParams(window.location.search);
  const state = {
    view: _initParams.get("tab") || "view-triage",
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

  function getActiveDateContext() {
    if (state.view === "view-pnl") {
      const dates = state.reviewAvailableDates || [];
      return {
        mode: "review",
        dates,
        activeDate: state.selectedReviewDate || dates[0] || "",
      };
    }
    const dates = state.availableDates || [];
    return {
      mode: "workbench",
      dates,
      activeDate: state.selectedDate || dates[0] || "",
    };
  }

  function syncTopDateBar() {
    const ctx = getActiveDateContext();
    const dates = ctx.dates;
    const activeDate = ctx.activeDate;
    $("dateTriggerLabel").textContent = activeDate || "选择日期";
    if (activeDate) {
      const parts = activeDate.split("-");
      state.calYear = Number(parts[0]) || state.calYear || 2026;
      state.calMonth = (Number(parts[1]) || 12) - 1;
    }
    renderMiniCalendar();
    const idx = dates.indexOf(activeDate);
    $("btnPrevDate").disabled = !dates.length || (idx >= 0 && idx >= dates.length - 1);
    $("btnNextDate").disabled = !dates.length || (idx >= 0 && idx <= 0);
  }

  function renderMiniCalendar() {
    const grid = $("calGrid");
    if (!grid) return;
    const ctx = getActiveDateContext();
    const activeDate = ctx.activeDate || "2026-12-24";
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
    const validSet = new Set(ctx.dates || []);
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
        if (ctx.mode === "review") {
          loadDailyReviewReadonly(btn.dataset.dt);
        } else {
          selectTradeDate(btn.dataset.dt);
        }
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
    if (!state.activeStrategyLabel) {
      $("strategyBadge").textContent = `${st.name || st.id || "--"} ${st.version || ""} ▾`.trim();
    }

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
      $("topInsightsBar").classList.add("hidden");
      $("breakdownBox").classList.add("hidden");
      $("sectorBox").classList.add("hidden");
      return;
    }

    const counts = run.counts || {};
    const focusItems = (run.candidates || []).filter((c) => c.decision === "入选");
    $("cntFocus").textContent = String(focusItems.length);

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
      const H = 104;
      const cx = W / 2;
      const cy = H / 2;
      const r = 34;
      const strokeW = 9;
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

      const ySlots = (n) => (n === 1 ? [cy] : n === 2 ? [30, 74] : [18, 52, 86]);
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

    // 券商单色深浅渐变：左侧板块热力图用券商红深浅映射异动热度；右侧二筛排除用蓝灰深浅映射淘汰占比
    const brokerDonutPalette = ["#2c4a6e", "#44688f", "#6386ab", "#87a4c2", "#acc2d8", "#d2dfeb"];
    const brokerRedTreemapPalette = [
      { bg: "#b92b27", ink: "#ffffff" },
      { bg: "#c93b3b", ink: "#ffffff" },
      { bg: "#d9534f", ink: "#ffffff" },
      { bg: "#e26d66", ink: "#ffffff" },
      { bg: "#ea8881", ink: "#ffffff" },
      { bg: "#f1a6a0", ink: "#4a1210" },
      { bg: "#f6c3be", ink: "#4a1210" },
      { bg: "#fadad7", ink: "#4a1210" },
    ];

    function renderSectorTreemap(container, items, totalS1, onTileClick) {
      if (!container || !items.length) return;
      const top = items.slice(0, 8);
      const row1 = top.slice(0, 3);
      const row2 = top.slice(3, 8);
      const sum1 = row1.reduce((a, b) => a + (b.count || 0), 0) || 1;
      const sum2 = row2.reduce((a, b) => a + (b.count || 0), 0);

      const renderRow = (rowItems, offsetIdx, rowGrow) => {
        const tiles = rowItems
          .map((s, idx) => {
            const pal = brokerRedTreemapPalette[(offsetIdx + idx) % brokerRedTreemapPalette.length];
            const d = s.delta != null && Number(s.delta) !== 0 ? (Number(s.delta) > 0 ? ` ↑+${s.delta}` : ` ↓${s.delta}`) : "";
            return `
              <button type="button" class="treemap-tile" data-sector="${s.sector}" style="flex:${Math.max(1, s.count)} 1 0;background:${pal.bg};color:${pal.ink};" title="${s.sector}：${s.count} 只（占初筛 ${s.pct}%${d ? "，较昨日" + d : ""}）">
                <span class="tm-name">${s.sector}</span>
                <span class="tm-meta">${s.count}只${d || " · " + s.pct + "%"}</span>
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

    // 1. 近期涨停热点板块（券商红深浅矩形热力图，面积按家数，点击穿透看全部）
    const secDist = ((run.stage1 && run.stage1.sector_distribution) || []).slice(0, 8);
    const secBox = $("sectorBox");
    if (secDist.length) {
      secBox.classList.remove("hidden");
      const totalS1 = counts.stage1_candidates || 0;
      $("cntStage1Sec").textContent = `初筛 ${totalS1} 只`;
      renderSectorTreemap($("sectorTreemapWrap"), secDist, totalS1, (secKey) => openDrilldown("sector", secKey));
    } else {
      secBox.classList.add("hidden");
    }

    // 2. 二筛排除原因（券商红橙蓝灰外拉折线环形图）
    const summary = run.stage2_summary || {};
    const bd = summary.breakdown || [];
    const bdBox = $("breakdownBox");
    if (bd.length) {
      bdBox.classList.remove("hidden");
      const totalEx = summary.excluded_or_unverified_count || 0;
      $("cntNonFocus").textContent = `共 ${totalEx} 只`;
      const bdSegs = bd.slice(0, 6).map((it, i) => ({
        key: it.reason,
        label: it.reason.replace(/（.*?）/g, ""),
        value: it.count,
        pct: it.pct_of_pool,
        color: brokerDonutPalette[i % brokerDonutPalette.length],
      }));
      renderCalloutDonut($("bdDonutWrap"), bdSegs, String(totalEx), "二筛排除", (reasonKey) => openDrilldown("reason", reasonKey));
    } else {
      bdBox.classList.add("hidden");
    }

    // 3. 宏观异动脉搏一言条（由真实一筛/二筛数据直接推导，不编造）
    const macroBar = $("macroPulseBar");
    if (macroBar && (counts.stage1_candidates || 0) > 0 && bd.length) {
      const totalS1 = counts.stage1_candidates || 1;
      const focusCnt = counts.focus || 0;
      const survPct = ((focusCnt / totalS1) * 100).toFixed(1);
      const breakItem = bd.find((x) => (x.reason || "").includes("跌破涨停实体中位"));
      const volItem = bd.find((x) => (x.reason || "").includes("未充分缩量"));
      const breakPct = breakItem ? Number(breakItem.pct_of_pool) : 0;
      const volPct = volItem ? Number(volItem.pct_of_pool) : 0;
      const weakSum = Math.round(breakPct + volPct);
      const topSectors = secDist.slice(0, 2).map((s) => s.sector).join("、");
      let verdict = "";
      if (weakSum >= 60) {
        verdict = `近期异动破位与派发合计占 ${weakSum}%，存量抱团明显、持续承接偏弱${topSectors ? `（主线聚焦${topSectors}）` : ""}，宜控仓只做高确定性缩量突破。`;
      } else if (weakSum >= 40) {
        verdict = `异动后分化加剧（破位/放量占 ${weakSum}%）${topSectors ? `，资金向${topSectors}集中` : ""}，优先跟踪缩量守支撑标的。`;
      } else {
        verdict = `异动整体承接偏强（破位/放量仅占 ${weakSum}%）${topSectors ? `，主线围绕${topSectors}扩散` : ""}，可积极跟进突破信号。`;
      }
      $("macroSummaryText").textContent = verdict;
      const mp = run.market_pulse;
      const chipsEl = $("macroPulseChips");
      // 同步渲染「策略研判空间 → 市场研判」顶部一眼看市场图标卡
      const regIcon = $("labRegimeIcon");
      const regLabel = $("labRegimeLabel");
      const regDate = $("labRegimeDate");
      const regDesc = $("labRegimeDesc");
      const kpiWrap = $("labMarketKpis");
      if (regIcon && regLabel && regDesc) {
        const isWeak = weakSum >= 60 || (mp && mp.ok && mp.next_day_avg_pct != null && mp.next_day_avg_pct < 0);
        const isStrong = weakSum < 40 && mp && mp.ok && mp.next_day_avg_pct != null && mp.next_day_avg_pct >= 1.5;
        regIcon.className = "lmh-icon " + (isWeak ? "is-weak" : isStrong ? "is-strong" : "is-neutral");
        regIcon.innerHTML = isWeak
          ? '<svg viewBox="0 0 24 24"><path d="M4 7l6 6 4-4 6 6"/><path d="M15 15h5v-5"/></svg>'
          : isStrong
          ? '<svg viewBox="0 0 24 24"><path d="M4 17l6-6 4 4 6-6"/><path d="M15 9h5v5"/></svg>'
          : '<svg viewBox="0 0 24 24"><path d="M4 12h16"/><path d="M14 8l4 4-4 4"/></svg>';
        regLabel.textContent = isWeak ? "存量偏弱 · 宜控仓防守" : isStrong ? "主线强势 · 积极跟随" : "震荡分化 · 聚焦前排";
        if (regDate) regDate.textContent = `数据日期 ${run.trade_date || "--"} · 私有指标交叉验证`;
        regDesc.textContent = verdict;
      }
      if (kpiWrap && mp && mp.ok) {
        const kpis = [
          { k: "昨涨停溢价", v: mp.next_day_avg_pct != null ? `${mp.next_day_avg_pct >= 0 ? "+" : ""}${mp.next_day_avg_pct}%` : "--", cls: mp.next_day_avg_pct >= 0 ? "pct-up" : "pct-down" },
          { k: "连板高度", v: mp.max_streak != null ? `${mp.max_streak} 板` : "--", cls: "" },
          { k: "炸板率", v: mp.blown_rate_pct != null ? `${mp.blown_rate_pct}%` : "--", cls: mp.blown_rate_pct >= 35 ? "pct-down" : "" },
          { k: "初筛池环比", v: mp.stage1_pool_delta != null ? `${mp.stage1_pool_delta >= 0 ? "+" : ""}${mp.stage1_pool_delta}` : "--", cls: "" },
        ];
        kpiWrap.innerHTML = kpis.map((x) => `<div class="lmh-kpi"><span class="meta-k">${x.k}</span><strong class="${x.cls}">${x.v}</strong></div>`).join("");
        const hubKpi = $("hubMarketKpis");
        if (hubKpi) {
          hubKpi.innerHTML = kpis.map((x) => `<div class="lhc-kpi"><span class="meta-k">${x.k}</span><strong class="${x.cls}">${x.v}</strong></div>`).join("");
        }
        const hubFoot = $("hubMarketFoot");
        if (hubFoot && topSectors) {
          hubFoot.textContent = `主线聚焦：${topSectors} · 点击看热力图与排除环图`;
        }
      }
      if (chipsEl && mp && mp.ok) {
        const chips = [];
        if (mp.next_day_avg_pct != null) {
          const cls = mp.next_day_avg_pct >= 0 ? "ok" : "warn";
          chips.push(`<span class="macro-chip ${cls}">昨涨停溢价 <b>${mp.next_day_avg_pct >= 0 ? "+" : ""}${mp.next_day_avg_pct}%</b></span>`);
        }
        if (mp.max_streak) {
          chips.push(`<span class="macro-chip">连板 <b>${mp.max_streak}板</b></span>`);
        }
        if (mp.blown_rate_pct != null) {
          const cls = mp.blown_rate_pct >= 40 ? "warn" : "";
          chips.push(`<span class="macro-chip ${cls}">炸板 <b>${mp.blown_rate_pct}%</b></span>`);
        }
        if (mp.stage1_pool_delta != null && mp.stage1_pool_delta !== 0) {
          chips.push(`<span class="macro-chip">池变动 <b>${mp.stage1_pool_delta > 0 ? "+" : ""}${mp.stage1_pool_delta}</b></span>`);
        }
        chipsEl.innerHTML = chips.join("");
      } else if (chipsEl) {
        chipsEl.innerHTML = "";
      }
      macroBar.classList.remove("hidden");
    } else if (macroBar) {
      macroBar.classList.add("hidden");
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

  function getTail5mTag(m5) {
    if (!m5 || !m5.available) return null;
    const sum = String(m5.summary || "");
    const pct = m5.tail_30m_pct != null ? Number(m5.tail_30m_pct) : null;
    const vr = m5.tail_vol_ratio != null ? Number(m5.tail_vol_ratio) : null;
    if (sum.includes("抢筹") || (pct !== null && pct >= 1.2) || (vr !== null && vr >= 1.8 && (pct === null || pct > 0))) {
      return { text: "尾盘异动抢筹", cls: "tail-up", title: sum };
    }
    if (sum.includes("砸盘") || sum.includes("跳水") || (pct !== null && pct <= -1.2)) {
      return { text: "尾盘异动砸盘", cls: "tail-down", title: sum };
    }
    return { text: "尾盘无异动", cls: "tail-flat", title: sum || "末30分平稳" };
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
    if (cand.decision === "入选") {
      db.classList.add("hidden");
    } else {
      db.textContent = cand.decision;
      db.className = "decision-badge " + (cand.decision === "待核实" ? "d-unverified" : "d-excluded");
      db.classList.remove("hidden");
    }

    const tailEl = $("activeTailTag");
    if (tailEl) {
      const t5 = getTail5mTag(cand.m5_analysis);
      if (t5) {
        tailEl.textContent = t5.text;
        tailEl.title = t5.title || "";
        tailEl.className = "tail-tag " + t5.cls;
        tailEl.classList.remove("hidden");
      } else {
        tailEl.classList.add("hidden");
      }
    }

    $("activeStockPrice").textContent =
      cand.latest_price !== null && cand.latest_price !== undefined ? Number(cand.latest_price).toFixed(2) : "未获取";
    const pctEl = $("activeStockPct");
    pctEl.textContent = fmtPct(cand.change_pct);
    pctEl.className = "stock-pct " + pctClass(cand.change_pct);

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
    if (bc) {
      bn.classList.remove("hidden");
      $("bcBreakout").textContent = bc.breakout_alert_price ? Number(bc.breakout_alert_price).toFixed(2) : "--";
      $("bcStop").textContent = bc.stop_alert_price ? Number(bc.stop_alert_price).toFixed(2) : "--";
      $("bcAmt15").textContent = bc.target_15m_amount_yi ? `${bc.target_15m_amount_yi}亿` : "--";
    } else {
      bn.classList.add("hidden");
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

    // 极简 2 行补充指标
    const m5 = cand.m5_analysis;
    if (m5 && m5.available && m5.vwap_proxy) {
      $("rhVwap").innerHTML = `${Number(m5.vwap_proxy).toFixed(2)} <span class="vwap-tag ${m5.above_vwap ? "up" : "down"}">${m5.above_vwap ? "站上" : "跌破"}</span>`;
    } else {
      $("rhVwap").textContent = "未获取";
    }
    $("rhPattern").textContent = cand.short_reason || "--";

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

  async function loadDailyReviewReadonly(reviewDate = null) {
    const qs = reviewDate ? `?date=${encodeURIComponent(reviewDate)}` : "";
    if (reviewDate) {
      $("reviewDateMeta").textContent = `正在判卷 ${reviewDate}...`;
      const dtWrap0 = $("reviewDatePickerWrap");
      if (dtWrap0) {
        dtWrap0.querySelectorAll(".rv-dt-pill").forEach((b) => b.classList.toggle("active", b.dataset.rdt === reviewDate));
      }
    }
    try {
      const rv = await apiGet(`/api/daily-review${qs}`);
      if (!rv || !rv.ok) {
        $("reviewDateMeta").textContent = (rv && rv.error) || "暂无模拟盘收盘回溯数据";
        $("reviewStockTableWrap").classList.add("hidden");
        return;
      }
      const st = rv.strategy || {};
      $("reviewDateMeta").textContent = `${rv.prev_date} 选股 → ${rv.review_date} 收盘判卷 · ${st.name || st.id} ${st.version || ""}`;

      // 同步盘后回溯可用交易日至顶栏日历选择器（支持任意历史交易日）
      state.reviewAvailableDates = rv.available_dates || [];
      state.selectedReviewDate = rv.review_date;
      if (state.view === "view-pnl") syncTopDateBar();

      // 轻量策略研判跳转提示（不在盘后回溯重复展开长段策略推荐，只在建议切换时给一行直达入口）
      const rec = rv.strategy_recommendation || {};
      const isSwitch = rec.action === "switch";
      const swBtn = $("btnOpenStratSwitchFromReview");
      if (swBtn) {
        if (isSwitch) {
          swBtn.textContent = `建议研判切换「${rec.strategy_name || rec.strategy_id}」→`;
          swBtn.classList.remove("hidden");
        } else {
          swBtn.classList.add("hidden");
        }
      }

      const badgeCls = (g) =>
        g && (g.includes("有效") || g.includes("抗跌")) ? "ac-badge ok" : g && (g.includes("偏弱") || g.includes("警告")) ? "ac-badge warn" : "ac-badge";

      // 卡1: 策略是否有效
      const sa = rv.strategy_audit || {};
      $("acStratGrade").textContent = sa.grade || "--";
      $("acStratGrade").className = badgeCls(sa.grade);
      $("acStratNum").textContent = sa.red_rate_pct != null ? `收红 ${sa.red_rate_pct}%` : "--";
      $("acStratDesc").textContent = sa.summary || "--";

      // 卡2: 模拟盘收益率（严格按作战卡规则模拟实盘操作，不依赖人工截图）
      const pt = rv.paper_trading || {};
      const simRet = pt.sim_return_pct;
      const alpha = pt.discipline_alpha_pct;
      $("acRetBadge").textContent =
        pt.executed_count > 0 ? `模拟成交 ${pt.executed_count} 只` : sa.focus_count > 0 ? "纪律空仓" : "无样本";
      $("acRetBadge").className =
        alpha != null && alpha > 0 ? "ac-badge ok" : simRet != null && simRet < -1 ? "ac-badge warn" : "ac-badge";
      $("acRetNum").textContent = simRet != null ? `模拟 ${fmtPct(simRet)}` : "--";
      $("acRetNum").className = "ac-big-num " + pctClass(simRet);
      $("acRetDesc").textContent = pt.summary || "--";

      // 卡3: 盘中排序效果
      const ra = rv.ranking_audit || {};
      $("acRankGrade").textContent = ra.grade || "--";
      $("acRankGrade").className = badgeCls(ra.grade);
      const t5 = ra.top5 || {};
      $("acRankNum").textContent = t5.avg_from_open_pct != null ? `前5均收 ${fmtPct(t5.avg_from_open_pct)}` : "--";
      $("acRankNum").className = "ac-big-num " + pctClass(t5.avg_from_open_pct);
      $("acRankDesc").textContent = ra.summary || "--";

      // 卡4: 作战卡指导价值
      const ba = rv.battle_card_audit || {};
      $("acBcGrade").textContent = ba.grade || "--";
      $("acBcGrade").className = badgeCls(ba.grade);
      $("acBcNum").textContent = `触发 ${ba.triggered_count || 0} / 避坑 ${ba.untriggered_count || 0}`;
      $("acBcDesc").textContent = ba.summary || "--";

      // 逐只模拟成交与作战卡对账表
      const rows = rv.stock_rows || [];
      const tbWrap = $("reviewStockTableWrap");
      const tbody = $("reviewStockTableBody");
      if (rows.length) {
        tbWrap.classList.remove("hidden");
        tbody.innerHTML = rows
          .map((r) => {
            const actCls = r.sim_action === "触发买入" ? "tag-focus" : r.sim_action === "破位放弃" ? "tag-anom" : "tag-mid";
            const simRetHtml =
              r.sim_close_ret_pct != null
                ? `<strong class="${pctClass(r.sim_close_ret_pct)}">${fmtPct(r.sim_close_ret_pct)}</strong>`
                : '<span class="muted-text">0.00% (空仓)</span>';
            return `
            <tr class="review-stock-row" data-sym="${r.symbol}" title="点击查看 ${r.name} 日线与作战卡">
              <td><div class="drill-stock-cell"><span class="drill-stock-name">${r.name}</span><span class="drill-stock-code">${r.symbol}</span></div></td>
              <td><span class="tq-tag ${actCls}">${r.sim_action || "空仓观望"}</span></td>
              <td style="text-align:right;font-variant-numeric:tabular-nums;">${r.open != null ? r.open.toFixed(2) : "--"} <span class="${pctClass(r.open_pct)}">${fmtPct(r.open_pct)}</span></td>
              <td style="text-align:right;font-variant-numeric:tabular-nums;">${r.high != null ? r.high.toFixed(2) : "--"} <span class="muted-text">(${fmtPct(r.max_from_open_pct)})</span></td>
              <td style="text-align:right;"><span class="pct-pill ${pctClass(r.close_pct)}">${fmtPct(r.close_pct)}</span></td>
              <td style="text-align:right;font-variant-numeric:tabular-nums;">${simRetHtml}</td>
              <td style="text-align:right;font-variant-numeric:tabular-nums;">${r.breakout_price != null ? Number(r.breakout_price).toFixed(2) : "--"}${r.hit_breakout ? ' <span class="tq-tag tag-focus">触发</span>' : ""}</td>
              <td style="text-align:right;font-variant-numeric:tabular-nums;">${r.stop_price != null ? Number(r.stop_price).toFixed(2) : "--"}${r.hit_stop ? ' <span class="tq-tag tag-anom">破位</span>' : ""}</td>
              <td><span class="reason-tag">${r.verdict || "--"}</span></td>
            </tr>
          `;
          })
          .join("");
        tbody.querySelectorAll(".review-stock-row").forEach((tr) => {
          tr.addEventListener("click", () => {
            state.selectedSymbol = tr.dataset.sym;
            document.querySelector('[data-view="view-workbench"]').click();
          });
        });
      } else {
        tbWrap.classList.add("hidden");
      }
    } catch (err) {
      $("reviewDateMeta").textContent = `加载模拟盘收盘回溯失败：${err}`;
    }
  }

  function switchReviewTrack(track) {
    const isSim = track !== "live";
    $("btnTrackSim").classList.toggle("active", isSim);
    $("btnTrackLive").classList.toggle("active", !isSim);
    $("pnlTrackSim").classList.toggle("hidden", !isSim);
    $("pnlTrackLive").classList.toggle("hidden", isSim);
    $("reviewDatePickerWrap").classList.toggle("hidden", !isSim);
  }

  async function loadPnlReadonly() {
    loadDailyReviewReadonly(null);
    const d = await apiGet("/api/pnl");
    if (!d.ok) return;
    const records = d.records || [];
    const logs = d.logs || [];
    const latest = records[0];
    const latestRet = (latest && latest.return_pct) || null;
    $("pnlReturnVal").textContent = latestRet || "未填写";
    $("pnlRatioVal").textContent = (latest && latest.win_loss_ratio) || "未填写";
    $("pnlPeriodVal").textContent = (latest && latest.period) || "未填写";

    // 头顶操作建议（优先取最新语音复盘日志/盈亏记录里的操作建议，其次取连续收益系统建议）
    const an = d.analysis;
    const latestAdvice =
      (logs.find((l) => l.action_advice) && logs.find((l) => l.action_advice).action_advice) ||
      (records.find((r) => r.action_advice) && records.find((r) => r.action_advice).action_advice) ||
      (an && an.review_hint) ||
      "发送账户收益截图并开启 Agent Live 语音复盘，系统将以问答方式沉淀明日操作建议与收益归因。";
    $("pnlTopAdviceText").textContent = latestAdvice;

    if (an && an.valid_return_count > 0) {
      const st = an.streak || {};
      $("pnlContinuousBadge").textContent = `已录 ${an.valid_return_count} 期 · ${st.type || ""}${st.length || 0} · 累计 ${fmtPct(an.cum_return_pct)}`;
    } else {
      $("pnlContinuousBadge").textContent = "发账户截图并开 Agent Live 语音即可开始复盘";
    }
    drawPnlCurve(an);

    // 收益变化与原因归因明细
    const attrEl = $("pnlAttributionList");
    if (attrEl && an && (an.series || []).length) {
      const revSeries = [...an.series].reverse().slice(0, 6);
      attrEl.innerHTML = revSeries
        .map((p) => {
          const deltaTxt = p.delta_pct != null ? `（较上期 ${fmtPct(p.delta_pct)}）` : "";
          const reasonTxt = p.return_reason || p.note || "待语音复盘补充归因";
          return `
            <div class="pnl-attr-row">
              <span class="pnl-attr-period">${p.period}</span>
              <strong class="${pctClass(p.return_pct)}">${p.return_pct != null ? fmtPct(p.return_pct) : "未填"}${deltaTxt}</strong>
              <span class="pnl-attr-reason">${reasonTxt}</span>
            </div>
          `;
        })
        .join("");
    } else if (attrEl) {
      attrEl.innerHTML = "";
    }

    $("operationLogList").innerHTML = logs.length
      ? logs
          .map((lg) => {
            const qaHtml = (lg.qa_pairs || []).length
              ? `<div class="qa-list">${lg.qa_pairs.map((qa) => `<div class="qa-pair"><b>问：</b>${qa.q || ""}<br/><b>答：</b>${qa.a || ""}</div>`).join("")}</div>`
              : "";
            const advHtml = lg.action_advice ? `<div class="log-advice-tag">建议：${lg.action_advice}</div>` : "";
            return `<article class="log-entry"><div class="log-entry-head">${lg.timestamp || ""}${lg.symbol ? " · " + lg.symbol : ""}</div><div class="log-entry-title">${lg.title || "语音问答复盘"}</div><p class="log-entry-text">${lg.text || ""}</p>${qaHtml}${advHtml}</article>`;
          })
          .join("")
      : '<div class="muted-text">暂无复盘日志（开启 Agent Live 语音复盘后自动沉淀于此）</div>';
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
    const firstPart = r.split(/[；;]/)[0].trim();
    return firstPart || "其他策略规则排除";
  }

  function openDrilldown(mode, key) {
    if (!state.run) return;
    state.drillReturnView = state.view;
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
    $("sidebarTriageQueue").classList.add("hidden");
    $("pageTitle").textContent = mode === "reason" ? "排除原因明细" : "热点板块明细";
    renderDrilldownRows();
  }

  function renderDrilldownRows() {
    const tbody = $("drillTableBody");
    const kw = ($("drillFilterInput").value || "").trim().toLowerCase();
    const list = (state.drillItems || []).filter((c) => !kw || c.symbol.includes(kw) || (c.name || "").toLowerCase().includes(kw));
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="muted-text" style="text-align:center;padding:24px;">无匹配股票</td></tr>';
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
      `;
      tbody.appendChild(tr);
    });
  }

  function renderTriageConsole() {
    const run = state.run;
    const triage = run && run.preopen_triage;
    const emptyEl = $("triageEmptyState");
    const mdEl = $("triageMasterDetail");
    const pillsEl = $("triageSummaryPills");
    const phaseEl = $("triagePhaseBadge");
    const queueListEl = $("triageQueueList");
    const detailPane = $("triageDetailPane");

    if (!triage) {
      emptyEl.classList.remove("hidden");
      mdEl.classList.add("hidden");
      phaseEl.classList.add("hidden");
      pillsEl.innerHTML = "";
      queueListEl.innerHTML = '<div class="muted-text" style="padding:10px 6px;">暂无队列</div>';
      $("triageQueueMeta").textContent = "0 只";
      return;
    }
    emptyEl.classList.add("hidden");
    mdEl.classList.remove("hidden");

    const phase = triage.session_phase || {};
    const phaseShort = phase.code === "call_auction" ? "实时竞价" : phase.code === "intraday" ? "盘中实时" : "收盘快照";
    phaseEl.textContent = phaseShort;
    phaseEl.className = "triage-phase-badge " + (phase.is_live_window ? "live" : "closed");
    phaseEl.classList.remove("hidden");

    const anomalies = triage.anomalies || [];
    const anomMeta = triage.anomaly_meta || {};
    const resCount = triage.resonance_count || 0;
    const candMap = {};
    (run.candidates || []).forEach((c) => { candMap[c.symbol] = c; });

    $("triageConsoleSub").textContent = `快照 ${anomMeta.quote_time || triage.evaluated_at || "--"}`;
    // 实操硬红线：仅涨幅 >= +7% 的异动标的才进入实操工作台优先级队列（未达 7% 的昨日重点留在「标的观察」）
    const HARD_LINE_PCT = Number(anomMeta.min_change_pct || 7.0);
    const focusBySym = {};
    [...(triage.kept || []), ...(triage.unverified || []), ...(triage.dropped || [])].forEach((it) => {
      focusBySym[it.symbol] = it;
    });

    const mergedMap = {};
    anomalies.forEach((a) => {
      const chgVal = a.change_pct != null ? Number(a.change_pct) : a.open_pct != null ? Number(a.open_pct) : null;
      if (chgVal === null || chgVal < HARD_LINE_PCT) return;
      const cand = candMap[a.symbol] || {};
      const fItem = focusBySym[a.symbol] || null;
      const inFocus = Boolean(fItem) || Boolean(a.is_resonance);
      mergedMap[a.symbol] = {
        symbol: a.symbol,
        name: a.name,
        sector: a.sector || cand.sector || (cand.stage1_raw && cand.stage1_raw.sector) || "未分类",
        inFocus,
        inAnomaly: true,
        triageCode: inFocus ? (fItem ? fItem.triage_code : "kept") : "anomaly",
        triageStatus: inFocus ? "双向共振" : "今日异动",
        triageReason: fItem ? fItem.reason || "" : "",
        battleCard: (fItem && fItem.battle_card) || cand.battle_card || null,
        rehearsal: cand.operation_rehearsal || null,
        m5: cand.m5_analysis || null,
        shortReason: cand.short_reason || "",
        isLimitUp: Boolean(a.is_limit_up),
        isYizi: Boolean(a.is_yizi),
        dailyPos: a.daily_position || null,
        quote: {
          prev_close: (fItem && fItem.quote && fItem.quote.prev_close) ?? null,
          open_price: a.open_price ?? null,
          latest_price: a.latest_price ?? null,
          open_pct: a.open_pct ?? null,
          change_pct: chgVal,
          amount_yi: a.amount_yi ?? null,
          auction_vol_ratio_pct: a.auction_vol_ratio_pct ?? null,
          is_sector_resonance: Boolean(a.is_sector_resonance),
          sector_resonance_count: a.sector_resonance_count || 0,
          turnover_pct: a.turnover_pct ?? null,
          quote_time: a.quote_time || anomMeta.quote_time || "--",
        },
      };
    });

    // 若有昨日重点标的本身实时涨幅 >= 7% 但未出现在 anomalies 截断前40里，同样纳入
    Object.values(focusBySym).forEach((it) => {
      if (mergedMap[it.symbol]) return;
      const q = it.quote || {};
      const chgVal = q.change_pct != null ? Number(q.change_pct) : q.open_pct != null ? Number(q.open_pct) : null;
      if (chgVal === null || chgVal < HARD_LINE_PCT) return;
      const cand = candMap[it.symbol] || {};
      mergedMap[it.symbol] = {
        symbol: it.symbol,
        name: it.name,
        sector: cand.sector || (cand.stage1_raw && cand.stage1_raw.sector) || "未分类",
        inFocus: true,
        inAnomaly: true,
        triageCode: it.triage_code,
        triageStatus: "双向共振",
        triageReason: it.reason || "",
        battleCard: it.battle_card || cand.battle_card || null,
        rehearsal: cand.operation_rehearsal || null,
        m5: cand.m5_analysis || null,
        shortReason: cand.short_reason || "",
        isLimitUp: Boolean(a.is_limit_up),
        isYizi: Boolean(a.is_yizi),
        dailyPos: a.daily_position || null,
        quote: {
          prev_close: q.prev_close ?? null,
          open_price: q.open_price ?? null,
          latest_price: q.latest_price ?? q.open_price ?? null,
          open_pct: q.open_pct ?? null,
          change_pct: chgVal,
          amount_yi: q.amount_yi ?? null,
          auction_vol_ratio_pct: null,
          is_sector_resonance: false,
          sector_resonance_count: 0,
          turnover_pct: q.turnover_pct ?? null,
          quote_time: q.quote_time || anomMeta.quote_time || "--",
        },
      };
    });

    const secResCount = Object.values(mergedMap).filter((x) => x.quote.is_sector_resonance).length;
    const bigCapCount = Object.values(mergedMap).filter((x) => (x.quote.amount_yi || 0) >= 10).length;
    const actualResCount = Object.values(mergedMap).filter((x) => x.inFocus).length;
    pillsEl.innerHTML = `
      <span class="status-pill st-fail">硬红线 ≥+${HARD_LINE_PCT}%</span>
      <span class="status-pill ${actualResCount > 0 ? "st-res" : ""}">双向共振 ${actualResCount}</span>
      <span class="status-pill">板块共振 ${secResCount}</span>
      <span class="status-pill">大额≥10亿 ${bigCapCount}</span>
    `;

    // 计算标签与综合优先级权重（每项分值透明记录，界面一目了然）
    const queue = Object.values(mergedMap).map((item) => {
      const tags = [];
      const reasons = [];
      let score = 0;
      const isDropped = item.triageCode === "dropped";
      if (item.inFocus && item.inAnomaly && !isDropped) {
        tags.push({ text: "双向共振", cls: "tag-res" });
        reasons.push({ label: "昨日重点 ∩ 今日异动", pts: "+240" });
        score += 240;
      }
      if (item.inFocus) {
        tags.push({ text: "昨日重点池", cls: isDropped ? "tag-muted" : "tag-focus" });
        const p = isDropped ? 10 : 140;
        reasons.push({ label: isDropped ? "昨日重点(已放弃)" : "昨日重点池", pts: `+${p}` });
        score += p;
      }
      if (item.inAnomaly) {
        tags.push({ text: "今日异动≥7%", cls: "tag-anom" });
        reasons.push({ label: "今日异动≥7%", pts: "+60" });
        score += 60;
      }
      if (!isDropped && item.quote.is_sector_resonance) {
        tags.push({ text: `板块共振(${item.quote.sector_resonance_count})`, cls: "tag-res" });
        reasons.push({ label: `${item.sector}板块共振(${item.quote.sector_resonance_count}只)`, pts: "+22" });
        score += 22;
      }
      if (!isDropped && (item.quote.amount_yi || 0) >= 10) {
        tags.push({ text: "大额≥10亿", cls: "tag-cap" });
        reasons.push({ label: `大额资金(${Number(item.quote.amount_yi).toFixed(1)}亿)`, pts: "+12" });
        score += 12;
      }
      const tailTag = getTail5mTag(item.m5);
      if (!isDropped && tailTag && tailTag.cls === "tail-up") {
        tags.push({ text: "尾盘异动", cls: "tag-anom" });
        reasons.push({ label: "昨日尾盘抢筹", pts: "+10" });
        score += 10;
      }
      if (!isDropped && item.quote.open_pct != null && Number(item.quote.open_pct) >= 2.0) {
        tags.push({ text: "竞价强高开", cls: "tag-cap" });
        reasons.push({ label: `竞价高开(${fmtPct(item.quote.open_pct)})`, pts: "+8" });
        score += 8;
      }
      if (item.isYizi) {
        tags.push({ text: "一字板", cls: "tag-drop" });
        reasons.push({ label: "一字板难买", pts: "-120" });
        score -= 120;
      } else if (item.isLimitUp) {
        tags.push({ text: "已封板", cls: "tag-mid" });
        reasons.push({ label: "已封板(参照)", pts: "-80" });
        score -= 80;
      } else {
        tags.push({ text: "可买活口", cls: "tag-focus" });
        reasons.push({ label: "未封板可买", pts: "+30" });
        score += 30;
      }
      if (isDropped) {
        tags.push({ text: "竞价放弃", cls: "tag-drop" });
      }
      const chgPts = Math.min(20, Math.max(-5, Number(item.quote.change_pct || 0)));
      const amtPts = Math.min(8, Number(item.quote.amount_yi || 0) * 0.3);
      score += chgPts + amtPts;
      if (Math.abs(chgPts) >= 0.5) {
        reasons.push({ label: "涨跌幅加权", pts: `${chgPts >= 0 ? "+" : ""}${chgPts.toFixed(1)}` });
      }
      return { ...item, tags, reasons, score: Number(score.toFixed(1)), isDropped };
    });

    queue.sort((a, b) => b.score - a.score);
    queue.forEach((it, i) => { it.rank = i + 1; });
    $("triageQueueMeta").textContent = `${queue.length} 只`;

    if (!state.selectedTriageSymbol || !mergedMap[state.selectedTriageSymbol]) {
      state.selectedTriageSymbol = queue.length ? queue[0].symbol : null;
    }

    function renderSelectedTriageDetail() {
      const cur = queue.find((x) => x.symbol === state.selectedTriageSymbol) || queue[0];
      if (!cur) {
        detailPane.innerHTML = '<div class="muted-text" style="padding:36px;text-align:center;">暂无标的</div>';
        return;
      }
      const q = cur.quote || {};
      const bc = cur.battleCard;
      const rh = cur.rehearsal;
      const m5 = cur.m5;
      const curP = q.latest_price != null ? Number(q.latest_price) : null;
      const stpP = bc && bc.stop_alert_price ? Number(bc.stop_alert_price) : null;
      const supP = bc && bc.support_price ? Number(bc.support_price) : null;
      const brkP = bc && bc.breakout_alert_price ? Number(bc.breakout_alert_price) : null;

      let gaugeHtml = "";
      if (curP && stpP && brkP && brkP > stpP) {
        const span = brkP - stpP;
        const pctCur = Math.max(2, Math.min(98, ((curP - stpP) / span) * 100));
        const pctMid = supP ? Math.max(5, Math.min(95, ((supP - stpP) / span) * 100)) : null;
        const distStop = ((stpP - curP) / curP * 100).toFixed(1);
        const distBrk = ((brkP - curP) / curP * 100).toFixed(1);
        gaugeHtml = `
          <div class="price-gauge" style="margin-top:0;">
            <div class="gauge-labels">
              <span>防守 ${stpP.toFixed(2)}</span>
              <span>${supP ? "分水岭 " + supP.toFixed(2) : ""}</span>
              <span>突破 ${brkP.toFixed(2)}</span>
            </div>
            <div class="gauge-track">
              ${pctMid !== null ? `<div class="gauge-mid-tick" style="left:${pctMid}%"></div>` : ""}
              <div class="gauge-dot" style="left:${pctCur}%"></div>
            </div>
            <div class="gauge-spaces">
              <span>距防守 ${distStop}%</span>
              <span>距突破 ${Number(distBrk) >= 0 ? "+" : ""}${distBrk}%</span>
            </div>
          </div>
        `;
      }

      const tagsHtml = cur.tags.map((t) => `<span class="tq-tag ${t.cls}">${t.text}</span>`).join("");
      const intradayPull = q.change_pct != null && q.open_pct != null ? (Number(q.change_pct) - Number(q.open_pct)).toFixed(2) : null;

      const opsGuideText = cur.isYizi
        ? "一字板买不进，仅作主线情绪锚"
        : cur.isLimitUp
        ? "已封板不盲目排板，盯炸板回封或板块补涨活口"
        : Number(q.open_pct || 0) >= 8.5 && !q.is_sector_resonance
        ? "一致高开 ≥8.5% 且无板块共振，防开盘砸盘"
        : intradayPull !== null && Number(intradayPull) < -1.5
        ? "分时冲高回落走弱，警惕诱多"
        : q.is_sector_resonance && (q.amount_yi || 0) >= 3 && (!cur.dailyPos || cur.dailyPos.pos_tag !== "高位加速")
        ? "主线板块共振 + 活口可买，回踩分时均价不破可关注"
        : cur.dailyPos && cur.dailyPos.pos_tag === "高位加速"
        ? "活口放量但日线处于高位加速区，控仓防接飞刀"
        : "非重点池标的，观察承接量能后再定";
      const opsGuideWarn = cur.isYizi || cur.isLimitUp || (Number(q.open_pct || 0) >= 8.5 && !q.is_sector_resonance) || (intradayPull !== null && Number(intradayPull) < -1.5) || (cur.dailyPos && cur.dailyPos.pos_tag === "高位加速");

      detailPane.innerHTML = `
        <div class="td-head">
          <div>
            <div class="td-title-row">
              <h3>${cur.name}</h3>
              <span class="stock-code">${cur.symbol}</span>
              <span class="anom-sector">${cur.sector}</span>
              ${tagsHtml}
            </div>
            <div class="td-price-row">
              <strong class="td-price">${curP !== null ? curP.toFixed(2) : "未获取"}</strong>
              <span class="pct-pill ${pctClass(q.change_pct)}">${fmtPct(q.change_pct)}</span>
            </div>
          </div>
          <div class="td-actions">
            ${bc && bc.alert_copy_text ? `<button type="button" id="btnTdCopy" class="btn btn-subtle btn-sm">复制预警价</button>` : ""}
          </div>
        </div>

        <div class="td-body">
          <!-- 核心决策指引条置顶：2 秒先看结论，再看证据 -->
          ${!bc ? `<div class="ops-guidance-banner ${opsGuideWarn ? "is-warn" : "is-ok"}"><span class="ogb-tag">买卖指引</span><strong>${opsGuideText}</strong></div>` : ""}

          <!-- 推荐优先级依据条（一眼看清为什么排在第 #N 位） -->
          <div class="td-rank-why">
            <span class="rank-why-badge">推荐 #${cur.rank} · ${cur.score}分</span>
            <div class="rank-why-pills">
              ${(cur.reasons || []).map((r) => `<span class="rank-why-pill">${r.label} <b>${r.pts}</b></span>`).join("")}
            </div>
          </div>

          <!-- 实时分时/盘口快照四格 -->
          <div class="td-live-strip">
            <div class="td-stat"><span class="meta-k">开盘价 / 涨幅</span><strong>${q.open_price != null ? Number(q.open_price).toFixed(2) : "--"} <em class="${pctClass(q.open_pct)}">${fmtPct(q.open_pct)}</em></strong></div>
            <div class="td-stat"><span class="meta-k">盘中拉升力度</span><strong class="${intradayPull !== null && Number(intradayPull) >= 0 ? "pct-up" : "pct-down"}">${intradayPull !== null ? (Number(intradayPull) >= 0 ? "+" : "") + intradayPull + "%" : "--"}</strong></div>
            <div class="td-stat"><span class="meta-k">成交额${q.auction_vol_ratio_pct != null ? " / 占昨比" : ""}</span><strong>${q.amount_yi != null ? Number(q.amount_yi).toFixed(2) + " 亿" : "--"}${q.auction_vol_ratio_pct != null ? ` <em>${q.auction_vol_ratio_pct}%</em>` : ""}</strong></div>
            <div class="td-stat"><span class="meta-k">实时换手率</span><strong>${q.turnover_pct != null ? Number(q.turnover_pct).toFixed(2) + "%" : "--"}</strong></div>
          </div>

          ${cur.triageReason ? `<div class="td-verdict ${cur.isDropped ? "dropped" : "kept"}"><strong>${cur.triageStatus}</strong><span>${cur.triageReason}</span></div>` : ""}

          ${bc ? `
            <div class="td-section">
              <div class="td-sec-title">作战卡</div>
              <div class="battle-grid" style="margin-bottom:10px;">
                <div><span class="meta-k">突破预警</span><strong class="num-up">${brkP ? brkP.toFixed(2) : "--"}</strong></div>
                <div><span class="meta-k">破位防守</span><strong class="num-down">${stpP ? stpP.toFixed(2) : "--"}</strong></div>
                <div><span class="meta-k">前15分达标</span><strong>${bc.target_15m_amount_yi ? bc.target_15m_amount_yi + "亿" : "--"}</strong></div>
              </div>
              ${gaugeHtml}
              <div class="kv-grid" style="margin-top:10px;">
                <div class="kv-row"><span class="meta-k">5分均价线</span><strong>${m5 && m5.available && m5.vwap_proxy ? Number(m5.vwap_proxy).toFixed(2) : "未获取"}</strong></div>
                <div class="kv-row"><span class="meta-k">核心形态</span><strong>${cur.shortReason || "--"}</strong></div>
              </div>
            </div>
          ` : `
            <div class="td-section">
              <div class="td-sec-title">位置与承接核对</div>
              <div class="kv-grid" style="margin-top:4px;">
                <div class="kv-row"><span class="meta-k">所属板块</span><strong>${cur.sector}${q.is_sector_resonance ? `（共振 ${q.sector_resonance_count} 只）` : ""}</strong></div>
                <div class="kv-row"><span class="meta-k">日线位置</span><strong>${cur.dailyPos ? `${cur.dailyPos.pos_tag} · 近20日 ${cur.dailyPos.ret_20d_pct >= 0 ? "+" : ""}${cur.dailyPos.ret_20d_pct}% · 距MA60 ${cur.dailyPos.dist_ma60_pct >= 0 ? "+" : ""}${cur.dailyPos.dist_ma60_pct}% · 近月${cur.dailyPos.lu_count_22d}板` : "本地库未收录"}</strong></div>
                <div class="kv-row"><span class="meta-k">资金 / 换手</span><strong>${(q.amount_yi || 0) >= 10 ? "大额主攻（≥10亿）" : (q.amount_yi || 0) >= 3 ? "流动性达标（≥3亿）" : "成交偏小"} · 换手 ${q.turnover_pct != null ? Number(q.turnover_pct).toFixed(1) + "%" : "--"}</strong></div>
              </div>
            </div>
          `}
        </div>
      `;

      const chartBtn = $("btnTdChart");
      if (chartBtn) {
        chartBtn.addEventListener("click", () => {
          state.selectedSymbol = cur.symbol;
          document.querySelector('[data-view="view-workbench"]').click();
        });
      }
      const copyBtn = $("btnTdCopy");
      if (copyBtn && bc && bc.alert_copy_text) {
        copyBtn.addEventListener("click", () => {
          if (navigator.clipboard) {
            navigator.clipboard.writeText(bc.alert_copy_text);
            copyBtn.textContent = "已复制";
            setTimeout(() => { copyBtn.textContent = "复制预警价"; }, 1200);
          }
        });
      }

      // 仅渲染当前选中标的的强相关异动催化（最多 3 条，不推泛新闻）
      const newsData = triage.news || {};
      const stockNews = ((newsData.by_symbol && newsData.by_symbol[cur.symbol]) || []).slice(0, 3);
      const snEl = $("stockNewsList");
      $("stockNewsMeta").textContent = `${cur.name} · ${stockNews.length} 条`;
      if (snEl) {
        snEl.innerHTML = stockNews.length
          ? stockNews
              .map(
                (n) => `
                <a class="news-item${n.tag === "异动催化" ? " is-red" : ""}" href="${n.url || "#"}" target="_blank" rel="noopener">
                  <div class="news-item-top">
                    <span class="news-tag${n.tag === "异动催化" ? " hot" : ""}">${n.tag || "个股动态"}</span>
                    <span class="news-item-meta">${n.time || ""} · ${n.source || ""}</span>
                  </div>
                  <div class="news-item-title">${n.title}</div>
                </a>`
              )
              .join("")
          : '<div class="muted-text" style="padding:20px 14px;">暂无与该标的强相关的异动催化</div>';
      }
    }

    queueListEl.innerHTML = "";
    queue.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "stock-row tq-side-row" +
        (item.symbol === state.selectedTriageSymbol ? " active" : "") +
        (item.isDropped ? " is-dropped" : "");
      const tagsHtml = item.tags.slice(0, 3).map((t) => `<span class="tq-tag ${t.cls}">${t.text}</span>`).join("");
      btn.innerHTML = `
        <div class="stock-row-top">
          <span class="stock-row-left">
            <span class="tq-rank-sm">${idx + 1}</span>
            <span class="stock-row-name">${item.name}</span>
          </span>
          <span class="stock-row-pct ${pctClass(item.quote.change_pct)}">${fmtPct(item.quote.change_pct)}</span>
        </div>
        <div class="tq-tags-row" style="margin-top:4px;">${tagsHtml}</div>
      `;
      btn.addEventListener("click", () => {
        state.selectedTriageSymbol = item.symbol;
        queueListEl.querySelectorAll(".tq-side-row").forEach((el, i) => el.classList.toggle("active", i === idx));
        renderSelectedTriageDetail();
      });
      queueListEl.appendChild(btn);
    });

    renderSelectedTriageDetail();
  }

  function bindEvents() {
    document.querySelectorAll(".side-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.dataset.view;
        document.querySelectorAll(".side-nav-btn").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".view-pane").forEach((p) => p.classList.toggle("active", p.id === state.view));
        const isWb = state.view === "view-workbench";
        const isTr = state.view === "view-triage";
        const isPnl = state.view === "view-pnl";
        $("sidebarWatchlist").classList.toggle("hidden", !isWb);
        $("sidebarTriageQueue").classList.toggle("hidden", !isTr);
        $("dateBarWrap").classList.toggle("hidden", !(isWb || isPnl));
        $("sourceBadge").classList.toggle("hidden", !isWb || !state.run || !state.run.is_demo);
        $("strategyBadge").classList.remove("hidden");
        $("runStatusPill").classList.toggle("hidden", isPnl || !state.run || state.run.status !== "failed");
        $("pageTitle").textContent = isTr ? "盘中作战" : isWb ? "盘前标的" : "盘后回溯";
        syncUrlState();
        closeDrawers();
        if (isPnl) {
          syncTopDateBar();
          loadPnlReadonly();
        } else if (state.view === "view-triage") {
          renderTriageConsole();
        } else {
          syncTopDateBar();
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
      const ctx = getActiveDateContext();
      const dates = ctx.dates;
      if (!dates.length) return;
      const idx = dates.indexOf(ctx.activeDate);
      const nextDt = idx < 0 ? dates[0] : dates[Math.min(dates.length - 1, idx + 1)];
      if (!nextDt || nextDt === ctx.activeDate) return;
      if (ctx.mode === "review") loadDailyReviewReadonly(nextDt);
      else selectTradeDate(nextDt);
    });
    $("btnNextDate").addEventListener("click", () => {
      const ctx = getActiveDateContext();
      const dates = ctx.dates;
      if (!dates.length) return;
      const idx = dates.indexOf(ctx.activeDate);
      const nextDt = idx < 0 ? dates[0] : dates[Math.max(0, idx - 1)];
      if (!nextDt || nextDt === ctx.activeDate) return;
      if (ctx.mode === "review") loadDailyReviewReadonly(nextDt);
      else selectTradeDate(nextDt);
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

    const resetBtn = $("btnResetZoom");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        const cand = findActiveCandidate();
        if (!cand) return;
        delete state.zoomBySymbol[cand.symbol];
        drawChartForCandidate(cand);
      });
    }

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
      if (state.drillReturnView === "view-strategy-lab") {
        loadStrategyLab("market");
      } else {
        document.querySelector('[data-view="view-workbench"]').click();
      }
    });
    if ($("btnJumpMarketLab")) {
      $("btnJumpMarketLab").addEventListener("click", () => loadStrategyLab("market"));
    }
    if ($("btnTrackSim")) $("btnTrackSim").addEventListener("click", () => switchReviewTrack("sim"));
    if ($("btnTrackLive")) $("btnTrackLive").addEventListener("click", () => switchReviewTrack("live"));
    if ($("btnOpenStratSwitchFromReview")) {
      $("btnOpenStratSwitchFromReview").addEventListener("click", () => $("strategyBadge").click());
    }
    async function syncActiveStrategyBadge() {
      try {
        const res = await apiGet("/api/strategies");
        if (!res || !res.ok) return;
        const list = res.strategies || [];
        const activeStr = res.active_strategy || "";
        const activeId = activeStr ? activeStr.split("@")[0] : (state.run && state.run.strategy && state.run.strategy.id) || "limit-up-tight";
        const activeVer = activeStr && activeStr.includes("@") ? activeStr.split("@")[1] : "";
        const picked = list.find((s) => s.id === activeId) || list[0];
        if (picked) {
          const ver = activeVer || picked.latest_version || "v1.0";
          state.activeStrategyLabel = `${picked.name || picked.id} ${ver} ▾`;
          state.activeStrategyObj = picked;
          $("strategyBadge").textContent = state.activeStrategyLabel;
          const ir = picked.intraday_rules || {};
          const hintEl = $("triageQueueRuleHint");
          if (hintEl) {
            const trig = ir.trigger_gain_pct != null && Number(ir.trigger_gain_pct) > 0 ? `硬红线 ≥+${ir.trigger_gain_pct}%` : "支撑低吸 · 不追高";
            hintEl.textContent = `${trig} · 共振 > 活口 > 板块`;
          }
        }
      } catch (_) {}
    }

    function setLabSubView(sub = "overview") {
      state.labSub = sub;
      const isOv = sub === "overview";
      const isMkt = sub === "market";
      const isBt = sub === "backtest";
      const isSt = sub === "strategies";
      $("labOverviewView").classList.toggle("hidden", !isOv);
      $("labSubMarket").classList.toggle("hidden", !isMkt);
      $("labSubBacktest").classList.toggle("hidden", !isBt);
      $("labSubStrategies").classList.toggle("hidden", !isSt);
      $("btnRunCompareAll").classList.toggle("hidden", !isBt);
      $("btnBackFromLab").textContent = isOv ? "← 返回" : "← 返回研判总览";
      $("labMainTitle").textContent = isOv
        ? "策略研判空间"
        : isMkt
        ? "私有市场指标详情"
        : isBt
        ? "多策略回溯评估"
        : "策略库与全链路剧本";
      $("labMainSub").textContent = isOv
        ? "私有指标 + 策略回溯 → 市场定性与策略推荐"
        : isMkt
        ? "大盘脉搏 + 热点板块热力图 + 二筛排除环图（点击可下钻全量明细）"
        : isBt
        ? "全市场同窗口横向回测报告与历史实验归档"
        : "每套策略统一覆盖盘前标的与盘中作战，切换后全站生效";
    }

    async function loadBacktestDocsInLab() {
      const listEl = $("btReportList");
      const bodyEl = $("btReaderBody");
      if (!listEl || !bodyEl) return;
      listEl.innerHTML = '<div class="muted-text" style="padding:14px;">正在读取回溯实验报告...</div>';
      bodyEl.innerHTML = "";
      try {
        const res = await apiGet("/api/backtest-docs");
        const docs = (res && res.docs) || [];
        if ($("btTotalPill")) $("btTotalPill").textContent = `${docs.length} 份`;
        if (!docs.length) {
          listEl.innerHTML = '<div class="muted-text" style="padding:14px;">暂无回溯实验报告</div>';
          bodyEl.innerHTML = '<div class="muted-text" style="padding:24px;">点击右上角「一键策略回溯对比」即可生成最新全市场对比报告。</div>';
          return;
        }
        const openDoc = (idx) => {
          const d = docs[idx];
          listEl.querySelectorAll(".bt-list-item").forEach((el, i) => el.classList.toggle("active", i === idx));
          $("btReaderTitle").textContent = d.title;
          $("btReaderFile").textContent = d.filename;
          bodyEl.innerHTML = renderMarkdownLite(d.content);
        };
        listEl.innerHTML = docs
          .map(
            (d, i) => `
            <button type="button" class="bt-list-item${i === 0 ? " active" : ""}" data-bti="${i}">
              <span class="bt-idx">${i + 1}</span>
              <div class="bt-item-text">
                <strong>${d.title}</strong>
                <span class="muted-text">${d.filename.replace(/\.md$/, "")}</span>
              </div>
            </button>`
          )
          .join("");
        listEl.querySelectorAll(".bt-list-item").forEach((btn) => {
          btn.addEventListener("click", () => openDoc(Number(btn.dataset.bti)));
        });
        openDoc(0);
      } catch (err) {
        bodyEl.innerHTML = `<div class="muted-text" style="padding:24px;">读取失败：${err}</div>`;
      }
    }

    async function loadStrategyLab(initialSub = "overview") {
      if (state.view && state.view !== "view-strategy-lab") state.prevView = state.view;
      state.view = "view-strategy-lab";
      document.querySelectorAll(".view-pane").forEach((p) => p.classList.toggle("active", p.id === "view-strategy-lab"));
      document.querySelectorAll(".side-nav-btn").forEach((b) => b.classList.remove("active"));
      $("sidebarWatchlist").classList.add("hidden");
      $("sidebarTriageQueue").classList.add("hidden");
      $("dateBarWrap").classList.add("hidden");
      $("pageTitle").textContent = "策略研判空间";
      setLabSubView(initialSub);

      loadBacktestDocsInLab();

      const listContainer = $("labStrategyList");
      listContainer.innerHTML = '<div class="muted-text" style="padding:18px 0;">正在加载全链路策略剧本...</div>';
      try {
        const [res, rv] = await Promise.all([apiGet("/api/strategies"), apiGet("/api/daily-review").catch(() => null)]);
        const list = (res && res.strategies) || [];
        const evalDate = res && res.eval_report_date;
        if ($("labEvalDateMeta") && evalDate) {
          $("labEvalDateMeta").textContent = `回测实绩来源：${evalDate} 多策略同窗口横向回测 · 切换后盘前/盘中/盘后同步生效`;
        }
        const activeStr = (res && res.active_strategy) || "";
        const activeId = activeStr ? activeStr.split("@")[0] : (state.run && state.run.strategy && state.run.strategy.id) || "limit-up-tight";

        // 1. 顶部主决策卡（市场定性 ──▶ Agent 策略推荐 + 一键采纳）
        const rec = (rv && rv.ok && rv.strategy_recommendation) || null;
        const quickBtn = $("btnLabQuickSwitch");
        if (rec) {
          const isSw = rec.action === "switch" && rec.strategy_id && rec.strategy_id !== activeId;
          $("labRecBadge").textContent = isSw ? "Agent 推荐切换" : "Agent 建议维持";
          $("labRecTarget").textContent = isSw
            ? `推荐试切：${rec.strategy_name || rec.strategy_id} ${rec.version || ""}`
            : `继续沿用：${(list.find((x) => x.id === activeId) || {}).name || activeId}`;
          $("labRecText").textContent = rec.reason || "当前策略与市场环境匹配度良好。";
          $("labRecSub").textContent = `${rv.review_date} 模拟盘判卷 + 私有指标`;
          if (quickBtn) {
            quickBtn.classList.toggle("hidden", !isSw);
            quickBtn.onclick = async () => {
              quickBtn.disabled = true;
              const r = await fetch("/api/strategy/switch", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ strategy_id: rec.strategy_id, version: rec.version || "v1.0" }),
              });
              const d = await r.json();
              quickBtn.disabled = false;
              if (d.ok) {
                await syncActiveStrategyBadge();
                await loadStrategyLab("overview");
              }
            };
          }
        }

        // 2. 聚合卡 02：多策略回溯评估一览（榜首 vs 当前生效）
        const btBody = $("hubBacktestBody");
        const btFoot = $("hubBacktestFoot");
        if (btBody) {
          const withEval = list.filter((s) => s.backtest_eval);
          const parseRet = (s) => parseFloat(String((s.backtest_eval || {}).avg_ret_5d || "-999").replace("%", "")) || -999;
          const sortedEv = [...withEval].sort((a, b) => parseRet(b) - parseRet(a));
          const top1 = sortedEv[0];
          const curS = list.find((s) => s.id === activeId);
          if (top1) {
            const rows = [top1];
            if (curS && curS.id !== top1.id && curS.backtest_eval) rows.push(curS);
            btBody.innerHTML = rows
              .map((s, idx) => `
                <div class="lhc-bt-row">
                  <div class="lhc-bt-name">
                    <strong>${s.name}</strong>
                    <span class="${idx === 0 ? "ssc-rec-pill" : "ssc-active-pill"}">${idx === 0 ? "回测 #1" : "当前生效"}</span>
                  </div>
                  <div class="lhc-bt-nums">
                    <span>5日均收 <b class="${String(s.backtest_eval.avg_ret_5d).startsWith("+") ? "pct-up" : "pct-down"}">${s.backtest_eval.avg_ret_5d}</b></span>
                    <span>胜率 <b>${s.backtest_eval.win_5d}</b></span>
                    <span>盈亏比 <b>${s.backtest_eval.win_loss_ratio}</b></span>
                  </div>
                </div>
              `)
              .join("");
            if (btFoot && evalDate) btFoot.textContent = `基准：${evalDate} 18日全市场同窗口 · 点击看完整报告`;
          } else {
            btBody.innerHTML = '<div class="muted-text">暂无横向回测数据，点击进入运行一键对比</div>';
          }
        }

        // 3. 聚合卡 03：策略库精简一览 + 子模块 03 全链路剧本
        const renderLabCards = (curActiveId) => {
          const recId = rec && rec.action === "switch" ? rec.strategy_id : null;
          const ordered = [...list].sort((a, b) => {
            const rankOf = (s) => (s.id === curActiveId ? 0 : s.id === recId ? 1 : 2);
            return rankOf(a) - rankOf(b);
          });

          const miniEl = $("hubStratMiniList");
          if (miniEl) {
            miniEl.innerHTML = ordered
              .map((s) => {
                const isAct = s.id === curActiveId;
                const isRc = s.id === recId && !isAct;
                const ir = s.intraday_rules || {};
                const tagTxt = ir.trigger_gain_pct > 0 ? `≥+${ir.trigger_gain_pct}%` : "低吸";
                return `
                  <div class="lhc-mini-row">
                    <span><strong>${s.name}</strong> <em class="muted-text">${tagTxt}</em></span>
                    ${isAct ? '<span class="ssc-active-pill">当前生效</span>' : isRc ? '<span class="ssc-rec-pill">Agent 推荐</span>' : '<span class="ssc-standby-pill">待切换</span>'}
                  </div>
                `;
              })
              .join("");
          }

          listContainer.innerHTML = ordered
            .map((s) => {
              const isActive = s.id === curActiveId;
              const isRec = s.id === recId && !isActive;
              const rawLastV = s.latest_version || (s.versions && s.versions[s.versions.length - 1]) || "v1.0";
              const ver = typeof rawLastV === "object" ? (rawLastV.version || "v1.0") : String(rawLastV);
              const ir = s.intraday_rules || {};
              const ev = s.backtest_eval || null;
              const preTxt = ir.premarket_summary || s.description || "按策略 YAML 规则执行一筛与二筛";
              const trigTxt = ir.trigger_gain_pct != null && Number(ir.trigger_gain_pct) > 0 ? `硬红线 ≥+${ir.trigger_gain_pct}%` : "低吸不追高";
              const chaseTxt = ir.max_open_chase_pct != null ? `高开警戒 ≥+${ir.max_open_chase_pct}%` : "";
              const intraTxt = [ir.entry_discipline, ir.exit_discipline].filter(Boolean).join("；") || "按作战卡突破位介入、破防守位放弃";
              const evalHtml = ev
                ? `<div class="lab-eval-chips">
                    <span class="lab-ev-chip">5日胜率 <b>${ev.win_5d}</b></span>
                    <span class="lab-ev-chip">爆发≥7% <b>${ev.pop_7_5d}</b></span>
                    <span class="lab-ev-chip">5日均收 <b class="${String(ev.avg_ret_5d).startsWith("+") ? "pct-up" : "pct-down"}">${ev.avg_ret_5d}</b></span>
                    <span class="lab-ev-chip">盈亏比 <b>${ev.win_loss_ratio}</b></span>
                   </div>`
                : "";
              return `
                <div class="strat-switch-card lab-strat-card${isActive ? " is-active" : ""}">
                  <div class="ssc-main">
                    <div class="ssc-head">
                      <strong>${s.name || s.id}</strong>
                      <span class="strat-tag">${s.id} · ${ver}</span>
                      ${isActive ? '<span class="ssc-active-pill">当前生效</span>' : isRec ? '<span class="ssc-rec-pill">Agent 推荐</span>' : '<span class="ssc-standby-pill">待切换</span>'}
                      ${s.market_regime ? `<span class="muted-text" style="font-size:12px;">适用：${s.market_regime}</span>` : ""}
                    </div>
                    ${evalHtml}
                    <div class="lab-dual-rules">
                      <div class="lab-rule-col">
                        <span class="lab-rule-tag">盘前标的</span>
                        <p>${preTxt}</p>
                      </div>
                      <div class="lab-rule-col">
                        <span class="lab-rule-tag">盘中作战 · ${trigTxt}${chaseTxt ? " · " + chaseTxt : ""}</span>
                        <p>${intraTxt}</p>
                      </div>
                    </div>
                  </div>
                  <div class="ssc-actions">
                    <button type="button" class="btn btn-subtle btn-sm btn-view-strat" data-sid="${s.id}" data-ver="${ver}">查看 Skill</button>
                    ${
                      isActive
                        ? ""
                        : `<button type="button" class="btn btn-primary btn-sm btn-apply-strat" data-sid="${s.id}" data-ver="${ver}">设为当前</button>`
                    }
                  </div>
                </div>
                <div class="strat-detail-drawer hidden" id="sdet-${s.id}"></div>
              `;
            })
            .join("");

          listContainer.querySelectorAll(".btn-view-strat").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const sid = btn.dataset.sid;
              const ver = btn.dataset.ver;
              const drawer = $(`sdet-${sid}`);
              if (!drawer) return;
              if (!drawer.classList.contains("hidden")) {
                drawer.classList.add("hidden");
                btn.textContent = "查看 Skill";
                return;
              }
              drawer.classList.remove("hidden");
              drawer.innerHTML = '<div class="muted-text" style="padding:10px 12px;">正在读取策略详情与 Skill 文档...</div>';
              btn.textContent = "收起 Skill";
              try {
                const d = await apiGet(`/api/strategies/detail?id=${encodeURIComponent(sid)}&version=${encodeURIComponent(ver)}`);
                if (!d.ok || !d.strategy) {
                  drawer.innerHTML = '<div class="muted-text" style="padding:10px 12px;">读取详情失败</div>';
                  return;
                }
                const st = d.strategy;
                const rulesKv = Object.entries(st.stage2_rules || {})
                  .map(([k, v]) => `<span class="strat-tag">${k}: ${v}</span>`)
                  .join("");
                drawer.innerHTML = `
                  <div class="sdet-inner">
                    <div class="sdet-sec-title">核心参数阈值（${st.id}@${st.version}）</div>
                    <div class="strat-tags" style="margin-bottom:10px;">${rulesKv || '<span class="muted-text">无</span>'}</div>
                    <div class="sdet-sec-title">策略 Skill 说明</div>
                    <div class="sdet-md">${renderMarkdownLite(st.skill_md || st.description || "")}</div>
                  </div>
                `;
              } catch (err) {
                drawer.innerHTML = `<div class="muted-text" style="padding:10px 12px;">读取失败：${err}</div>`;
              }
            });
          });

          listContainer.querySelectorAll(".btn-apply-strat").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const sid = btn.dataset.sid;
              const ver = btn.dataset.ver;
              btn.disabled = true;
              try {
                const r = await fetch("/api/strategy/switch", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ strategy_id: sid, version: ver }),
                });
                const d = await r.json();
                if (!d.ok) {
                  alert("切换策略失败：" + (d.error || "未知错误"));
                  btn.disabled = false;
                  return;
                }
                await syncActiveStrategyBadge();
                renderLabCards(sid);
              } catch (err) {
                alert("切换策略出错：" + err);
                btn.disabled = false;
              }
            });
          });
        };

        renderLabCards(activeId);
      } catch (err) {
        listContainer.innerHTML = `<div class="muted-text">加载策略列表失败：${err}</div>`;
      }
    }

    async function triggerMultiStrategyCompare(btnEl) {
      if (btnEl) {
        btnEl.disabled = true;
        btnEl.textContent = "全市场回溯对比中...";
      }
      try {
        const resp = await fetch("/api/backtests/compare-all", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sample_dates_count: 18 }),
        });
        const res = await resp.json();
        if (!res.ok) {
          alert("策略回溯对比失败：" + (res.error || "未知错误"));
          return;
        }
        await loadStrategyLab("backtest");
      } catch (err) {
        alert("回溯对比请求失败：" + err);
      } finally {
        if (btnEl) {
          btnEl.disabled = false;
          btnEl.textContent = "一键策略回溯对比";
        }
      }
    }

    $("btnRunCompareAll").addEventListener("click", () => triggerMultiStrategyCompare($("btnRunCompareAll")));
    $("strategyBadge").addEventListener("click", () => loadStrategyLab("overview"));
    $("cardOpenSubMarket").addEventListener("click", () => setLabSubView("market"));
    $("cardOpenSubBacktest").addEventListener("click", () => setLabSubView("backtest"));
    $("cardOpenSubStrategies").addEventListener("click", () => setLabSubView("strategies"));
    $("btnBackFromLab").addEventListener("click", () => {
      if (state.labSub && state.labSub !== "overview") {
        setLabSubView("overview");
        return;
      }
      const target = state.prevView && state.prevView !== "view-strategy-lab" ? state.prevView : "view-triage";
      const nav = document.querySelector(`.side-nav-btn[data-view="${target}"]`);
      if (nav) nav.click();
    });
    const renderMarkdownLite = (md) => {
      // Strip YAML frontmatter if present
      const cleanMd = md.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/, "");
      const lines = cleanMd.split(/\r?\n/);
      let html = "";
      let inTable = false;
      let inList = false;
      const fmtInline = (s) =>
        s
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
          .replace(/`([^`]+)`/g, "<code>$1</code>");
      for (const raw of lines) {
        const ln = raw.trim();
        if (!ln || ln === "---") {
          if (inTable) { html += "</tbody></table></div>"; inTable = false; }
          if (inList) { html += "</ul>"; inList = false; }
          continue;
        }
        if (ln.startsWith("|") && ln.endsWith("|")) {
          const cells = ln.slice(1, -1).split("|").map((c) => c.trim());
          if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue;
          if (!inTable) {
            if (inList) { html += "</ul>"; inList = false; }
            html += '<div class="bt-table-wrap"><table class="bt-table"><thead><tr>' + cells.map((c) => `<th>${fmtInline(c)}</th>`).join("") + "</tr></thead><tbody>";
            inTable = true;
          } else {
            html += "<tr>" + cells.map((c) => `<td>${fmtInline(c)}</td>`).join("") + "</tr>";
          }
          continue;
        }
        if (inTable) { html += "</tbody></table></div>"; inTable = false; }
        if (ln.startsWith("### ")) { html += `<h4 class="bt-h3">${fmtInline(ln.slice(4))}</h4>`; continue; }
        if (ln.startsWith("## ")) { html += `<h3 class="bt-h2">${fmtInline(ln.slice(3))}</h3>`; continue; }
        if (ln.startsWith("# ")) { html += `<h2 class="bt-h1">${fmtInline(ln.slice(2))}</h2>`; continue; }
        if (ln.startsWith("> ")) { html += `<blockquote class="bt-quote">${fmtInline(ln.slice(2))}</blockquote>`; continue; }
        if (ln.startsWith("- ") || /^\d+\.\s/.test(ln)) {
          if (!inList) { html += '<ul class="bt-list">'; inList = true; }
          html += `<li>${fmtInline(ln.replace(/^(-\s|\d+\.\s)/, ""))}</li>`;
          continue;
        }
        if (inList) { html += "</ul>"; inList = false; }
        html += `<p class="bt-p">${fmtInline(ln)}</p>`;
      }
      if (inTable) html += "</tbody></table></div>";
      if (inList) html += "</ul>";
      return html;
    };

    $("btnSkillLibrary").addEventListener("click", async () => {
      $("stratModalCard").classList.add("modal-wide");
      $("stratModalTitle").textContent = "Skill 标准库";
      $("stratModalBody").innerHTML = '<div class="muted-text" style="padding:18px 0;">正在读取 Skill 库...</div>';
      $("strategyModal").classList.remove("hidden");
      try {
        const res = await apiGet("/api/skills");
        const skills = (res && res.skills) || [];
        if (!skills.length) {
          $("stratModalBody").innerHTML = '<div class="muted-text" style="padding:18px 0;">暂无 Skill 文档</div>';
          return;
        }
        const sysSkills = skills.map((sk, i) => ({ ...sk, _idx: i })).filter((sk) => sk.category === "系统 Skill");
        const stratSkills = skills.map((sk, i) => ({ ...sk, _idx: i })).filter((sk) => sk.category !== "系统 Skill");
        const renderGroup = (title, arr) =>
          arr.length
            ? `<div class="skill-group-head">${title}<span>${arr.length}</span></div>` +
              arr
                .map(
                  (sk) => `
                  <button type="button" class="skill-nav-item${sk._idx === 0 ? " active" : ""}" data-ski="${sk._idx}">
                    <strong>${sk.id}</strong>
                  </button>`
                )
                .join("")
            : "";
        $("stratModalBody").innerHTML = `
          <div class="skill-lib-grid">
            <div class="skill-lib-nav">
              ${renderGroup("系统 Skill", sysSkills)}
              ${renderGroup("策略 Skill", stratSkills)}
            </div>
            <div class="skill-lib-reader">
              <div id="skillPathMeta" class="muted-text" style="margin-bottom:8px;">${skills[0].path}</div>
              <div id="skillDocBody">${renderMarkdownLite(skills[0].content)}</div>
            </div>
          </div>
        `;
        $("stratModalBody").querySelectorAll(".skill-nav-item").forEach((btn) => {
          btn.addEventListener("click", () => {
            const sk = skills[Number(btn.dataset.ski)];
            $("stratModalBody").querySelectorAll(".skill-nav-item").forEach((x) => x.classList.toggle("active", x === btn));
            $("skillPathMeta").textContent = sk.path;
            $("skillDocBody").innerHTML = renderMarkdownLite(sk.content);
          });
        });
      } catch (err) {
        $("stratModalBody").innerHTML = `<div class="muted-text">读取 Skill 库失败：${err}</div>`;
      }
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
    syncActiveStrategyBadge();
  }

  bindEvents();
  $("dateBarWrap").classList.toggle("hidden", !(state.view === "view-workbench" || state.view === "view-pnl"));
  if (state.view && state.view !== "view-triage") {
    const navBtn = document.querySelector(`.side-nav-btn[data-view="${state.view}"]`);
    if (navBtn) navBtn.click();
  }
  loadRun(state.runId, true);
})();
