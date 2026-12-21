from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_data_dir, load_strategy, now_iso
from .ths_screener import fetch_daily_klines_eastmoney

                                                                                                      
DEFAULT_BACKTEST_UNIVERSE: List[Tuple[str, str, str]] = [
    ("600941", "中国移动", "通信运营"),
    ("002261", "拓维信息", "算力 / 鸿蒙"),
    ("603019", "中科曙光", "AI服务器"),
    ("000977", "浪潮信息", "算力服务器"),
    ("002460", "赣锋锂业", "锂电材料"),
    ("601360", "三六零", "AI应用"),
    ("002131", "利欧股份", "AI营销"),
    ("002045", "国光电器", "消费电子"),
    ("002467", "二六三", "云通信"),
    ("002268", "电科网安", "网络安全"),
    ("600797", "浙大网新", "算力信创"),
    ("002156", "通富微电", "半导体封测"),
    ("600584", "长电科技", "半导体封测"),
    ("002371", "北方华创", "半导体设备"),
    ("600030", "中信证券", "券商"),
    ("601138", "工业富联", "AI算力硬件"),
    ("002475", "立讯精密", "消费电子"),
    ("600410", "华胜天成", "信创算力"),
]

def _sma(values: List[float], period: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    acc = 0.0
    for i, v in enumerate(values):
        acc += v
        if i >= period:
            acc -= values[i - period]
        if i + 1 >= period:
            out.append(round(acc / period, 3))
        else:
            out.append(None)
    return out

def build_technical_annotations(
    bars: List[Dict[str, Any]],
    strategy_id: str = "limit-up-tight",
    signal_idx: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if len(bars) < 15:
        return [], {}

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b.get("amount") or b.get("volume") or 0.0 for b in bars]

    ma5 = _sma(closes, 5)
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)

    n = len(bars)
    ref_idx = signal_idx if (signal_idx is not None and 0 <= signal_idx < n) else n - 1
    latest = bars[ref_idx]

                                          
    w60_start = max(0, ref_idx - 59)
    w20_start = max(0, ref_idx - 19)
    w10_start = max(0, ref_idx - 9)

    peak_price = max(highs[w60_start:ref_idx + 1])
    peak_idx = max(range(w60_start, ref_idx + 1), key=lambda i: highs[i])

    box20_high = max(highs[w20_start:ref_idx + 1])
    box20_low = min(lows[w20_start:ref_idx + 1])

                                                                                 
    left_end = max(w60_start + 5, ref_idx - 15)
    low1_idx = min(range(w60_start, min(left_end, ref_idx)), key=lambda i: lows[i])
    mid_start = min(low1_idx + 5, ref_idx - 2)
    low2_idx = min(range(mid_start, ref_idx + 1), key=lambda i: lows[i])

    annotations: List[Dict[str, Any]] = []

                                                     
    res_low = round(peak_price * 0.985, 2)
    res_high = round(peak_price, 2)
    annotations.append({
        "type": "zone",
        "style": "resistance",
        "price_low": res_low,
        "price_high": res_high,
        "start_idx": max(w60_start, peak_idx - 4),
        "end_idx": n - 1,
        "label": f"强压力/前高 {res_high:.2f}",
    })
    annotations.append({
        "type": "hline",
        "style": "resistance",
        "price": res_high,
        "label": f"前高强压 {res_high:.2f}",
    })

                                              
    short_res = round(box20_high, 2)
    if abs(short_res - res_high) / max(res_high, 0.01) > 0.025:
        annotations.append({
            "type": "hline",
            "style": "sell1",
            "price": short_res,
            "label": f"箱体上沿 {short_res:.2f}",
        })

                                                                          
    cur_ma20 = ma20[ref_idx]
    cur_ma60 = ma60[ref_idx]
    support_price = None
    support_label = ""

                                                   
    lu_idx = None
    for idx in range(ref_idx, max(-1, ref_idx - 22), -1):
        if bars[idx].get("change_pct", 0) >= 9.7:
            lu_idx = idx
            break

    if strategy_id == "limit-up-tight" and lu_idx is not None:
        lu_bar = bars[lu_idx]
        lu_mid = round((lu_bar["open"] + lu_bar["close"]) / 2, 2)
        support_price = lu_mid
        support_label = f"涨停中位支撑 {lu_mid:.2f}"
        annotations.append({
            "type": "marker",
            "date": lu_bar["date"],
            "price": lu_bar["high"],
            "label": "涨停",
            "style": "limitup",
        })
                                          
        if ref_idx > lu_idx:
            c_bars = bars[lu_idx + 1:ref_idx + 1]
            c_hi = round(max(b["high"] for b in c_bars), 2)
            c_lo = round(min(b["low"] for b in c_bars), 2)
            annotations.append({
                "type": "box",
                "style": "hub",
                "start_idx": lu_idx + 1,
                "end_idx": ref_idx,
                "price_high": c_hi,
                "price_low": c_lo,
                "label": f"缩量收窄箱体 ({ref_idx - lu_idx}日)",
            })
    else:
        if cur_ma20 and cur_ma60:
            support_price = round((cur_ma20 + cur_ma60) / 2, 2)
            support_label = f"买点支撑 {min(cur_ma20, cur_ma60):.2f}-{max(cur_ma20, cur_ma60):.2f} (MA20/60)"
        elif cur_ma20:
            support_price = round(cur_ma20, 2)
            support_label = f"买点支撑 {cur_ma20:.2f} (MA20)"
        else:
            support_price = round(box20_low, 2)
            support_label = f"箱体支撑 {box20_low:.2f}"

                                                       
        hub_start = max(w60_start, ref_idx - 25)
        hub_end = max(hub_start + 5, ref_idx - 3)
        if hub_end > hub_start + 3:
            h_hi = round(max(highs[hub_start:hub_end + 1]), 2)
            h_lo = round(min(lows[hub_start:hub_end + 1]), 2)
            annotations.append({
                "type": "box",
                "style": "hub",
                "start_idx": hub_start,
                "end_idx": hub_end,
                "price_high": h_hi,
                "price_low": h_lo,
                "label": "主筹码中枢",
            })

    if support_price is not None:
        annotations.append({
            "type": "zone",
            "style": "support",
            "price_low": round(support_price * 0.992, 2),
            "price_high": round(support_price * 1.008, 2),
            "start_idx": max(w60_start, ref_idx - 15),
            "end_idx": n - 1,
            "label": support_label,
        })
        annotations.append({
            "type": "hline",
            "style": "support",
            "price": support_price,
            "label": support_label,
        })

                                              
    defense_price = round(min(lows[w20_start:ref_idx + 1]) * 0.99, 2)
    if support_price is None or abs(defense_price - support_price) / max(support_price, 0.01) > 0.025:
        annotations.append({
            "type": "hline",
            "style": "defense",
            "price": defense_price,
            "label": f"强防守位 {defense_price:.2f}",
        })

                                                                                                      
    if low2_idx > low1_idx + 4 and lows[low2_idx] > lows[low1_idx]:
        annotations.append({
            "type": "trendline",
            "style": "uptrend",
            "start_idx": low1_idx,
            "start_price": lows[low1_idx],
            "end_idx": low2_idx,
            "end_price": lows[low2_idx],
            "extend_to": n - 1,
            "label": "中期上升趋势线",
        })
    if peak_idx < ref_idx - 2 and latest["close"] < peak_price * 0.985:
        annotations.append({
            "type": "trendline",
            "style": "downtrend",
            "start_idx": peak_idx,
            "start_price": peak_price,
            "end_idx": ref_idx,
            "end_price": highs[ref_idx],
            "extend_to": n - 1,
            "label": "短期下降压力线",
        })

                                         
    if signal_idx is not None:
        annotations.append({
            "type": "marker",
            "date": bars[signal_idx]["date"],
            "price": bars[signal_idx]["low"],
            "label": "信号触发",
            "style": "signal",
        })

                                        
    if ref_idx >= 10:
        v_recent = sum(vols[ref_idx - 4:ref_idx + 1]) / 5.0
        v_prev = sum(vols[ref_idx - 9:ref_idx - 4]) / 5.0
        if v_prev > 0:
            v_ratio = v_recent / v_prev
            if v_ratio <= 0.82:
                annotations.append({
                    "type": "vol_arrow",
                    "style": "shrink",
                    "start_idx": max(0, ref_idx - 8),
                    "end_idx": ref_idx,
                    "label": f"持续缩量 ({v_ratio:.2f}x)，收敛待变盘",
                })
            elif v_ratio >= 1.30:
                annotations.append({
                    "type": "vol_box",
                    "style": "expand",
                    "start_idx": max(0, ref_idx - 2),
                    "end_idx": ref_idx,
                    "label": f"放量突破 ({v_ratio:.2f}x 均量)",
                })

    key_levels = {
        "buy_zone": support_label,
        "resistance_zone": f"{res_low:.2f} - {res_high:.2f}",
        "defense_level": f"{defense_price:.2f}",
        "ma5": ma5[ref_idx],
        "ma10": ma10[ref_idx],
        "ma20": cur_ma20,
        "ma60": cur_ma60,
    }
    return annotations, key_levels

def _check_signal_on_day(
    bars: List[Dict[str, Any]],
    idx: int,
    strategy_id: str,
    rules: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    if idx < 22:
        return None
    cur = bars[idx]
    amt_yi = (cur.get("amount") or 0.0) / 1e8
    min_amt = float(rules.get("min_daily_amount_yi", 2.0))
    if amt_yi < min_amt:
        return None

    closes = [b["close"] for b in bars[:idx + 1]]
    vols = [b.get("volume") or 0.0 for b in bars[:idx + 1]]
    ma5 = sum(closes[-5:]) / 5.0
    ma10 = sum(closes[-10:]) / 10.0
    ma20 = sum(closes[-20:]) / 20.0
    ma60 = sum(closes[-60:]) / 60.0 if len(closes) >= 60 else ma20
    vol_ma5 = sum(vols[-6:-1]) / 5.0 if len(vols) >= 6 else max(vols[-1], 1.0)
    vol_ratio = cur["volume"] / max(vol_ma5, 1.0)

    if strategy_id == "limit-up-tight":
        lookback = int(rules.get("lookback_days", 22))
        min_lu = float(rules.get("min_limit_up_pct_main", 9.7))
        min_c = int(rules.get("min_consolidation_days", 2))
        max_c = int(rules.get("max_consolidation_days", 12))
        max_amp = float(rules.get("max_tight_amplitude_pct", 15.0))
        max_shrink = float(rules.get("max_volume_shrink_ratio", 0.78))

        win_start = max(0, idx - lookback)
        lu_i = None
        for j in range(idx - 1, win_start - 1, -1):
            if bars[j].get("change_pct", 0.0) >= min_lu:
                lu_i = j
                break
        if lu_i is None:
            return None
        cons_days = idx - lu_i
        if cons_days < min_c or cons_days > max_c:
            return None
        post = bars[lu_i + 1:idx + 1]
        r5 = post[-5:]
        bh = max(b["high"] for b in r5)
        bl = min(b["low"] for b in r5)
        amp = (bh - bl) / max(bl, 0.01) * 100
        avg_v = sum(b["volume"] for b in r5) / len(r5)
        shrink = avg_v / max(bars[lu_i]["volume"], 1.0)
        lu_mid = (bars[lu_i]["open"] + bars[lu_i]["close"]) / 2.0
        min_low = min(b["low"] for b in post)
        if amp <= max_amp and shrink <= max_shrink and min_low >= lu_mid * 0.99:
            return {
                "verdict": f"涨停后缩量整理{cons_days}日 · 振幅{amp:.1f}% · 缩量{shrink:.2f}x",
                "metrics": {"cons_days": cons_days, "amp_pct": round(amp, 1), "vol_shrink": round(shrink, 2)},
            }
        return None

    if strategy_id == "ma-bull-breakout":
        box_n = int(rules.get("box_lookback_days", 20))
        prev_high = max(b["high"] for b in bars[max(0, idx - box_n):idx])
        min_vr = float(rules.get("min_vol_ratio_ma5", 1.25))
        min_chg = float(rules.get("min_change_pct", 2.0))
        if (
            cur["close"] >= prev_high * 0.995
            and ma5 > ma10 > ma20
            and cur["close"] > ma60
            and vol_ratio >= min_vr
            and cur.get("change_pct", 0.0) >= min_chg
        ):
            return {
                "verdict": f"均线多头放量突破{box_n}日箱体 · 量比{vol_ratio:.2f}x · 涨幅{cur['change_pct']:+.1f}%",
                "metrics": {"vol_ratio": round(vol_ratio, 2), "box_high": round(prev_high, 2), "amt_yi": round(amt_yi, 1)},
            }
        return None

    if strategy_id == "bottom-volume-rebound":
        near_pct = float(rules.get("near_support_pct", 3.5)) / 100.0
        max_vr = float(rules.get("max_vol_ratio_ma5", 0.90))
        near_ma20 = abs(cur["low"] - ma20) / max(ma20, 0.01) <= near_pct and cur["close"] >= ma20 * 0.99
        near_ma60 = abs(cur["low"] - ma60) / max(ma60, 0.01) <= near_pct and cur["close"] >= ma60 * 0.99
        if cur["close"] > ma60 * 0.99 and (near_ma20 or near_ma60) and vol_ratio <= max_vr and cur["close"] > cur["open"]:
            return {
                "verdict": f"缩量回踩均线支撑企稳 · 量比{vol_ratio:.2f}x · 阳线反抽",
                "metrics": {"vol_ratio": round(vol_ratio, 2), "ma20": round(ma20, 2), "ma60": round(ma60, 2)},
            }
        return None

    return None

def _get_kline_cache_path(symbol: str) -> Path:
    cache_dir = get_data_dir() / "cache" / "klines"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / f"{symbol}.json"

def fetch_klines_cached(symbol: str, limit: int = 120) -> Dict[str, Any]:
    cp = _get_kline_cache_path(symbol)
    today = now_iso()[:10]
    if cp.exists():
        try:
            cached = json.loads(cp.read_text(encoding="utf-8"))
            if cached.get("cached_day") == today and len(cached.get("bars") or []) >= 60:
                return cached
        except Exception:
            pass

    last_res = None
    for attempt in range(3):
        res = fetch_daily_klines_eastmoney(symbol, limit=limit, timeout=10)
        last_res = res
        if res.get("ok") and len(res.get("bars") or []) >= 30:
            res["cached_day"] = today
            cp.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
            return res
        time.sleep(0.5 * (attempt + 1))
    return last_res or {"ok": False, "symbol": symbol, "bars": []}

def run_strategy_backtest(
    strategy_id: str,
    version: str = "v1.0",
    universe: Optional[List[Tuple[str, str, str]]] = None,
    save_archive: bool = True,
) -> Dict[str, Any]:
    strategy = load_strategy(strategy_id, version)
    rules = dict(strategy.get("stage2_rules") or {})
    uni = universe or DEFAULT_BACKTEST_UNIVERSE

    signals: List[Dict[str, Any]] = []
    preview_charts: Dict[str, Dict[str, Any]] = {}
    verified_stocks = 0
    window_start = None
    window_end = None

    for sym, fallback_name, sector in uni:
        kres = fetch_klines_cached(sym, limit=120)
        bars = kres.get("bars") or []
        if len(bars) < 35:
            continue
        verified_stocks += 1
        name = kres.get("name") or fallback_name
        window_start = bars[0]["date"] if not window_start else min(window_start, bars[0]["date"])
        window_end = bars[-1]["date"] if not window_end else max(window_end, bars[-1]["date"])

                                                                                                                   
        last_sig_idx = -99
        scan_start = max(25, len(bars) - 55)
        scan_end = len(bars) - 1                              
        for idx in range(scan_start, scan_end + 1):
            if idx - last_sig_idx < 6:
                continue
            hit = _check_signal_on_day(bars, idx, strategy_id, rules)
            if not hit:
                continue
            last_sig_idx = idx
            entry = bars[idx]["close"]
            ret_3d = round((bars[idx + 3]["close"] - entry) / entry * 100, 2) if idx + 3 < len(bars) else None
            ret_5d = round((bars[idx + 5]["close"] - entry) / entry * 100, 2) if idx + 5 < len(bars) else None
            if idx + 1 < len(bars):
                fwd = bars[idx + 1:min(len(bars), idx + 6)]
                min_fwd = min(b["low"] for b in fwd)
                max_dd_5d = round((min_fwd - entry) / entry * 100, 2)
            else:
                max_dd_5d = None

            annotations, key_levels = build_technical_annotations(bars, strategy_id=strategy_id, signal_idx=idx)
            sig_id = f"{sym}_{bars[idx]['date']}"
            sig_record = {
                "signal_id": sig_id,
                "symbol": sym,
                "name": name,
                "sector": sector,
                "signal_date": bars[idx]["date"],
                "entry_price": round(entry, 2),
                "ret_3d": ret_3d,
                "ret_5d": ret_5d,
                "max_dd_5d": max_dd_5d,
                "verdict": hit["verdict"],
                "key_levels": key_levels,
            }
            signals.append(sig_record)
                                                                                                                
            slice_start = max(0, idx - 55)
            slice_end = min(len(bars), idx + 10)
            sliced_bars = bars[slice_start:slice_end]
                                                                             
            s_ann, _ = build_technical_annotations(sliced_bars, strategy_id=strategy_id, signal_idx=idx - slice_start)
            preview_charts[sig_id] = {
                "symbol": sym,
                "name": name,
                "sector": sector,
                "signal_date": bars[idx]["date"],
                "bars": sliced_bars,
                "annotations": s_ann,
                "key_levels": key_levels,
                "verdict": hit["verdict"],
            }
        time.sleep(0.12)

    signals.sort(key=lambda x: x["signal_date"], reverse=True)

                                                              
    r3_vals = [s["ret_3d"] for s in signals if s["ret_3d"] is not None]
    r5_vals = [s["ret_5d"] for s in signals if s["ret_5d"] is not None]
    wins5 = [v for v in r5_vals if v > 0]
    losses5 = [abs(v) for v in r5_vals if v < 0]

    win_rate_3d = round(sum(1 for v in r3_vals if v > 0) / len(r3_vals) * 100, 1) if r3_vals else None
    win_rate_5d = round(len(wins5) / len(r5_vals) * 100, 1) if r5_vals else None
    avg_ret_5d = round(sum(r5_vals) / len(r5_vals), 2) if r5_vals else None
    avg_win = sum(wins5) / len(wins5) if wins5 else 0.0
    avg_loss = sum(losses5) / len(losses5) if losses5 else 0.0
    profit_loss_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else (round(avg_win, 2) if avg_win > 0 else None)

    summary = {
        "signal_count": len(signals),
        "completed_5d_count": len(r5_vals),
        "win_rate_3d_pct": win_rate_3d,
        "win_rate_5d_pct": win_rate_5d,
        "avg_ret_5d_pct": avg_ret_5d,
        "profit_loss_ratio": profit_loss_ratio,
        "verified_stocks": verified_stocks,
    }

                                                                                              
    compact_archive = {
        "schema": "archo.archive.v1",
        "strategy_id": strategy_id,
        "strategy_name": strategy.get("name", strategy_id),
        "version": version,
        "archived_at": now_iso(),
        "window": f"{window_start or '--'} ~ {window_end or '--'}",
        "retention_policy": "compact_signals_only",
        "summary": summary,
        "signals": [
            {
                "symbol": s["symbol"],
                "name": s["name"],
                "signal_date": s["signal_date"],
                "entry_price": s["entry_price"],
                "ret_3d": s["ret_3d"],
                "ret_5d": s["ret_5d"],
                "max_dd_5d": s["max_dd_5d"],
                "verdict": s["verdict"],
            }
            for s in signals
        ],
    }

    archive_path = get_data_dir() / "archive" / strategy_id / f"{version}.json"
    archive_bytes = 0
    if save_archive:
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        txt = json.dumps(compact_archive, ensure_ascii=False, indent=2)
        archive_path.write_text(txt, encoding="utf-8")
        archive_bytes = len(txt.encode("utf-8"))

    return {
        "ok": True,
        "strategy_id": strategy_id,
        "strategy_name": strategy.get("name", strategy_id),
        "version": version,
        "window": compact_archive["window"],
        "summary": summary,
        "archive_file": str(archive_path),
        "archive_size_kb": round(archive_bytes / 1024, 2),
        "signals": signals,
        "preview_charts": preview_charts,
    }

def list_archives() -> List[Dict[str, Any]]:
    root = get_data_dir() / "archive"
    if not root.exists():
        return []
    out: List[Dict[str, Any]] = []
    for f in sorted(root.rglob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            out.append({
                "strategy_id": d.get("strategy_id"),
                "strategy_name": d.get("strategy_name"),
                "version": d.get("version"),
                "window": d.get("window"),
                "archived_at": d.get("archived_at"),
                "summary": d.get("summary"),
                "size_kb": round(f.stat().st_size / 1024, 2),
                "path": str(f),
            })
        except Exception:
            continue
    return out
