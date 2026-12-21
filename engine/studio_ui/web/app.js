/* Archo Studio — 纯只读单次运行策略工作台控制器
 * 支持：重点名单 + 二筛排除原因占比 + 全池任意股票搜索 + 日K(5原语)/5分钟切换 + 操作预演 + 跨刷新保留缩放与滚动
 */
(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    view: "view-workbench",
    runId: new URLSearchParams(window.location.search).get("run_id") || null,
    selectedDate: null,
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
    const picker = $("runDatePicker");
    // Build date -> latest run_id index (每日一筛)
    const byDate = {};
    const dates = [];
    state.runs.forEach((r) => {
      if (r.trade_date && !byDate[r.trade_date]) {
        byDate[r.trade_date] = r.run_id;
        dates.push(r.trade_date);
      }
    });
    dates.sort((a, b) => (a < b ? 1 : -1)); // newest first
    state.runsByDate = byDate;
    state.availableDates = dates;

    // 永远尊重用户主动选中的日期 state.selectedDate，绝不自动覆盖回旧日期
    const activeDate = state.selectedDate || (run && run.trade_date) || dates[0] || "";
    state.selectedDate = activeDate;
    $("dateTriggerLabel").textContent = activeDate || "选择日期";
    if (picker) picker.value = activeDate;

    // 渲染浮层内「有筛选记录的日期」快捷胶囊
    const chipsEl = $("dateChipsList");
    if (chipsEl) {
      chipsEl.innerHTML = dates.length
        ? dates
            .slice(0, 12)
            .map(
              (dt) =>
                `<button type="button" class="date-chip${dt === activeDate ? " active" : ""}" data-dt="${dt}">${dt}</button>`
            )
            .join("")
        : '<span class="muted-text" style="font-size:12px;">暂无历史记录</span>';
      chipsEl.querySelectorAll(".date-chip").forEach((btn) => {
        btn.addEventListener("click", () => {
          $("datePopover").classList.add("hidden");
          selectTradeDate(btn.dataset.dt);
        });
      });
    }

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

    // 隐藏常规初筛来源标注；仅当演示数据时明确提示「演示」
    if (run.is_demo) {
      srcEl.className = "source-badge src-demo";
      srcEl.textContent = "演示";
      srcEl.classList.remove("hidden");
    } else {
      srcEl.classList.add("hidden");
    }

    const st = run.strategy || {};
    $("strategyBadge").textContent = `${st.name || st.id || "--"} ${st.version || ""} ⚙`.trim();

    // 仅异常/失败时展示状态徽章，正常完成保持顶栏极简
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
    state.selectedDate = dt;
    const targetId = state.runsByDate && state.runsByDate[dt];
    if (targetId) {
      loadRun(targetId, true);
    } else {
      state.runId = null;
      state.run = null;
      state.selectedSymbol = null;
      renderTopBar();
      renderWatchlist();
      renderDetail();
      $("emptyRunState").classList.remove("hidden");
      $("emptyRunState").querySelector("h2").textContent = `${dt} 暂无筛选记录`;
      $("emptyRunState").querySelector("p").textContent = "请点上方日期切换其他已筛交易日，或在桌面 Agent 发起当日筛选。";
    }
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

    // 二筛排除原因占比（彩色堆叠条 + 紧凑 2 列图例，点击穿透查看全部淘汰标的）
    const summary = run.stage2_summary || {};
    const bd = summary.breakdown || [];
    const bdBox = $("breakdownBox");
    const bdPalette = ["#4b5563", "#d97706", "#dc2626", "#2563eb", "#7c3aed", "#0d9488"];
    if (bd.length) {
      bdBox.classList.remove("hidden");
      $("cntNonFocus").textContent = `${summary.excluded_or_unverified_count || 0} 只`;
      $("bdStackedBar").innerHTML = bd
        .map((it, idx) => `<span style="width:${Math.max(2, it.pct_of_excluded || it.pct_of_pool)}%;background:${bdPalette[idx % bdPalette.length]}" title="${it.reason}: ${it.count}只 (${it.pct_of_pool}%)"></span>`)
        .join("");

      const bdList = $("breakdownList");
      bdList.innerHTML = "";
      bd.slice(0, 6).forEach((it, idx) => {
        const color = bdPalette[idx % bdPalette.length];
        const shortName = it.reason.replace(/（.*?）/g, "");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "compact-pill-row";
        btn.title = `${it.reason}：${it.count}只（点击查看全部）`;
        btn.innerHTML = `
          <span class="bd-label-dot"><i style="background:${color}"></i><span class="pill-name">${shortName}</span></span>
          <span class="pill-num">${it.pct_of_pool}% · ${it.count}只 ›</span>
        `;
        btn.addEventListener("click", () => openDrilldown("reason", it.reason, it.count));
        bdList.appendChild(btn);
      });
    } else {
      bdBox.classList.add("hidden");
    }

    // 初筛热点板块分布 Top 6（2列×3行紧凑微条，一屏零滚动）
    const secDist = ((run.stage1 && run.stage1.sector_distribution) || []).slice(0, 6);
    const secBox = $("sectorBox");
    if (secDist.length) {
      secBox.classList.remove("hidden");
      $("cntStage1Sec").textContent = `初筛 ${counts.stage1_candidates || 0} 只`;
      const maxPct = Math.max(...secDist.map((x) => x.pct || 0), 1);
      const secList = $("sectorList");
      secList.innerHTML = "";
      secDist.forEach((s) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "compact-sec-row";
        btn.title = `${s.sector}：${s.count}只（点击查看全部）`;
        btn.innerHTML = `
          <div class="bd-top"><span>${s.sector}</span><span>${s.count}只 (${s.pct}%)</span></div>
          <div class="bd-bar"><div class="bd-fill" style="width:${Math.min(100, (s.pct / maxPct) * 100)}%;background:#1c1d20"></div></div>
        `;
        btn.addEventListener("click", () => openDrilldown("sector", s.sector, s.count));
        secList.appendChild(btn);
      });
    } else {
      secBox.classList.add("hidden");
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
      const res = await apiGet(target + qs);
      if (!res.ok || res.unchanged) return;
      const prevRunId = state.run && state.run.run_id;
      state.run = res.run || null;
      state.runs = res.runs || [];
      state.previousSuccess = res.previous_success || null;
      state.lastUpdatedAt = state.run ? state.run.updated_at : null;
      if (state.run) {
        state.runId = state.run.run_id;
        const u = new URL(window.location.href);
        if (u.searchParams.get("run_id") !== state.run.run_id) {
          u.searchParams.set("run_id", state.run.run_id);
          window.history.replaceState({}, "", u.toString());
        }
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
      $("drillTitle").textContent = `二筛排除：${key}`;
      $("drillSub").textContent = `共 ${items.length} 只股票因该原因被淘汰（支持页内搜索与点进看图）`;
    } else {
      items = all.filter((c) => (c.stage1_raw && c.stage1_raw.sector) === key || c.sector === key);
      $("drillTitle").textContent = `初筛热点板块：${key}`;
      $("drillSub").textContent = `本次初筛中属于「${key}」的全部 ${items.length} 只股票`;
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
      tr.innerHTML = `
        <td><strong>${c.name}</strong> <span class="muted-text">${c.symbol}</span></td>
        <td><span class="decision-badge ${badgeCls}">${c.decision}</span></td>
        <td>${c.latest_price !== null && c.latest_price !== undefined ? Number(c.latest_price).toFixed(2) : "--"}</td>
        <td class="${pctClass(c.change_pct)}">${fmtPct(c.change_pct)}</td>
        <td class="reason-cell">${c.exclude_reason || c.short_reason || c.why_included || "--"}</td>
        <td><button type="button" class="btn btn-subtle btn-xs" data-jump="${c.symbol}">看图</button></td>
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
    const wrapEl = $("triageTableWrap");
    const pillsEl = $("triageSummaryPills");
    const tbody = $("triageTableBody");

    if (!triage) {
      emptyEl.classList.remove("hidden");
      wrapEl.classList.add("hidden");
      pillsEl.innerHTML = "";
      return;
    }
    emptyEl.classList.add("hidden");
    wrapEl.classList.remove("hidden");
    $("triageConsoleSub").textContent = `评估时间：${triage.evaluated_at || "--"} · 重点池 ${triage.total_focus} 只（保留 ${triage.kept_count} · 挂掉 ${triage.dropped_count} · 待核实 ${triage.unverified_count}）`;
    pillsEl.innerHTML = `
      <span class="status-pill st-ok">保留作战 ${triage.kept_count}</span>
      <span class="status-pill st-fail">直接挂掉 ${triage.dropped_count}</span>
      <span class="status-pill st-wait">待核实 ${triage.unverified_count}</span>
    `;

    const allRows = [...(triage.kept || []), ...(triage.unverified || []), ...(triage.dropped || [])];
    tbody.innerHTML = "";
    allRows.forEach((it) => {
      const q = it.quote || {};
      const bc = it.battle_card || {};
      const tr = document.createElement("tr");
      if (it.triage_code === "dropped") tr.className = "row-dropped";
      tr.innerHTML = `
        <td><strong>${it.name}</strong> <span class="muted-text">${it.symbol}</span></td>
        <td><span class="triage-chip ${it.triage_code}" style="margin:0;">${it.triage_status}</span></td>
        <td>${q.prev_close ? Number(q.prev_close).toFixed(2) : "--"}</td>
        <td>${q.open_price ? Number(q.open_price).toFixed(2) : "未获取"} <span class="${pctClass(q.open_pct)}">${fmtPct(q.open_pct)}</span></td>
        <td>${bc.breakout_alert_price ? Number(bc.breakout_alert_price).toFixed(2) : "--"}</td>
        <td>${bc.stop_alert_price ? Number(bc.stop_alert_price).toFixed(2) : "--"}</td>
        <td>${bc.target_15m_amount_yi ? bc.target_15m_amount_yi + "亿" : "--"}</td>
        <td class="reason-cell">${it.reason || ""}</td>
        <td>
          <button type="button" class="btn btn-subtle btn-xs" data-jump="${it.symbol}">看图</button>
          <button type="button" class="btn btn-subtle btn-xs" data-copy="${bc.alert_copy_text || ""}">复制预警</button>
        </td>
      `;
      tr.querySelector("[data-jump]").addEventListener("click", () => {
        state.selectedSymbol = it.symbol;
        document.querySelector('[data-view="view-workbench"]').click();
      });
      const cpBtn = tr.querySelector("[data-copy]");
      cpBtn.addEventListener("click", () => {
        if (navigator.clipboard && bc.alert_copy_text) {
          navigator.clipboard.writeText(bc.alert_copy_text);
          cpBtn.textContent = "已复制";
          setTimeout(() => { cpBtn.textContent = "复制预警"; }, 1200);
        }
      });
      tbody.appendChild(tr);
    });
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
      $("datePopover").classList.toggle("hidden");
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
    $("runDatePicker").addEventListener("change", (e) => {
      $("datePopover").classList.add("hidden");
      selectTradeDate(e.target.value);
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
      const s1 = state.run.stage1 || {};
      $("stratModalTitle").textContent = `${st.name || st.id || "当前策略"} ${st.version || ""}`.trim();
      const rows = [
        ["策略文件", `skills/strategies/${st.id || "--"}/${st.version || "--"}.yaml`],
        ["一筛口径", s1.query || "近22日精确涨停，沪深主板或创业板，非ST"],
        ["涨停回看窗口", `${rules.lookback_days ?? 22} 个交易日`],
        ["涨停后整理天数", `${rules.min_consolidation_days ?? 2} ~ ${rules.max_consolidation_days ?? 12} 日`],
        ["近5日振幅上限", `<= ${rules.max_tight_amplitude_pct ?? 15}%`],
        ["整理期缩量比上限", `<= ${rules.max_volume_shrink_ratio ?? 0.75}x`],
        ["涨停实体中位防守", rules.require_above_limit_up_mid === false ? "不要求" : "必须全程守住涨停实体中位"],
        ["最低日成交额", `>= ${rules.min_daily_amount_yi ?? 3} 亿元`],
      ];
      $("stratModalBody").innerHTML =
        '<div class="kv-grid" style="margin-top:0;">' +
        rows.map(([k, v]) => `<div class="kv-row"><span class="meta-k">${k}</span><strong style="max-width:68%;word-break:break-word;">${v}</strong></div>`).join("") +
        '</div><p class="muted-text" style="margin:10px 0 0;font-size:12px;">策略规则统一由版本化 YAML 管理；在桌面 Agent 说「调整参数并沿用」会自动生成新版本，不覆盖旧版。</p>';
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
  loadRun(state.runId, true);
})();
