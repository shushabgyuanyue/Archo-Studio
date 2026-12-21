/* Archo Studio Canvas — 零依赖纯原生日K / 5分钟K线画布
 * 支持 MA5/10/20/60/120、成交额/量副图、5 类标准画线原语（zone / box / hline / range_arrow / vol_box）
 * 以及双遍渲染胶囊标签自动防重叠避让。
 */
const ArchoChart = (() => {
  const UP = "#dc2626";
  const DOWN = "#16a34a";
  const GRID = "#f1f2f5";
  const AXIS = "#6e6e73";

  const TONES = {
    danger: { stroke: "#d63031", fill: "rgba(214,48,49,0.13)", bg: "#d63031" },
    warn:   { stroke: "#e18412", fill: "rgba(245,158,11,0.12)", bg: "#e18412" },
    teal:   { stroke: "#0d808a", fill: "rgba(13,128,138,0.12)", bg: "#0d808a" },
    purple: { stroke: "#6c48d4", fill: "rgba(108,72,212,0.11)", bg: "#6c48d4" },
    muted:  { stroke: "#4b5563", fill: "rgba(75,85,99,0.10)",  bg: "#4b5563" },
    breakout: { stroke: "#d63031", fill: "rgba(214,48,49,0.12)", bg: "#d63031" },
    support:  { stroke: "#0d808a", fill: "rgba(13,128,138,0.12)", bg: "#0d808a" },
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

  function formatAmt(v) {
    if (!v || v <= 0) return "--";
    if (v >= 1e8) return (v / 1e8).toFixed(1) + "亿";
    if (v >= 1e4) return (v / 1e4).toFixed(0) + "万";
    return v.toFixed(0);
  }

  function drawRoundRect(ctx, x, y, w, h, r) {
    if (typeof ctx.roundRect === "function") {
      ctx.beginPath();
      ctx.roundRect(x, y, w, h, r);
      return;
    }
    const rr = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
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

    const period = options.period || "daily";
    if (period === "5m") {
      draw5m(ctx, rect.width, rect.height, options.bars5m || [], options.vwapProxy || null);
      return;
    }

    const bars = options.bars || [];
    const allBars = options.allBars && options.allBars.length >= bars.length ? options.allBars : bars;
    const offset = allBars.length - bars.length;
    const annotations = options.annotations || [];
    if (!bars.length) return;

    const W = rect.width;
    const H = rect.height;
    const pad = { top: 22, right: 16, bottom: 24, left: 58 };
    const plotW = Math.max(100, W - pad.left - pad.right);
    const totalH = Math.max(140, H - pad.top - pad.bottom);
    const priceH = Math.round(totalH * 0.70);
    const volTop = pad.top + priceH + 26;
    const volH = Math.max(40, H - volTop - pad.bottom);

    let minP = Infinity;
    let maxP = -Infinity;
    let maxAmt = 0;
    for (const b of bars) {
      minP = Math.min(minP, b.low);
      maxP = Math.max(maxP, b.high);
      maxAmt = Math.max(maxAmt, b.amount || b.volume || 0);
    }
    for (const a of annotations) {
      for (const k of ["price", "price_low", "price_high", "price_from", "price_to"]) {
        if (typeof a[k] === "number" && Number.isFinite(a[k])) {
          minP = Math.min(minP, a[k]);
          maxP = Math.max(maxP, a[k]);
        }
      }
    }
    const span = Math.max(maxP - minP, 0.2);
    minP -= span * 0.08;
    maxP += span * 0.1;

    const step = plotW / bars.length;
    const xOf = (i) => pad.left + step * (i + 0.5);
    const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * priceH;
    const idxOfDate = (d) => {
      if (!d) return bars.length - 1;
      const idx = bars.findIndex((b) => b.date >= d);
      return idx >= 0 ? idx : bars.length - 1;
    };

    // 弱网格与纵轴价格
    ctx.strokeStyle = GRID;
    ctx.lineWidth = 1;
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.fillStyle = AXIS;
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (priceH * i) / 4;
      const val = maxP - ((maxP - minP) * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.left, Math.round(y) + 0.5);
      ctx.lineTo(pad.left + plotW, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(val.toFixed(2), pad.left - 7, y + 4);
    }

    // 成交额副图分隔线
    ctx.strokeStyle = "#e6e8ec";
    ctx.beginPath();
    ctx.moveTo(pad.left, volTop - 10.5);
    ctx.lineTo(pad.left + plotW, volTop - 10.5);
    ctx.stroke();
    ctx.textAlign = "left";
    ctx.fillText("成交额", pad.left, volTop - 14);
    ctx.textAlign = "right";
    ctx.fillText(formatAmt(maxAmt), pad.left - 7, volTop + 10);

    // Pass 1A: 底层 zone / box（置于 K 线下方）
    const pendingPills = [];
    for (const a of annotations) {
      const tone = TONES[a.tone || a.style || "muted"] || TONES.muted;
      if (a.type === "zone" && typeof a.price_high === "number" && typeof a.price_low === "number") {
        const x0 = xOf(idxOfDate(a.start_date)) - step * 0.4;
        const x1 = xOf(idxOfDate(a.end_date)) + step * 0.4;
        const y0 = yOf(a.price_high);
        const y1 = yOf(a.price_low);
        ctx.fillStyle = tone.fill;
        ctx.fillRect(x0, y0, Math.max(6, x1 - x0), Math.max(4, y1 - y0));
        ctx.strokeStyle = tone.stroke;
        ctx.lineWidth = 1.3;
        ctx.strokeRect(x0, y0, Math.max(6, x1 - x0), Math.max(4, y1 - y0));
        if (a.guide_full) {
          ctx.save();
          ctx.setLineDash([5, 4]);
          ctx.beginPath();
          ctx.moveTo(pad.left, y0);
          ctx.lineTo(x0, y0);
          ctx.stroke();
          ctx.restore();
        }
        if (a.label) {
          pendingPills.push({ text: a.label, x: pad.left + plotW * (a.label_x_ratio ?? 0.06), y: y0 - 11, bg: tone.bg });
        }
      } else if (a.type === "box" && typeof a.price_high === "number" && typeof a.price_low === "number") {
        const x0 = xOf(idxOfDate(a.start_date)) - step * 0.4;
        const x1 = xOf(idxOfDate(a.end_date)) + step * 0.4;
        const y0 = yOf(a.price_high);
        const y1 = yOf(a.price_low);
        ctx.fillStyle = tone.fill;
        ctx.fillRect(x0, y0, Math.max(6, x1 - x0), Math.max(4, y1 - y0));
        ctx.save();
        ctx.strokeStyle = tone.stroke;
        ctx.lineWidth = 1.4;
        if (a.dashed) ctx.setLineDash([5, 4]);
        ctx.strokeRect(x0, y0, Math.max(6, x1 - x0), Math.max(4, y1 - y0));
        ctx.restore();
        if (a.label) {
          const py = typeof a.label_price === "number" ? yOf(a.label_price) : y0 - 11;
          pendingPills.push({ text: a.label, x: pad.left + plotW * (a.label_x_ratio ?? 0.4), y: py, bg: tone.bg });
        }
      }
    }

    // K 线与成交额柱
    const cw = Math.max(2.5, Math.min(9, step * 0.64));
    bars.forEach((b, i) => {
      const cx = xOf(i);
      const up = b.close >= b.open;
      const col = up ? UP : DOWN;
      ctx.strokeStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(cx, yOf(b.high));
      ctx.lineTo(cx, yOf(b.low));
      ctx.stroke();

      const yO = yOf(b.open);
      const yC = yOf(b.close);
      const bh = Math.max(1.5, Math.abs(yC - yO));
      if (up) {
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(cx - cw / 2, Math.min(yO, yC), cw, bh);
        ctx.strokeRect(cx - cw / 2, Math.min(yO, yC), cw, bh);
      } else {
        ctx.fillStyle = col;
        ctx.fillRect(cx - cw / 2, Math.min(yO, yC), cw, bh);
      }

      const amtVal = b.amount || b.volume || 0;
      const ah = maxAmt > 0 ? (amtVal / maxAmt) * volH : 0;
      ctx.fillStyle = up ? "rgba(220,38,38,0.42)" : "rgba(22,163,74,0.50)";
      ctx.fillRect(cx - cw / 2, volTop + volH - ah, cw, Math.max(1, ah));
    });

    // MA5 / MA10 / MA20 / MA60 / MA120 (computed on full 250-bar history so MA120 is continuous from left edge)
    const maSpecs = [
      [5, "#d97706", 1.1],
      [10, "#2563eb", 1.1],
      [20, "#c026d3", 1.1],
      [60, "#0d9488", 1.4],
      [120, "#dc2626", 1.4],
    ];
    for (const [n, col, lw] of maSpecs) {
      const fullSeries = calcSMA(allBars, n, (b) => b.close);
      const series = fullSeries.slice(offset);
      ctx.strokeStyle = col;
      ctx.lineWidth = lw;
      ctx.beginPath();
      let started = false;
      series.forEach((v, i) => {
        if (v === null) return;
        const x = xOf(i);
        const y = yOf(v);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }

    // 成交额 MA5 / MA10
    for (const [n, col] of [[5, "#d97706"], [10, "#2563eb"]]) {
      const s = calcSMA(bars, n, (b) => b.amount || b.volume || 0);
      ctx.strokeStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath();
      let started = false;
      s.forEach((v, i) => {
        if (v === null || maxAmt <= 0) return;
        const x = xOf(i);
        const y = volTop + volH - (v / maxAmt) * volH;
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }

    // Pass 1B: hline / range_arrow / vol_box / marker
    for (const a of annotations) {
      const tone = TONES[a.tone || a.style || "muted"] || TONES.muted;
      if (a.type === "hline" && typeof a.price === "number") {
        const x0 = a.start_date ? xOf(idxOfDate(a.start_date)) : pad.left;
        const y = yOf(a.price);
        ctx.save();
        ctx.strokeStyle = tone.stroke;
        ctx.lineWidth = 1.3;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(x0, y);
        ctx.lineTo(pad.left + plotW, y);
        ctx.stroke();
        ctx.restore();
        if (a.label) {
          const py = a.label_pos === "below" ? y + 13 : y - 11;
          pendingPills.push({ text: a.label, x: pad.left + plotW * (a.label_x_ratio ?? 0.52), y: py, bg: tone.bg });
        }
      } else if (a.type === "range_arrow" && typeof a.price_from === "number" && typeof a.price_to === "number") {
        const x = xOf(idxOfDate(a.date));
        const yTop = yOf(a.price_to);
        const yBot = yOf(a.price_from);
        ctx.strokeStyle = tone.stroke;
        ctx.fillStyle = tone.stroke;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(x, yTop);
        ctx.lineTo(x, yBot);
        ctx.stroke();
        ctx.beginPath(); ctx.moveTo(x, yTop); ctx.lineTo(x - 4, yTop + 7); ctx.lineTo(x + 4, yTop + 7); ctx.closePath(); ctx.fill();
        ctx.beginPath(); ctx.moveTo(x, yBot); ctx.lineTo(x - 4, yBot - 7); ctx.lineTo(x + 4, yBot - 7); ctx.closePath(); ctx.fill();
        if (a.label) {
          pendingPills.push({ text: a.label, x: pad.left + plotW * (a.label_x_ratio ?? 0.08), y: (yTop + yBot) / 2, bg: tone.bg });
        }
      } else if (a.type === "vol_box") {
        const x0 = xOf(idxOfDate(a.start_date)) - step * 0.45;
        const x1 = xOf(idxOfDate(a.end_date)) + step * 0.45;
        ctx.fillStyle = tone.fill;
        ctx.fillRect(x0, volTop, Math.max(6, x1 - x0), volH);
        ctx.strokeStyle = tone.stroke;
        ctx.lineWidth = 1.4;
        ctx.strokeRect(x0, volTop, Math.max(6, x1 - x0), volH);
        if (a.label) {
          pendingPills.push({ text: a.label, x: pad.left + plotW * (a.label_x_ratio ?? 0.52), y: volTop - 13, bg: tone.bg });
        }
      } else if (a.type === "marker" && a.date) {
        const idx = idxOfDate(a.date);
        const cx = xOf(idx);
        const y = Math.max(pad.top + 10, yOf(bars[idx].high) - 10);
        ctx.fillStyle = "#1c1d20";
        ctx.font = '600 10.5px "Segoe UI", "Microsoft YaHei", sans-serif';
        ctx.textAlign = "center";
        ctx.fillText(a.label || "涨停", cx, y);
      }
    }

    // Pass 2: 统一置顶绘制胶囊标签 + 垂直防重叠避让
    const placed = [];
    ctx.font = '600 11.5px "Segoe UI", "Microsoft YaHei", system-ui, sans-serif';
    for (const p of pendingPills) {
      const tw = ctx.measureText(p.text).width;
      const bw = tw + 14;
      const bh = 20;
      let rx = Math.max(pad.left + 4, Math.min(pad.left + plotW - bw - 4, p.x));
      let ry = Math.max(4, Math.min(H - bh - 24, p.y - bh / 2));
      for (let tries = 0; tries < 6; tries++) {
        const hit = placed.find(
          (o) => rx < o.x + o.w + 4 && rx + bw + 4 > o.x && ry < o.y + o.h + 3 && ry + bh + 3 > o.y
        );
        if (!hit) break;
        ry = hit.y + hit.h + 4;
      }
      placed.push({ x: rx, y: ry, w: bw, h: bh });
      ctx.fillStyle = p.bg;
      drawRoundRect(ctx, rx, ry, bw, bh, 5);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(p.text, rx + 7, ry + bh / 2 + 0.5);
    }

    // X 轴日期刻度
    ctx.fillStyle = AXIS;
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.textAlign = "center";
    ctx.textBaseline = "alphabetic";
    const idxs = [0, Math.floor(bars.length / 3), Math.floor((bars.length * 2) / 3), bars.length - 1];
    for (const i of [...new Set(idxs)]) {
      const cx = xOf(i);
      ctx.fillText(bars[i].date.slice(2), Math.min(Math.max(cx, pad.left + 26), pad.left + plotW - 26), H - 6);
    }
  }

  function draw5m(ctx, W, H, bars5m, vwapProxy) {
    if (!bars5m.length) return;
    const pad = { top: 22, right: 16, bottom: 24, left: 58 };
    const plotW = Math.max(100, W - pad.left - pad.right);
    const totalH = Math.max(140, H - pad.top - pad.bottom);
    const priceH = Math.round(totalH * 0.72);
    const volTop = pad.top + priceH + 22;
    const volH = Math.max(36, H - volTop - pad.bottom);

    let minP = Infinity;
    let maxP = -Infinity;
    let maxV = 0;
    for (const b of bars5m) {
      minP = Math.min(minP, b.low);
      maxP = Math.max(maxP, b.high);
      maxV = Math.max(maxV, b.volume || 0);
    }
    if (typeof vwapProxy === "number") {
      minP = Math.min(minP, vwapProxy);
      maxP = Math.max(maxP, vwapProxy);
    }
    const span = Math.max(maxP - minP, 0.1);
    minP -= span * 0.12;
    maxP += span * 0.12;

    const step = plotW / bars5m.length;
    const xOf = (i) => pad.left + step * (i + 0.5);
    const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * priceH;

    ctx.strokeStyle = GRID;
    ctx.lineWidth = 1;
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.fillStyle = AXIS;
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (priceH * i) / 4;
      const val = maxP - ((maxP - minP) * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.left, Math.round(y) + 0.5);
      ctx.lineTo(pad.left + plotW, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(val.toFixed(2), pad.left - 7, y + 4);
    }

    // 5 分钟均价线
    if (typeof vwapProxy === "number") {
      const yv = yOf(vwapProxy);
      ctx.save();
      ctx.strokeStyle = "#d97706";
      ctx.lineWidth = 1.3;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(pad.left, yv);
      ctx.lineTo(pad.left + plotW, yv);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = "#d97706";
      ctx.textAlign = "left";
      ctx.fillText(`5m均价线 ${vwapProxy.toFixed(2)}`, pad.left + 6, yv - 6);
    }

    const cw = Math.max(3, Math.min(9, step * 0.62));
    bars5m.forEach((b, i) => {
      const cx = xOf(i);
      const up = b.close >= b.open;
      const col = up ? UP : DOWN;
      ctx.strokeStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(cx, yOf(b.high));
      ctx.lineTo(cx, yOf(b.low));
      ctx.stroke();
      const yO = yOf(b.open);
      const yC = yOf(b.close);
      ctx.fillStyle = col;
      ctx.fillRect(cx - cw / 2, Math.min(yO, yC), cw, Math.max(1.5, Math.abs(yC - yO)));
      const vh = maxV > 0 ? ((b.volume || 0) / maxV) * volH : 0;
      ctx.fillStyle = up ? "rgba(220,38,38,0.38)" : "rgba(22,163,74,0.45)";
      ctx.fillRect(cx - cw / 2, volTop + volH - vh, cw, Math.max(1, vh));
    });

    ctx.fillStyle = AXIS;
    ctx.textAlign = "center";
    const idxs = [0, Math.floor(bars5m.length / 2), bars5m.length - 1];
    for (const i of [...new Set(idxs)]) {
      const t = String(bars5m[i].time || "");
      ctx.fillText(t.slice(-5), Math.min(Math.max(xOf(i), pad.left + 22), pad.left + plotW - 22), H - 6);
    }
  }

  return { draw };
})();
