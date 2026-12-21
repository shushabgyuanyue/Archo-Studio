const ArchoChart = (() => {
  const UP = "#dc2626";
  const DOWN = "#16a34a";
  const GRID = "#f1f3f5";
  const AXIS = "#64748b";
  const MA_COLORS = {
    ma5: "#eab308",
    ma10: "#3b82f6",
    ma20: "#c026d3",
    ma60: "#0d9488",
  };

  function calcSMA(bars, period, getter) {
    const out = new Array(bars.length).fill(null);
    let acc = 0;
    for (let i = 0; i < bars.length; i++) {
      const v = getter(bars[i]);
      acc += v;
      if (i >= period) acc -= getter(bars[i - period]);
      if (i + 1 >= period) out[i] = acc / period;
    }
    return out;
  }

  function drawRoundRect(ctx, x, y, w, h, r) {
    const rr = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
  }

  function drawBadge(ctx, text, x, y, bg, fg = "#ffffff") {
    ctx.save();
    ctx.font = '600 11px "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
    const tw = ctx.measureText(text).width;
    const bw = tw + 14;
    const bh = 19;
    drawRoundRect(ctx, x, y - bh / 2, bw, bh, 4);
    ctx.fillStyle = bg;
    ctx.fill();
    ctx.fillStyle = fg;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(text, x + 7, y + 0.5);
    ctx.restore();
    return { width: bw, height: bh };
  }

  function formatAmount(amt) {
    if (!amt || amt <= 0) return "--";
    if (amt >= 1e8) return (amt / 1e8).toFixed(2) + "亿";
    if (amt >= 1e4) return (amt / 1e4).toFixed(0) + "万";
    return amt.toFixed(0);
  }

  function draw(canvas, options) {
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);

    const bars = options.bars || [];
    const annotations = options.annotations || [];
    const highlightDate = options.highlightDate || null;
    const period = options.period || "daily";
    const ticks = options.ticks || [];

    if (period === "intraday" && ticks.length >= 2) {
      drawIntraday(ctx, rect.width, rect.height, ticks, options.highlightTime || null);
      return;
    }
    if (!bars.length) return;

    const pad = { top: 28, right: 62, bottom: 24, left: 12 };
    const plotW = rect.width - pad.left - pad.right;
    const totalH = rect.height - pad.top - pad.bottom;
    const priceH = Math.round(totalH * 0.72);
    const volHeaderH = 22;
    const volTop = pad.top + priceH + volHeaderH;
    const volH = Math.max(44, totalH - priceH - volHeaderH);

    const ma5 = calcSMA(bars, 5, (b) => b.close);
    const ma10 = calcSMA(bars, 10, (b) => b.close);
    const ma20 = calcSMA(bars, 20, (b) => b.close);
    const ma60 = calcSMA(bars, 60, (b) => b.close);

    const volVals = bars.map((b) => (b.amount && b.amount > 0 ? b.amount : b.volume || 0));
    const vMa5 = calcSMA(bars, 5, (b) => (b.amount && b.amount > 0 ? b.amount : b.volume || 0));
    const vMa10 = calcSMA(bars, 10, (b) => (b.amount && b.amount > 0 ? b.amount : b.volume || 0));

    let minP = Infinity;
    let maxP = -Infinity;
    let maxV = 0;
    bars.forEach((b, i) => {
      minP = Math.min(minP, b.low);
      maxP = Math.max(maxP, b.high);
      if (ma60[i] !== null) {
        minP = Math.min(minP, ma60[i]);
        maxP = Math.max(maxP, ma60[i]);
      }
      maxV = Math.max(maxV, volVals[i]);
    });
    for (const a of annotations) {
      if (typeof a.price === "number") {
        minP = Math.min(minP, a.price);
        maxP = Math.max(maxP, a.price);
      }
      if (typeof a.price_low === "number") minP = Math.min(minP, a.price_low);
      if (typeof a.price_high === "number") maxP = Math.max(maxP, a.price_high);
    }
    const span = Math.max(maxP - minP, 0.1);
    minP -= span * 0.08;
    maxP += span * 0.10;

    const xOf = (i) => pad.left + (plotW / bars.length) * (i + 0.5);
    const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * priceH;
    const step = plotW / bars.length;
    const candleW = Math.max(2.5, Math.min(10.5, step * 0.64));

    const lastIdx = bars.length - 1;
    ctx.save();
    ctx.font = '500 11px "Segoe UI", "PingFang SC", system-ui, sans-serif';
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    let lx = pad.left;
    ctx.fillStyle = "#64748b";
    ctx.fillText("均线", lx, 13);
    lx += 30;
    const maLegends = [
      ["MA5", ma5[lastIdx], MA_COLORS.ma5],
      ["MA10", ma10[lastIdx], MA_COLORS.ma10],
      ["MA20", ma20[lastIdx], MA_COLORS.ma20],
      ["MA60", ma60[lastIdx], MA_COLORS.ma60],
    ];
    for (const [k, v, c] of maLegends) {
      if (v === null || v === undefined) continue;
      const txt = `${k}:${v.toFixed(2)}`;
      ctx.fillStyle = c;
      ctx.fillText(txt, lx, 13);
      lx += ctx.measureText(txt).width + 12;
    }
    ctx.restore();

    ctx.strokeStyle = GRID;
    ctx.lineWidth = 1;
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.fillStyle = AXIS;
    ctx.textAlign = "left";
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (priceH * i) / 4;
      const pVal = maxP - ((maxP - minP) * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.left, Math.round(y) + 0.5);
      ctx.lineTo(pad.left + plotW, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(pVal.toFixed(2), pad.left + plotW + 6, y + 4);
    }

    for (const a of annotations) {
      if (a.type === "zone" && typeof a.price_low === "number" && typeof a.price_high === "number") {
        const x1 = typeof a.start_idx === "number" ? xOf(Math.max(0, a.start_idx)) - step * 0.5 : pad.left;
        const x2 = typeof a.end_idx === "number" ? xOf(Math.min(bars.length - 1, a.end_idx)) + step * 0.5 : pad.left + plotW;
        const yTop = yOf(a.price_high);
        const yBot = yOf(a.price_low);
        ctx.save();
        if (a.style === "resistance") {
          ctx.fillStyle = "rgba(220, 38, 38, 0.11)";
          ctx.strokeStyle = "rgba(220, 38, 38, 0.38)";
        } else {
          ctx.fillStyle = "rgba(20, 184, 166, 0.12)";
          ctx.strokeStyle = "rgba(13, 148, 136, 0.42)";
        }
        ctx.fillRect(x1, yTop, Math.max(8, x2 - x1), Math.max(6, yBot - yTop));
        ctx.lineWidth = 1;
        ctx.strokeRect(x1, yTop, Math.max(8, x2 - x1), Math.max(6, yBot - yTop));
        ctx.restore();
      }
      if (a.type === "box" && typeof a.start_idx === "number" && typeof a.end_idx === "number") {
        const x1 = xOf(Math.max(0, a.start_idx)) - step * 0.45;
        const x2 = xOf(Math.min(bars.length - 1, a.end_idx)) + step * 0.45;
        const yTop = yOf(a.price_high);
        const yBot = yOf(a.price_low);
        ctx.save();
        ctx.fillStyle = "rgba(99, 102, 241, 0.09)";
        ctx.strokeStyle = "rgba(99, 102, 241, 0.65)";
        ctx.lineWidth = 1.2;
        ctx.setLineDash([4, 3]);
        ctx.fillRect(x1, yTop, Math.max(10, x2 - x1), Math.max(10, yBot - yTop));
        ctx.strokeRect(x1, yTop, Math.max(10, x2 - x1), Math.max(10, yBot - yTop));
        ctx.setLineDash([]);
        if (a.label) {
          drawBadge(ctx, a.label, Math.max(pad.left + 4, x1 + 4), Math.min(pad.top + priceH - 12, yBot - 12), "#6366f1");
        }
        ctx.restore();
      }
    }

    if (highlightDate) {
      const hiIdx = bars.findIndex((b) => b.date === highlightDate);
      if (hiIdx >= 0) {
        const cx = xOf(hiIdx);
        ctx.save();
        ctx.fillStyle = "rgba(59, 130, 246, 0.08)";
        ctx.fillRect(cx - step * 0.55, pad.top, step * 1.1, priceH + volHeaderH + volH);
        ctx.strokeStyle = "rgba(59, 130, 246, 0.5)";
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(cx, pad.top);
        ctx.lineTo(cx, volTop + volH);
        ctx.stroke();
        ctx.restore();
      }
    }

    bars.forEach((b, idx) => {
      const cx = xOf(idx);
      const isUp = b.close >= b.open;
      const color = isUp ? UP : DOWN;
      const yOpen = yOf(b.open);
      const yClose = yOf(b.close);
      const yHigh = yOf(b.high);
      const yLow = yOf(b.low);

      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, yHigh);
      ctx.lineTo(Math.round(cx) + 0.5, yLow);
      ctx.stroke();

      const bodyTop = Math.min(yOpen, yClose);
      const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
      const bx = Math.round(cx - candleW / 2) + 0.5;
      const bw = Math.max(2, Math.round(candleW));
      if (isUp) {
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(bx, bodyTop, bw, bodyH);
        ctx.strokeStyle = UP;
        ctx.lineWidth = 1.1;
        ctx.strokeRect(bx, bodyTop, bw, bodyH);
      } else {
        ctx.fillStyle = DOWN;
        ctx.fillRect(bx, bodyTop, bw, bodyH);
      }
    });

    const drawMA = (arr, color, lw = 1.25) => {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = lw;
      ctx.beginPath();
      let started = false;
      arr.forEach((v, i) => {
        if (v === null) return;
        const x = xOf(i);
        const y = yOf(v);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
      ctx.restore();
    };
    drawMA(ma60, MA_COLORS.ma60, 1.35);
    drawMA(ma20, MA_COLORS.ma20, 1.25);
    drawMA(ma10, MA_COLORS.ma10, 1.2);
    drawMA(ma5, MA_COLORS.ma5, 1.2);

    for (const a of annotations) {
      if (a.type !== "trendline") continue;
      const i1 = Math.max(0, Math.min(bars.length - 1, a.start_idx));
      const i2 = Math.max(0, Math.min(bars.length - 1, a.end_idx));
      if (i2 <= i1) continue;
      const x1 = xOf(i1);
      const y1 = yOf(a.start_price);
      const x2 = xOf(i2);
      const y2 = yOf(a.end_price);
      const extIdx = typeof a.extend_to === "number" ? Math.min(bars.length - 1, a.extend_to) : i2;
      const slope = (a.end_price - a.start_price) / (i2 - i1);
      const xExt = xOf(extIdx);
      const yExt = yOf(a.start_price + slope * (extIdx - i1));

      const color = a.style === "downtrend" ? "#ea580c" : "#0e7490";
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(xExt, Math.max(pad.top + 4, Math.min(pad.top + priceH - 4, yExt)));
      ctx.stroke();

      for (const [dx, dy] of [[x1, y1], [x2, y2]]) {
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(dx, dy, 3.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      if (a.label) {
        const mx = a.style === "downtrend" ? Math.min(pad.left + plotW - 130, x2 - 20) : Math.max(pad.left + 8, (x1 + x2) / 2 - 40);
        const my = a.style === "downtrend" ? Math.max(pad.top + 14, (y1 + y2) / 2 - 14) : Math.min(pad.top + priceH - 14, (y1 + y2) / 2 + 16);
        drawBadge(ctx, a.label, mx, my, color);
      }
      ctx.restore();
    }

    const hlines = annotations
      .filter((a) => a.type === "hline" && typeof a.price === "number")
      .map((a) => ({ ...a, rawY: yOf(a.price) }))
      .sort((a, b) => a.rawY - b.rawY);

    let lastBadgeY = -999;
    for (const a of hlines) {
      const y = Math.round(a.rawY) + 0.5;
      let stroke = "#64748b";
      let badgeBg = "#475569";
      if (a.style === "resistance" || a.style === "breakout") {
        stroke = "rgba(220, 38, 38, 0.72)";
        badgeBg = "#dc2626";
      } else if (a.style === "sell1") {
        stroke = "rgba(234, 88, 12, 0.72)";
        badgeBg = "#ea580c";
      } else if (a.style === "support") {
        stroke = "rgba(13, 148, 136, 0.78)";
        badgeBg = "#0f766e";
      } else if (a.style === "defense") {
        stroke = "rgba(71, 85, 105, 0.65)";
        badgeBg = "#475569";
      }

      ctx.save();
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 1.2;
      ctx.setLineDash([5, 3]);
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(pad.left + plotW, y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();

      if (a.label) {
        let badgeY = y - 11;
        if (badgeY < pad.top + 11) badgeY = y + 12;
        if (badgeY - lastBadgeY < 22) badgeY = lastBadgeY + 22;
        if (badgeY > pad.top + priceH - 11) badgeY = pad.top + priceH - 11;
        lastBadgeY = badgeY;
        drawBadge(ctx, a.label, pad.left + 8, badgeY, badgeBg);
      }
    }

    for (const a of annotations) {
      if (a.type !== "marker" || !a.date) continue;
      const idx = bars.findIndex((b) => b.date === a.date);
      if (idx < 0) continue;
      const cx = xOf(idx);
      if (a.style === "signal") {
        const y = Math.min(pad.top + priceH - 14, yOf(bars[idx].low) + 16);
        drawBadge(ctx, "▲ " + (a.label || "信号"), Math.max(pad.left + 4, cx - 28), y, "#2563eb");
      } else {
        const y = Math.max(pad.top + 14, yOf(bars[idx].high) - 14);
        drawBadge(ctx, a.label || "涨停", Math.max(pad.left + 4, cx - 18), y, "#dc2626");
      }
    }

    ctx.strokeStyle = "#e2e8f0";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.left, pad.top + priceH + 3.5);
    ctx.lineTo(pad.left + plotW, pad.top + priceH + 3.5);
    ctx.stroke();

    ctx.save();
    ctx.font = '500 11px "Segoe UI", "PingFang SC", system-ui, sans-serif';
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    const vhY = pad.top + priceH + 14;
    ctx.fillStyle = "#475569";
    const lastAmtTxt = `成交额 ${formatAmount(volVals[lastIdx])}`;
    ctx.fillText(lastAmtTxt, pad.left, vhY);
    let vx = pad.left + ctx.measureText(lastAmtTxt).width + 12;
    if (vMa5[lastIdx]) {
      const t5 = `MA5:${formatAmount(vMa5[lastIdx])}`;
      ctx.fillStyle = MA_COLORS.ma5;
      ctx.fillText(t5, vx, vhY);
      vx += ctx.measureText(t5).width + 10;
    }
    if (vMa10[lastIdx]) {
      const t10 = `MA10:${formatAmount(vMa10[lastIdx])}`;
      ctx.fillStyle = MA_COLORS.ma10;
      ctx.fillText(t10, vx, vhY);
    }
    ctx.restore();

    bars.forEach((b, idx) => {
      const cx = xOf(idx);
      const isUp = b.close >= b.open;
      const vh = maxV > 0 ? (volVals[idx] / maxV) * volH : 0;
      const bx = Math.round(cx - candleW / 2) + 0.5;
      const bw = Math.max(2, Math.round(candleW));
      const by = volTop + volH - vh;
      if (isUp) {
        ctx.fillStyle = "rgba(220, 38, 38, 0.22)";
        ctx.fillRect(bx, by, bw, Math.max(1, vh));
        ctx.strokeStyle = "rgba(220, 38, 38, 0.72)";
        ctx.lineWidth = 0.9;
        ctx.strokeRect(bx, by, bw, Math.max(1, vh));
      } else {
        ctx.fillStyle = "rgba(22, 163, 74, 0.65)";
        ctx.fillRect(bx, by, bw, Math.max(1, vh));
      }
    });

    const drawVolMA = (arr, color) => {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      let started = false;
      arr.forEach((v, i) => {
        if (v === null || maxV <= 0) return;
        const x = xOf(i);
        const y = volTop + volH - (v / maxV) * volH;
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    };
    drawVolMA(vMa5, MA_COLORS.ma5);
    drawVolMA(vMa10, MA_COLORS.ma10);

    for (const a of annotations) {
      if (a.type === "vol_arrow") {
        const i1 = Math.max(0, Math.min(bars.length - 1, a.start_idx));
        const i2 = Math.max(0, Math.min(bars.length - 1, a.end_idx));
        const x1 = xOf(i1);
        const y1 = volTop + 10;
        const x2 = xOf(i2);
        const y2 = volTop + volH - 12;
        ctx.save();
        ctx.strokeStyle = "#2563eb";
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        const ang = Math.atan2(y2 - y1, x2 - x1);
        ctx.beginPath();
        ctx.moveTo(x2, y2);
        ctx.lineTo(x2 - 7 * Math.cos(ang - 0.5), y2 - 7 * Math.sin(ang - 0.5));
        ctx.lineTo(x2 - 7 * Math.cos(ang + 0.5), y2 - 7 * Math.sin(ang + 0.5));
        ctx.closePath();
        ctx.fillStyle = "#2563eb";
        ctx.fill();
        if (a.label) {
          drawBadge(ctx, a.label, Math.max(pad.left + 180, Math.min(pad.left + plotW - 185, x1 - 40)), volTop - 8, "#2563eb");
        }
        ctx.restore();
      }
      if (a.type === "vol_box") {
        const i1 = Math.max(0, Math.min(bars.length - 1, a.start_idx));
        const i2 = Math.max(0, Math.min(bars.length - 1, a.end_idx));
        const x1 = xOf(i1) - step * 0.5;
        const x2 = xOf(i2) + step * 0.5;
        ctx.save();
        ctx.fillStyle = "rgba(220, 38, 38, 0.10)";
        ctx.strokeStyle = "#dc2626";
        ctx.lineWidth = 1.2;
        ctx.fillRect(x1, volTop, Math.max(10, x2 - x1), volH);
        ctx.strokeRect(x1, volTop, Math.max(10, x2 - x1), volH);
        if (a.label) {
          drawBadge(ctx, a.label, Math.max(pad.left + 180, Math.min(pad.left + plotW - 150, x1 - 60)), volTop - 8, "#dc2626");
        }
        ctx.restore();
      }
    }

    ctx.fillStyle = AXIS;
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.textAlign = "center";
    const tickIdxs = [0, Math.floor(bars.length / 3), Math.floor((bars.length * 2) / 3), bars.length - 1];
    for (const i of [...new Set(tickIdxs)]) {
      const cx = xOf(i);
      ctx.fillText(bars[i].date.slice(2), Math.min(Math.max(cx, pad.left + 26), pad.left + plotW - 26), rect.height - 6);
    }

    canvas._archoBars = bars;
    canvas._archoPad = pad;
    canvas._archoStep = step;
  }

  function drawIntraday(ctx, width, height, ticks, highlightTime) {
    const pad = { top: 22, right: 62, bottom: 26, left: 14 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    let minP = Infinity;
    let maxP = -Infinity;
    for (const t of ticks) {
      minP = Math.min(minP, t.price, t.vwap || t.price);
      maxP = Math.max(maxP, t.price, t.vwap || t.price);
    }
    const span = Math.max(maxP - minP, 0.2);
    minP -= span * 0.15;
    maxP += span * 0.15;

    const xOf = (i) => pad.left + (i / Math.max(ticks.length - 1, 1)) * plotW;
    const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * plotH;

    ctx.strokeStyle = GRID;
    ctx.lineWidth = 1;
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.fillStyle = AXIS;
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (plotH * i) / 4;
      const pVal = maxP - ((maxP - minP) * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.left, Math.round(y) + 0.5);
      ctx.lineTo(pad.left + plotW, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(pVal.toFixed(2), pad.left + plotW + 6, y + 4);
    }

    ctx.strokeStyle = "#eab308";
    ctx.lineWidth = 1.3;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ticks.forEach((t, i) => {
      const x = xOf(i);
      const y = yOf(t.vwap || t.price);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.strokeStyle = "#0f172a";
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ticks.forEach((t, i) => {
      const x = xOf(i);
      const y = yOf(t.price);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ticks.forEach((t, i) => {
      const x = xOf(i);
      const y = yOf(t.price);
      const isHi = highlightTime && t.time === highlightTime;
      ctx.fillStyle = isHi ? "#2563eb" : "#0f172a";
      ctx.beginPath();
      ctx.arc(x, y, isHi ? 5 : 3, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = AXIS;
      ctx.textAlign = "center";
      ctx.fillText(t.time.slice(0, 5), x, height - 7);
    });
  }

  return { draw };
})();
