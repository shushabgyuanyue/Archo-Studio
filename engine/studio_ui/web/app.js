(() => {
  let SNAP = null;
  let currentView = "project";
  let selectedSymbol = null;

  const fmtPct = (v) => (v === null || v === undefined ? "--" : `${v >= 0 ? "+" : ""}${Number(v).toFixed(2)}%`);
  const pctCls = (v) => (v === null || v === undefined ? "" : v >= 0 ? "pos" : "neg");

  async function loadSnapshot() {
    if (window.__ARCHO_SNAPSHOT__) {
      SNAP = window.__ARCHO_SNAPSHOT__;
    } else {
      const resp = await fetch("/api/agent-studio");
      SNAP = await resp.json();
    }
    if (!selectedSymbol) {
      const tickets = SNAP.rehearsals || [];
      selectedSymbol = (tickets[0] && tickets[0].symbol) || Object.keys(SNAP.charts || {})[0] || null;
    }
    renderAll();
  }

  async function updateState(patch) {
    if (window.__ARCHO_SNAPSHOT__) {
      if (patch.market_mood) SNAP.state.market_mood = patch.market_mood;
      if (patch.active_strategy) SNAP.state.active_strategy = patch.active_strategy;
      if (patch.active_preset) SNAP.state.active_preset = patch.active_preset;
      renderAll();
      return;
    }
    await fetch("/api/studio-state", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    await loadSnapshot();
  }

  function renderMoodBar() {
    const mood = SNAP.state.market_mood;
    document.querySelectorAll(".mood-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mood === mood);
    });
  }

  function renderProjectRail() {
    const rows = SNAP.core_comparison.rows || [];
    const activeSid = SNAP.state.active_strategy;
    const recSid = SNAP.core_comparison.recommended;
    document.getElementById("coreCount").textContent = `${rows.length} 个`;
    document.getElementById("moodAdvice").textContent = SNAP.core_comparison.reason || "";

    const container = document.getElementById("projectList");
    container.innerHTML = rows
      .map((r) => {
        const isAct = r.strategy_id === activeSid;
        const isRec = r.strategy_id === recSid;
        return `
          <div class="proj-card ${isAct ? "active" : ""}" data-sid="${r.strategy_id}">
            <div class="proj-top">
              <span class="proj-name">${r.display_name}</span>
              ${isRec ? '<span class="proj-badge">当前最优</span>' : ""}
            </div>
            <div class="proj-metrics">
              <div class="pm-item"><span class="pm-k">T+1冲高</span><span class="pm-v ${pctCls(r.t1_prem_avg)}">${fmtPct(r.t1_prem_avg)}</span></div>
              <div class="pm-item"><span class="pm-k">T+3胜率</span><span class="pm-v">${r.t3_win_rate}%</span></div>
              <div class="pm-item"><span class="pm-k">T+3均收益</span><span class="pm-v ${pctCls(r.t3_avg_ret)}">${fmtPct(r.t3_avg_ret)}</span></div>
            </div>
          </div>`;
      })
      .join("");

    container.querySelectorAll(".proj-card").forEach((el) => {
      el.addEventListener("click", () => {
        const sid = el.dataset.sid;
        const row = rows.find((x) => x.strategy_id === sid);
        const firstTicket = (SNAP.rehearsals || []).find((t) => t.strategy_id === sid);
        if (firstTicket && SNAP.charts[firstTicket.symbol]) {
          selectedSymbol = firstTicket.symbol;
        } else if (row && row.samples && row.samples[0] && SNAP.charts[row.samples[0].sym]) {
          selectedSymbol = row.samples[0].sym;
        }
        updateState({ active_strategy: sid, note: "工作台切换策略工程" });
      });
    });
  }

  function renderProjectBar() {
    const activeSid = SNAP.state.active_strategy;
    const activePreset = SNAP.state.active_preset || "balanced";
    const row = (SNAP.core_comparison.rows || []).find((r) => r.strategy_id === activeSid) || {};
    document.getElementById("activeProjectTitle").textContent = row.display_name || activeSid;
    document.getElementById("activeProjectPath").textContent = `strategies/${activeSid}/strategy.md`;

    const presetData = (SNAP.all_presets && SNAP.all_presets[activeSid]) || { presets: [] };
    const strip = document.getElementById("presetStrip");
    strip.innerHTML = (presetData.presets || [])
      .map((p) => {
        const isAct = p.preset === activePreset;
        return `
          <button class="preset-pill ${isAct ? "active" : ""}" data-preset="${p.preset}">
            <span>${p.preset_label}</span>
            <span class="preset-stat">胜率 ${p.t3_win_rate}% · ${fmtPct(p.t3_avg_ret)}</span>
          </button>`;
      })
      .join("");

    strip.querySelectorAll(".preset-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        updateState({ active_preset: btn.dataset.preset, note: "切换预设微调档位" });
      });
    });
  }

  function renderChartAndLevels() {
    const chartObj = (SNAP.charts || {})[selectedSymbol] || Object.values(SNAP.charts || {})[0];
    if (!chartObj) return;
    selectedSymbol = chartObj.symbol;

    const bars = chartObj.bars || [];
    const last = bars[bars.length - 1] || {};
    const prev = bars[bars.length - 2] || last;
    const pct = last.pct_chg !== undefined ? last.pct_chg : prev.close ? ((last.close / prev.close - 1) * 100) : 0;

    document.getElementById("chartStockName").textContent = chartObj.name;
    document.getElementById("chartStockCode").textContent = chartObj.symbol;
    document.getElementById("chartStockPrice").textContent = Number(last.close || 0).toFixed(2);
    const pctEl = document.getElementById("chartStockPct");
    pctEl.textContent = fmtPct(pct);
    pctEl.className = `stock-pct ${pctCls(pct)}`;

    const canvas = document.getElementById("mainChart");
    ArchoChart.draw(canvas, {
      bars,
      annotations: chartObj.annotations || [],
      period: "daily",
    });

    const ticket = (SNAP.rehearsals || []).find((t) => t.symbol === chartObj.symbol);
    const sum = chartObj.summary || {};
    const resVal = ticket ? `${ticket.target_1}${ticket.target_2 ? " / " + ticket.target_2 : ""}` : (sum.strong_resistance || "--");
    const entryVal = ticket ? ticket.entry_zone : (sum.short_resistance ? `箱体 ${sum.short_resistance}` : "--");
    const supVal = ticket ? `${ticket.stop_loss}` : (sum.support_1 || "--");

    document.getElementById("levelCards").innerHTML = `
      <div class="level-box res">
        <div class="level-k">强压力 / 兑现目标</div>
        <div class="level-v pos">${resVal}</div>
        <div class="level-sub">${ticket ? "T+1~T+3 预演目标位" : "前高与压力带"}</div>
      </div>
      <div class="level-box entry">
        <div class="level-k">计划介入区 / 触发位</div>
        <div class="level-v">${entryVal}</div>
        <div class="level-sub">${ticket ? ticket.trigger_cond : "关注量价配合确认"}</div>
      </div>
      <div class="level-box sup">
        <div class="level-k">防守止损底线</div>
        <div class="level-v neg">${supVal}</div>
        <div class="level-sub">有效跌破即判定预演失效</div>
      </div>
    `;
  }

  function renderTicketsAndSamples() {
    const tickets = SNAP.rehearsals || [];
    const list = document.getElementById("ticketList");
    list.innerHTML = tickets
      .map((t) => {
        const isAct = t.symbol === selectedSymbol;
        const stText =
          t.t1_prem !== null && t.t1_prem !== undefined
            ? `T+1 ${fmtPct(t.t1_prem)}`
            : "待收盘判卷";
        return `
          <div class="ticket-card ${isAct ? "active" : ""}" data-sym="${t.symbol}">
            <div class="ticket-top">
              <span class="ticket-stock">${t.name} <span style="color:var(--muted);font-weight:500">${t.symbol}</span></span>
              <span class="ticket-status ${t.t1_prem > 0 ? "pos" : ""}">${stText}</span>
            </div>
            <div class="ticket-levels">
              <span>介入 ${t.entry_zone}</span>
              <span class="neg">止损 ${t.stop_loss}</span>
              <span class="pos">目标 ${t.target_1}</span>
            </div>
            <div class="ticket-thesis">${t.thesis}</div>
          </div>`;
      })
      .join("");

    list.querySelectorAll(".ticket-card").forEach((el) => {
      el.addEventListener("click", () => {
        selectedSymbol = el.dataset.sym;
        renderChartAndLevels();
        renderTicketsAndSamples();
      });
    });

    const activeRow = (SNAP.core_comparison.rows || []).find((r) => r.strategy_id === SNAP.state.active_strategy);
    document.getElementById("sampleWindow").textContent = (activeRow && activeRow.window) || "--";
    const sList = document.getElementById("sampleList");
    sList.innerHTML = ((activeRow && activeRow.samples) || [])
      .map((s) => {
        const hasChart = Boolean((SNAP.charts || {})[s.sym]);
        return `
          <div class="sample-row ${s.sym === selectedSymbol ? "active" : ""}" data-sym="${s.sym}" style="${hasChart ? "" : "opacity:0.65;cursor:default"}">
            <span><strong>${s.name}</strong> ${s.sym} · ${s.date.slice(5)}</span>
            <span class="${pctCls(s.t3_ret ?? s.t1_prem)}" style="font-weight:700">
              ${s.t3_ret !== null ? "T+3 " + fmtPct(s.t3_ret) : "T+1 " + fmtPct(s.t1_prem)}
            </span>
          </div>`;
      })
      .join("");

    sList.querySelectorAll(".sample-row").forEach((el) => {
      el.addEventListener("click", () => {
        if ((SNAP.charts || {})[el.dataset.sym]) {
          selectedSymbol = el.dataset.sym;
          renderChartAndLevels();
          renderTicketsAndSamples();
        }
      });
    });
  }

  function renderArena() {
    const cmp = SNAP.core_comparison;
    document.getElementById("arenaRecBadge").textContent = cmp.reason || "";
    const tbody = document.querySelector("#coreCmpTable tbody");
    tbody.innerHTML = (cmp.rows || [])
      .map((r) => {
        const isAct = r.strategy_id === SNAP.state.active_strategy;
        return `
          <tr class="${isAct ? "active-row" : ""}">
            <td><strong>${r.display_name}</strong></td>
            <td>${r.preset_label}</td>
            <td>${r.signals}</td>
            <td class="${pctCls(r.t1_prem_avg)}" style="font-weight:700">${fmtPct(r.t1_prem_avg)}</td>
            <td>${r.t1_over_1pct}%</td>
            <td style="font-weight:700">${r.t3_win_rate}%</td>
            <td class="${pctCls(r.t3_avg_ret)}" style="font-weight:700">${fmtPct(r.t3_avg_ret)}</td>
            <td>${r.t3_pl_ratio}</td>
            <td>${r.sl_hit_rate}%</td>
            <td>
              <button class="btn-mini ${isAct ? "primary" : ""}" data-switch-sid="${r.strategy_id}">
                ${isAct ? "当前激活" : "切换使用"}
              </button>
            </td>
          </tr>`;
      })
      .join("");

    tbody.querySelectorAll("[data-switch-sid]").forEach((btn) => {
      btn.addEventListener("click", () => {
        updateState({ active_strategy: btn.dataset.switchSid, note: "对比页切换策略工程" });
      });
    });

    const activeSid = SNAP.state.active_strategy;
    const pCmp = (SNAP.all_presets || {})[activeSid] || { presets: [] };
    document.getElementById("presetArenaTitle").textContent = `当前策略工程（${activeSid}）· 3 档预设微调对比`;
    document.getElementById("presetAdviceBadge").textContent = pCmp.advice || "";

    const cards = document.getElementById("presetArenaCards");
    cards.innerHTML = (pCmp.presets || [])
      .map((p) => {
        const isRec = p.preset === pCmp.recommended_preset;
        const isAct = p.preset === SNAP.state.active_preset;
        return `
          <div class="pcard ${isRec ? "rec" : ""}">
            <div class="pcard-head">
              <span>${p.preset_label}（${p.preset}）</span>
              <button class="btn-mini ${isAct ? "primary" : ""}" data-switch-preset="${p.preset}">
                ${isAct ? "当前生效" : "应用此档"}
              </button>
            </div>
            <div class="pcard-grid">
              <div class="pcard-kv"><div class="k">T+1 冲高均值</div><div class="v ${pctCls(p.t1_prem_avg)}">${fmtPct(p.t1_prem_avg)}</div></div>
              <div class="pcard-kv"><div class="k">T+3 胜率</div><div class="v">${p.t3_win_rate}%</div></div>
              <div class="pcard-kv"><div class="k">T+3 均收益</div><div class="v ${pctCls(p.t3_avg_ret)}">${fmtPct(p.t3_avg_ret)}</div></div>
              <div class="pcard-kv"><div class="k">信号数 / 止损率</div><div class="v">${p.signals} 次 · ${p.sl_hit_rate}%</div></div>
            </div>
          </div>`;
      })
      .join("");

    cards.querySelectorAll("[data-switch-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        updateState({ active_preset: btn.dataset.switchPreset, note: "对比页切换预设微调档" });
      });
    });
  }

  function renderAll() {
    renderMoodBar();
    renderProjectRail();
    renderProjectBar();
    renderChartAndLevels();
    renderTicketsAndSamples();
    renderArena();
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentView = btn.dataset.view;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.getElementById("viewProject").classList.toggle("hidden", currentView !== "project");
      document.getElementById("viewArena").classList.toggle("hidden", currentView !== "arena");
      if (currentView === "project") renderChartAndLevels();
    });
  });

  document.querySelectorAll(".mood-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      updateState({ market_mood: btn.dataset.mood, note: "切换短线市场情绪" });
    });
  });

  window.addEventListener("resize", () => {
    if (currentView === "project" && SNAP) renderChartAndLevels();
  });

  loadSnapshot();
})();
