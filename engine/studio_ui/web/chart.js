/* 浅底弱网格 K 线 + 成交量 Canvas 图表（支持策略划线、关键价位标签与证据时间点联动） */
const ArchoChart = (() => {
  const UP = "#c93b3b";
  const DOWN = "#187a4e";
  const GRID = "#f1f1f4";
  const AXIS = "#86868b";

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

    const pad = { top: 20, right: 64, bottom: 26, left: 14 };
    const plotW = rect.width - pad.left - pad.right;
    const totalH = rect.height - pad.top - pad.bottom;
    const priceH = Math.round(totalH * 0.72);
    const volTop = pad.top + priceH + 14;
    const volH = Math.max(36, totalH - priceH - 14);

    let minP = Infinity;
    let maxP = -Infinity;
    let maxV = 0;
    for (const b of bars) {
      minP = Math.min(minP, b.low);
      maxP = Math.max(maxP, b.high);
      maxV = Math.max(maxV, b.volume || 0);
    }
    for (const a of annotations) {
      if (a.type === "hline" && typeof a.price === "number") {
        minP = Math.min(minP, a.price);
        maxP = Math.max(maxP, a.price);
      }
    }
    const span = Math.max(maxP - minP, 0.1);
    minP -= span * 0.08;
    maxP += span * 0.1;

    const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * priceH;
    const step = plotW / bars.length;
    const candleW = Math.max(3, Math.min(12, step * 0.62));

    // 弱网格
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

    // 分隔线（K线与成交量）
    ctx.strokeStyle = "#ededed";
    ctx.beginPath();
    ctx.moveTo(pad.left, volTop - 6.5);
    ctx.lineTo(pad.left + plotW, volTop - 6.5);
    ctx.stroke();

    // 高亮时间点竖带（与右侧提醒联动）
    if (highlightDate) {
      const hiIdx = bars.findIndex((b) => b.date === highlightDate);
      if (hiIdx >= 0) {
        const cx = pad.left + step * (hiIdx + 0.5);
        ctx.fillStyle = "rgba(66, 133, 239, 0.08)";
        ctx.fillRect(cx - step * 0.6, pad.top, step * 1.2, priceH + volH + 14);
        ctx.strokeStyle = "rgba(66, 133, 239, 0.55)";
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(cx, pad.top);
        ctx.lineTo(cx, pad.top + priceH + volH + 14);
        ctx.stroke();
        ctx.setLineDash([]);
      }
    }

    // 策略关键价位细线（不遮挡 K 线）
    for (const a of annotations) {
      if (a.type !== "hline" || typeof a.price !== "number") continue;
      const y = Math.round(yOf(a.price)) + 0.5;
      ctx.save();
      ctx.lineWidth = 1;
      if (a.style === "breakout") {
        ctx.strokeStyle = "rgba(201, 59, 59, 0.65)";
        ctx.setLineDash([4, 3]);
      } else if (a.style === "support") {
        ctx.strokeStyle = "rgba(24, 122, 78, 0.65)";
        ctx.setLineDash([4, 3]);
      } else {
        ctx.strokeStyle = "rgba(110, 110, 115, 0.45)";
        ctx.setLineDash([2, 3]);
      }
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(pad.left + plotW, y);
      ctx.stroke();
      ctx.setLineDash([]);

      // 短标签放在最左侧空白处上方
      ctx.font = '11px "Segoe UI", "Microsoft YaHei", sans-serif';
      const label = a.label || "";
      const tw = ctx.measureText(label).width;
      ctx.fillStyle = "rgba(255,255,255,0.88)";
      ctx.fillRect(pad.left + 4, y - 14, tw + 8, 13);
      ctx.fillStyle = a.style === "breakout" ? UP : a.style === "support" ? DOWN : "#6e6e73";
      ctx.fillText(label, pad.left + 8, y - 4);
      ctx.restore();
    }

    // K 线与成交量
    bars.forEach((b, idx) => {
      const cx = pad.left + step * (idx + 0.5);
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
      ctx.fillStyle = color;
      ctx.fillRect(Math.round(cx - candleW / 2), bodyTop, Math.round(candleW), bodyH);

      // 成交量柱
      const vh = maxV > 0 ? ((b.volume || 0) / maxV) * volH : 0;
      ctx.fillStyle = isUp ? "rgba(201,59,59,0.28)" : "rgba(24,122,78,0.28)";
      ctx.fillRect(Math.round(cx - candleW / 2), volTop + volH - vh, Math.round(candleW), Math.max(1, vh));
    });

    // 涨停日标记
    for (const a of annotations) {
      if (a.type !== "marker" || !a.date) continue;
      const idx = bars.findIndex((b) => b.date === a.date);
      if (idx < 0) continue;
      const cx = pad.left + step * (idx + 0.5);
      const y = Math.max(pad.top + 12, yOf(bars[idx].high) - 8);
      ctx.fillStyle = "#1c1d20";
      ctx.font = '600 10.5px "Segoe UI", "Microsoft YaHei", sans-serif';
      ctx.textAlign = "center";
      ctx.fillText(a.label || "涨停", cx, y);
    }

    // X 轴日期刻度（首 / 中 / 尾）
    ctx.fillStyle = AXIS;
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.textAlign = "center";
    const idxs = [0, Math.floor(bars.length / 2), bars.length - 1];
    for (const i of idxs) {
      const cx = pad.left + step * (i + 0.5);
      ctx.fillText(bars[i].date.slice(5), Math.min(Math.max(cx, pad.left + 20), pad.left + plotW - 20), rect.height - 7);
    }

    canvas._archoBars = bars;
    canvas._archoPad = pad;
    canvas._archoStep = step;
  }

  function drawIntraday(ctx, width, height, ticks, highlightTime) {
    const pad = { top: 22, right: 64, bottom: 26, left: 16 };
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

    // 弱网格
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

    // 分时均价线（虚线）
    ctx.strokeStyle = "#d9822b";
    ctx.lineWidth = 1.2;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ticks.forEach((t, i) => {
      const x = xOf(i);
      const y = yOf(t.vwap || t.price);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);

    // 分时价格线
    ctx.strokeStyle = "#1c1d20";
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ticks.forEach((t, i) => {
      const x = xOf(i);
      const y = yOf(t.price);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // 节点与时间标注
    ticks.forEach((t, i) => {
      const x = xOf(i);
      const y = yOf(t.price);
      const isHi = highlightTime && t.time === highlightTime;
      ctx.fillStyle = isHi ? "#4285ef" : "#1c1d20";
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
