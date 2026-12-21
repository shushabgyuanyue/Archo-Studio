"""Focus-stock enrichment: 5-primitive annotations, 0-Token drift check, 5m K-line analysis & operation rehearsal.

Only runs on the few focus (`入选`) stocks — never wastes compute or tokens on the ~980 excluded candidates.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from .config import get_data_dir, now_iso


def _normalize_symbol(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    return digits[-6:] if len(digits) >= 6 else digits


def _market_secid(symbol: str) -> str:
    sym = _normalize_symbol(symbol)
    return f"1.{sym}" if sym.startswith(("6", "9")) else f"0.{sym}"


def fetch_5m_klines_eastmoney(symbol: str, limit: int = 48, timeout: int = 8) -> Dict[str, Any]:
    """Fetch read-only 5-minute K-lines for a single focus stock (last ~1 trading day = 48 bars)."""
    sym = _normalize_symbol(symbol)
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": _market_secid(sym),
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": "5",
        "fqt": "1",
        "end": "20500101",
        "lmt": str(limit),
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://quote.eastmoney.com/",
    }
    # Primary: Tencent read-only 5m K-line (ifzq.gtimg.cn)
    try:
        prefix = "sh" if sym.startswith(("6", "9")) else "sz"
        tcode = f"{prefix}{sym}"
        tr = requests.get(
            "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
            params={"param": f"{tcode},m5,,{limit}"},
            headers={"User-Agent": headers["User-Agent"]},
            proxies={"http": None, "https": None},
            timeout=timeout,
        )
        tr.raise_for_status()
        rows = ((tr.json() or {}).get("data") or {}).get(tcode, {}).get("m5") or []
        bars: List[Dict[str, Any]] = []
        prev_c = None
        for row in rows:
            if not isinstance(row, list) or len(row) < 6:
                continue
            ts_raw = str(row[0])
            t_fmt = f"{ts_raw[:4]}-{ts_raw[4:6]}-{ts_raw[6:8]} {ts_raw[8:10]}:{ts_raw[10:12]}" if len(ts_raw) >= 12 else ts_raw
            o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            chg = round((c - prev_c) / prev_c * 100.0, 2) if (prev_c and prev_c > 0) else 0.0
            amp = round((h - l) / prev_c * 100.0, 2) if (prev_c and prev_c > 0) else 0.0
            prev_c = c
            bars.append({
                "time": t_fmt,
                "open": o,
                "close": c,
                "high": h,
                "low": l,
                "volume": v,
                "amount": round(v * c * 100.0, 2),
                "amplitude_pct": amp,
                "change_pct": chg,
                "turnover_pct": 0.0,
            })
        if bars:
            return {
                "ok": True,
                "symbol": sym,
                "status": "ok",
                "bars": bars,
                "source": "腾讯公开5分钟K线(只读)",
                "fetched_at": now_iso(),
                "error": None,
            }
    except Exception:
        pass

    # Fallback: Eastmoney 5m K-line
    try:
        resp = requests.get(url, params=params, headers=headers, proxies={"http": None, "https": None}, timeout=timeout)
        resp.raise_for_status()
        data = (resp.json() or {}).get("data") or {}
        raw_rows = data.get("klines") or []
        bars = []
        for row in raw_rows:
            p = row.split(",")
            if len(p) < 11:
                continue
            bars.append({
                "time": p[0],
                "open": float(p[1]),
                "close": float(p[2]),
                "high": float(p[3]),
                "low": float(p[4]),
                "volume": float(p[5]),
                "amount": float(p[6]),
                "amplitude_pct": float(p[7]),
                "change_pct": float(p[8]),
                "turnover_pct": float(p[10]),
            })
        return {
            "ok": bool(bars),
            "symbol": sym,
            "status": "ok" if bars else "未获取",
            "bars": bars,
            "source": "公开A股5分钟K线(只读)",
            "fetched_at": now_iso(),
            "error": None if bars else "未获取到5分钟K线数据",
        }
    except Exception as exc:
        return {
            "ok": False,
            "symbol": sym,
            "status": "未获取",
            "bars": [],
            "source": "公开A股5分钟K线(只读)",
            "fetched_at": now_iso(),
            "error": f"5分钟K线未获取: {exc}",
        }


def analyze_5m_structure(bars_5m: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Deterministic analysis of 5-minute intraday structure for a focus stock."""
    if not bars_5m or len(bars_5m) < 6:
        return {
            "available": False,
            "status": "未获取",
            "summary": "5分钟K线未获取（仅基于日线制定预演，盘中请人工核对分时承接）",
            "vwap_proxy": None,
            "above_vwap": None,
            "intraday_high": None,
            "intraday_low": None,
            "late_session_bias": "未获取",
        }

    total_vol = sum(b.get("volume") or 0 for b in bars_5m)
    total_amt = sum(b.get("amount") or 0 for b in bars_5m)
    # True VWAP = cumulative amount / cumulative shares (volume in hands * 100); fallback to typical price only if amount missing
    if total_amt > 0 and total_vol > 0:
        vwap_raw = total_amt / (total_vol * 100.0)
        lo_all = min(b["low"] for b in bars_5m)
        hi_all = max(b["high"] for b in bars_5m)
        # Guard against unit mismatch if external source gave shares instead of hands
        if lo_all * 0.9 <= vwap_raw <= hi_all * 1.1:
            vwap = round(vwap_raw, 2)
        else:
            vwap = round(
                sum(((b["high"] + b["low"] + b["close"]) / 3.0) * max(b.get("volume") or 1.0, 1.0) for b in bars_5m)
                / max(total_vol, 1.0),
                2,
            )
    else:
        vwap = round(
            sum(((b["high"] + b["low"] + b["close"]) / 3.0) * max(b.get("volume") or 1.0, 1.0) for b in bars_5m)
            / max(total_vol, 1.0),
            2,
        )
    first_15m_amt_yi = round(sum(b.get("amount") or 0 for b in bars_5m[:3]) / 1e8, 3) if len(bars_5m) >= 3 else None
    latest = bars_5m[-1]
    hi = max(b["high"] for b in bars_5m)
    lo = min(b["low"] for b in bars_5m)
    above_vwap = latest["close"] >= vwap

    # Compare last 6 bars (last 30 mins) vs earlier bars
    last_6 = bars_5m[-6:]
    late_chg = round((last_6[-1]["close"] / max(last_6[0]["open"], 0.01) - 1) * 100, 2)
    late_vol_avg = sum(b.get("volume") or 0 for b in last_6) / len(last_6)
    all_vol_avg = total_vol / len(bars_5m) if bars_5m else 1.0
    late_vol_ratio = round(late_vol_avg / max(all_vol_avg, 1.0), 2)

    if late_chg >= 0.8 and late_vol_ratio >= 1.1:
        bias = f"尾盘放量走强（末30分 {late_chg:+.2f}%，量比 {late_vol_ratio}x）"
    elif late_chg <= -0.8:
        bias = f"尾盘分歧回落（末30分 {late_chg:+.2f}%，需防次日低开承接）"
    else:
        bias = f"尾盘平稳收窄（末30分 {late_chg:+.2f}%，量比 {late_vol_ratio}x）"

    summary = (
        f"5分钟均价线 {vwap:.2f}，最新 {latest['close']:.2f}（{'站上均价线' if above_vwap else '位于均价线下方'}）；"
        f"日内区间 {lo:.2f}~{hi:.2f}；{bias}。"
    )
    return {
        "available": True,
        "status": "已获取",
        "as_of": latest["time"],
        "vwap_proxy": vwap,
        "first_15m_amount_yi": first_15m_amt_yi,
        "above_vwap": above_vwap,
        "intraday_high": hi,
        "intraday_low": lo,
        "late_chg_pct": late_chg,
        "late_vol_ratio": late_vol_ratio,
        "late_session_bias": bias,
        "summary": summary,
    }


def build_focus_annotations_and_watch_lines(
    symbol: str,
    bars: List[Dict[str, Any]],
    metrics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build China-Mobile-reference-grade 5-primitive technical annotations & structural reason for a focus stock."""
    if not bars or len(bars) < 10:
        return {"annotations": [], "watch_lines": [], "drift": {"status": "未获取", "needs_redraw": False, "triggers": []}, "tech_reason": None}

    closes = [b["close"] for b in bars]
    latest = bars[-1]
    ma20 = round(sum(closes[-20:]) / 20, 2) if len(closes) >= 20 else None
    ma60 = round(sum(closes[-60:]) / 60, 2) if len(closes) >= 60 else None
    ma120 = round(sum(closes[-120:]) / 120, 2) if len(closes) >= 120 else None

    # Use up to last 135 bars (~6 months) as the visual structural window (same as China Mobile reference)
    vis = bars[-min(135, len(bars)):]
    recent_box = vis[-min(14, len(vis)):]
    box_hi = round(max(b["high"] for b in recent_box), 2)
    box_lo = round(min(b["low"] for b in recent_box), 2)

    hi_bar = max(vis, key=lambda b: b["high"])
    lo_bar = min(vis, key=lambda b: b["low"])
    gain_pct = round((hi_bar["high"] / max(lo_bar["low"], 0.01) - 1) * 100, 1)

    m = metrics or {}
    lu_mid = m.get("limit_up_mid") or ma60 or box_lo
    breakout_price = round(m.get("box_high") or box_hi, 2)
    support_price = round(ma60 if (ma60 and ma60 < breakout_price) else lu_mid, 2)
    stop_price = round(ma120 if (ma120 and ma120 < support_price) else min(box_lo, support_price * 0.96), 2)

    annotations: List[Dict[str, Any]] = []

    # 1. 前高强压/放量派发区 (zone)
    if hi_bar["high"] >= breakout_price * 1.005:
        z_low = round(hi_bar["high"] * 0.982, 2)
        annotations.append({
            "type": "zone",
            "tone": "danger",
            "start_date": hi_bar["date"],
            "end_date": latest["date"],
            "price_low": z_low,
            "price_high": round(hi_bar["high"], 2),
            "guide_full": True,
            "label_x_ratio": 0.06,
            "label": f"前高强压/派发区：{z_low:.2f}-{hi_bar['high']:.2f}",
        })

    # 2. 短线收窄箱体 (box dashed orange)
    annotations.append({
        "type": "box",
        "tone": "warn",
        "start_date": recent_box[0]["date"],
        "end_date": latest["date"],
        "price_low": box_lo,
        "price_high": breakout_price,
        "dashed": True,
        "label_x_ratio": 0.42,
        "label_price": round(breakout_price * 1.01, 2),
        "label": f"短线箱体上沿：{breakout_price:.2f} (需放量突破)",
    })

    # 3. 3个月主筹码中枢 (purple box, only when >= 80 bars exist)
    hub_text = ""
    if len(vis) >= 80:
        mid_slice = vis[int(len(vis) * 0.25):int(len(vis) * 0.65)]
        hub_hi = round(max(b["close"] for b in mid_slice), 2)
        hub_lo = round(min(b["close"] for b in mid_slice), 2)
        annotations.append({
            "type": "box",
            "tone": "purple",
            "start_date": mid_slice[0]["date"],
            "end_date": mid_slice[-1]["date"],
            "price_low": hub_lo,
            "price_high": hub_hi,
            "dashed": False,
            "label_x_ratio": 0.34,
            "label_price": round((hub_hi + hub_lo) / 2, 2),
            "label": f"主筹码中枢：{hub_lo:.2f}-{hub_hi:.2f}",
        })
        hub_text = f"前期主筹码中枢 {hub_lo:.2f}~{hub_hi:.2f}；"

    # 4. 多空分水岭 (MA60 / 涨停中位)
    annotations.append({
        "type": "hline",
        "tone": "teal",
        "price": support_price,
        "start_date": vis[int(len(vis) * 0.48)]["date"],
        "label_x_ratio": 0.48,
        "label": f"多空分水岭：{support_price:.2f}" + (" (MA60)" if ma60 and abs(support_price - ma60) < 0.05 else " (涨停中位)"),
    })

    # 5. 强颈线 / 破位防守位 (MA120 / 平台底)
    annotations.append({
        "type": "hline",
        "tone": "muted",
        "price": stop_price,
        "start_date": vis[int(len(vis) * 0.55)]["date"],
        "label_x_ratio": 0.62,
        "label_pos": "below",
        "label": f"破位防守：{stop_price:.2f}" + (" (MA120)" if ma120 and abs(stop_price - ma120) < 0.05 else " (平台底)"),
    })

    # 6. 区间涨幅标尺 (仅当低点位于前半段时画在左侧，绝不穿插近期箱体)
    lo_idx = vis.index(lo_bar)
    if len(vis) >= 40 and lo_idx < int(len(vis) * 0.45) and gain_pct >= 12.0:
        annotations.append({
            "type": "range_arrow",
            "tone": "muted",
            "date": lo_bar["date"],
            "price_from": round(lo_bar["low"], 2),
            "price_to": round(hi_bar["high"], 2),
            "label_x_ratio": 0.07,
            "label": f"阶段已涨 +{gain_pct:.1f}% ({'非低位' if gain_pct >= 25 else '温和抬升'})",
        })

    # 7. 成交额峰值异常高亮 (vol_box)
    max_vol_bar = max(vis[-min(35, len(vis)):], key=lambda b: b.get("amount") or b.get("volume") or 0)
    annotations.append({
        "type": "vol_box",
        "tone": "danger" if max_vol_bar["close"] < max_vol_bar["open"] else "warn",
        "start_date": max_vol_bar["date"],
        "end_date": max_vol_bar["date"],
        "label_x_ratio": 0.52,
        "label": f"量能峰值 ({max_vol_bar['date'][5:]})：{'高位放量长阴警惕' if max_vol_bar['close'] < max_vol_bar['open'] else '放量启动后缩量'}",
    })

    watch_lines = [
        {"role": "breakout", "price": breakout_price, "label": f"箱体上沿 {breakout_price:.2f}"},
        {"role": "support", "price": support_price, "label": f"多空分水岭 {support_price:.2f}"},
        {"role": "stop_loss", "price": stop_price, "label": f"破位防守位 {stop_price:.2f}"},
    ]

    upside_pct = round((hi_bar["high"] / max(latest["close"], 0.01) - 1) * 100, 1)
    downside_pct = round((1 - stop_price / max(latest["close"], 0.01)) * 100, 1)
    tech_reason = (
        f"阶段涨幅 +{gain_pct:.1f}%（{'非低位注意节奏' if gain_pct >= 30 else '位置适中'}）；{hub_text}"
        f"近14日箱体 {box_lo:.2f}~{breakout_price:.2f} 缩量整理，现价距前高压力空间 +{upside_pct:.1f}% / 距破位防守 -{downside_pct:.1f}%。"
    )

    drift = evaluate_watch_line_drift(bars, watch_lines, drawn_at=latest["date"])
    return {"annotations": annotations, "watch_lines": watch_lines, "drift": drift, "tech_reason": tech_reason}


def evaluate_watch_line_drift(
    bars: List[Dict[str, Any]],
    watch_lines: List[Dict[str, Any]],
    drawn_at: Optional[str] = None,
    stale_days: int = 10,
) -> Dict[str, Any]:
    """0-Token deterministic 4-rule drift check to decide if Agent redraw is needed."""
    if not bars or not watch_lines:
        return {"status": "未配置画线", "needs_redraw": False, "triggers": [], "vol_ratio": None}

    latest = bars[-1]
    prev5 = bars[-6:-1] if len(bars) >= 6 else bars[:-1]
    avg_amt = sum(b.get("amount") or b.get("volume") or 0 for b in prev5) / max(len(prev5), 1)
    cur_amt = latest.get("amount") or latest.get("volume") or 0
    vol_ratio = round(cur_amt / max(avg_amt, 1.0), 2)

    by_role = {w["role"]: float(w["price"]) for w in watch_lines if w.get("price") is not None}
    triggers: List[str] = []

    if "breakout" in by_role and latest["close"] > by_role["breakout"]:
        triggers.append(f"已突破 {by_role['breakout']:.2f}")
    if "support" in by_role and latest["close"] < by_role["support"]:
        triggers.append(f"已跌破分水岭 {by_role['support']:.2f}")
    if "stop_loss" in by_role and latest["low"] < by_role["stop_loss"]:
        triggers.append(f"触及破位防守 {by_role['stop_loss']:.2f}")
    if abs(latest.get("change_pct") or 0.0) >= 5.0 and vol_ratio >= 1.8:
        triggers.append(f"放量异动 ({latest.get('change_pct', 0):+.2f}%, 量比 {vol_ratio}x)")

    if drawn_at:
        days_since = sum(1 for b in bars if b["date"] > drawn_at)
        if days_since >= stale_days:
            triggers.append(f"横盘超期 ({days_since} 个交易日)")

    needs_redraw = bool(triggers)
    status = (
        "触发变盘：" + " / ".join(triggers) + " · 需重画"
        if needs_redraw
        else f"结构未变 · 继续跟踪（0 Token，量比 {vol_ratio}x）"
    )
    return {
        "status": status,
        "needs_redraw": needs_redraw,
        "triggers": triggers,
        "vol_ratio": vol_ratio,
        "checked_date": latest["date"],
    }


def build_operation_rehearsal(
    symbol: str,
    name: str,
    watch_lines: List[Dict[str, Any]],
    m5_analysis: Dict[str, Any],
) -> Dict[str, Any]:
    """Generate concrete operational rehearsal (trigger -> 5m confirm -> no-action/stop) for a focus stock."""
    by_role = {w["role"]: float(w["price"]) for w in watch_lines if w.get("price") is not None}
    brk = by_role.get("breakout")
    sup = by_role.get("support")
    stp = by_role.get("stop_loss")

    trigger = (
        f"早盘放量突破并站稳日线箱体上沿 {brk:.2f}（或回踩分水岭 {sup:.2f} 缩量承接）"
        if brk and sup
        else "早盘放量突破近5日箱体上沿"
    )
    entry_zone = f"{sup:.2f} ~ {brk:.2f}" if (sup and brk) else "待盘中确认"

    if m5_analysis.get("available"):
        vwap = m5_analysis["vwap_proxy"]
        confirm_5m = f"5分钟分时需稳居均价线 {vwap:.2f} 上方，回踩不破且量能温和放大（{m5_analysis['late_session_bias']}）"
    else:
        confirm_5m = "5分钟K线未获取：次日开盘请人工核对前15分钟成交额承接与分时均价线"

    no_action = (
        f"脉冲冲高回落跌破分时均价线，或有效跌破防守位 {stp:.2f} 则坚决放弃/复核退出"
        if stp
        else "冲高回落破分时均价线或板块退潮则放弃"
    )

    return {
        "symbol": symbol,
        "name": name,
        "trigger_cond": trigger,
        "entry_zone": entry_zone,
        "confirm_5m": confirm_5m,
        "no_action_or_stop": no_action,
        "has_5m_evidence": bool(m5_analysis.get("available")),
    }


def save_watch_lines_for_symbol(
    symbol: str,
    name: str,
    watch_lines: List[Dict[str, Any]],
    annotations: List[Dict[str, Any]],
    strategy_id: str,
    strategy_version: str,
    drawn_at: str,
    data_dir: Optional[Path] = None,
) -> Path:
    base = (data_dir if data_dir is not None else get_data_dir()) / "watch_lines"
    base.mkdir(parents=True, exist_ok=True)
    sym = _normalize_symbol(symbol)
    target = base / f"{sym}.json"
    payload = {
        "symbol": sym,
        "name": name,
        "strategy_id": strategy_id,
        "strategy_version": strategy_version,
        "drawn_at": drawn_at,
        "updated_at": now_iso(),
        "watch_lines": watch_lines,
        "annotations": annotations,
    }
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(base))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def build_stage2_exclusion_breakdown(candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Summarize Stage-2 exclusions by reason percentage instead of dumping 1000 individual rows."""
    total = len(candidates)
    non_focus = [c for c in candidates if c.get("decision") != "入选"]
    buckets: Dict[str, Dict[str, Any]] = {}

    def _classify(c: Dict[str, Any]) -> str:
        if c.get("decision") == "待核实":
            return "缺完整K线数据（待核实）"
        reason = c.get("exclude_reason") or c.get("short_reason") or "其他规则排除"
        if "振幅" in reason:
            return "近5日振幅超阈值（波动未收窄）"
        if "缩量" in reason or "量能比" in reason:
            return "整理期未充分缩量"
        if "跌破涨停实体中位" in reason or "支撑失效" in reason:
            return "跌破涨停实体中位（支撑失效）"
        if "成交额" in reason:
            return "日成交额未达门槛"
        if "整理" in reason and "超出策略区间" in reason:
            return "涨停后整理天数超出区间"
        if "未检测到有效涨停" in reason:
            return "近月无有效涨停"
        return "其他规则排除"

    for c in non_focus:
        label = _classify(c)
        b = buckets.setdefault(label, {"reason": label, "count": 0, "pct_of_pool": 0.0, "pct_of_excluded": 0.0, "samples": []})
        b["count"] += 1
        if len(b["samples"]) < 5:
            b["samples"].append({"symbol": c["symbol"], "name": c["name"]})

    items = sorted(buckets.values(), key=lambda x: x["count"], reverse=True)
    for it in items:
        it["pct_of_pool"] = round(it["count"] / total * 100, 1) if total > 0 else 0.0
        it["pct_of_excluded"] = round(it["count"] / len(non_focus) * 100, 1) if non_focus else 0.0

    return {
        "total_evaluated": total,
        "focus_count": total - len(non_focus),
        "excluded_or_unverified_count": len(non_focus),
        "breakdown": items,
    }
