from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .backtest_engine import (
    DEFAULT_BACKTEST_UNIVERSE,
    build_technical_annotations,
    fetch_klines_cached,
)
from .config import STUDIO_ROOT, get_data_dir, now_iso
from .ths_screener import screen_via_iwencai

STATE_FILE = STUDIO_ROOT / "config" / "studio_state.yaml"
STRATEGIES_DIR = STUDIO_ROOT / "strategies"

VALID_MOODS = ("强情绪", "分歧轮动", "退潮冰点")
VALID_PRESETS = ("strict", "balanced", "loose")
PRESET_LABELS = {"strict": "严控", "balanced": "默认", "loose": "放宽"}

PRESET_PARAMS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "limit-up-tight": {
        "strict":   {"label": "严控", "vol_ratio_max": 0.72, "amp5_max": 12.0, "pct_min": -2.5, "pct_max": 2.5, "stop_loss": -3.5},
        "balanced": {"label": "默认", "vol_ratio_max": 0.85, "amp5_max": 16.0, "pct_min": -3.0, "pct_max": 3.0, "stop_loss": -4.5},
        "loose":    {"label": "放宽", "vol_ratio_max": 1.05, "amp5_max": 21.0, "pct_min": -4.0, "pct_max": 4.5, "stop_loss": -5.5},
    },
    "ma-bull-breakout": {
        "strict":   {"label": "严控", "vol_ratio_min": 1.75, "pct_min": 3.5, "stop_loss": -4.0},
        "balanced": {"label": "默认", "vol_ratio_min": 1.35, "pct_min": 2.0, "stop_loss": -5.0},
        "loose":    {"label": "放宽", "vol_ratio_min": 1.10, "pct_min": 1.0, "stop_loss": -6.0},
    },
    "bottom-volume-rebound": {
        "strict":   {"label": "严控", "vol_ratio_max": 0.70, "ma_gap_max": 2.0, "stop_loss": -3.5},
        "balanced": {"label": "默认", "vol_ratio_max": 0.85, "ma_gap_max": 3.2, "stop_loss": -4.5},
        "loose":    {"label": "放宽", "vol_ratio_max": 1.00, "ma_gap_max": 4.8, "stop_loss": -5.5},
    },
}

def _parse_frontmatter(md_text: str) -> Tuple[Dict[str, Any], str]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", md_text, re.DOTALL)
    if not m:
        return {}, md_text
    return (yaml.safe_load(m.group(1)) or {}), m.group(2)

def _get_bars(symbol: str, limit: int = 120) -> List[Dict[str, Any]]:
    res = fetch_klines_cached(symbol, limit=limit)
    if isinstance(res, dict):
        return res.get("bars") or []
    return res or []

def _rehearsals_path() -> Path:
    p = get_data_dir() / "archive" / "rehearsals"
    p.mkdir(parents=True, exist_ok=True)
    return p / "rehearsals.json"

def studio_get_state() -> Dict[str, Any]:
    if not STATE_FILE.exists():
        default_state = {
            "market_mood": "分歧轮动",
            "active_strategy": "ma-bull-breakout",
            "active_preset": "balanced",
            "mode": "rehearsal_only",
            "core_strategies": ["limit-up-tight", "ma-bull-breakout", "bottom-volume-rebound"],
            "updated_at": now_iso(),
            "history": [],
        }
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(yaml.safe_dump(default_state, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return default_state
    data = yaml.safe_load(STATE_FILE.read_text(encoding="utf-8")) or {}
    data["active_preset_label"] = PRESET_LABELS.get(data.get("active_preset", "balanced"), "默认")
    return data

def studio_set_state(
    market_mood: Optional[str] = None,
    active_strategy: Optional[str] = None,
    active_preset: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    state = studio_get_state()
    state.pop("active_preset_label", None)

    if market_mood is not None:
        if market_mood not in VALID_MOODS:
            return {"ok": False, "error": f"无效 market_mood，可选: {list(VALID_MOODS)}"}
        state["market_mood"] = market_mood
    if active_strategy is not None:
        if not (STRATEGIES_DIR / active_strategy).exists():
            return {"ok": False, "error": f"策略不存在: {active_strategy}"}
        state["active_strategy"] = active_strategy
    if active_preset is not None:
        if active_preset not in VALID_PRESETS:
            return {"ok": False, "error": f"无效 active_preset，可选: {list(VALID_PRESETS)}"}
        state["active_preset"] = active_preset

    ts = now_iso()
    state["updated_at"] = ts
    hist = state.get("history") or []
    hist.append({
        "time": ts,
        "mood": state["market_mood"],
        "strategy": state["active_strategy"],
        "preset": state["active_preset"],
        "note": note or "更新运行态",
    })
    state["history"] = hist[-15:]
    STATE_FILE.write_text(yaml.safe_dump(state, allow_unicode=True, sort_keys=False), encoding="utf-8")
    state["active_preset_label"] = PRESET_LABELS.get(state["active_preset"], "默认")
    return {"ok": True, "state": {k: v for k, v in state.items() if k != "history"}}

def studio_context(strategy_id: Optional[str] = None, include_playbook: bool = True) -> Dict[str, Any]:
    state = studio_get_state()
    core_ids = list(state.get("core_strategies") or [])[:3]
    target_sid = strategy_id or state.get("active_strategy", "ma-bull-breakout")

    core_list: List[Dict[str, Any]] = []
    for sid in core_ids:
        md_path = STRATEGIES_DIR / sid / "strategy.md"
        meta = _parse_frontmatter(md_path.read_text(encoding="utf-8"))[0] if md_path.exists() else {}
        core_list.append({
            "id": sid,
            "name": meta.get("display_name", sid),
            "horizon": meta.get("horizon", "短线"),
            "mood_fit": meta.get("mood_fit", []),
            "active": sid == state.get("active_strategy"),
        })

    out: Dict[str, Any] = {
        "ok": True,
        "market_mood": state.get("market_mood"),
        "active_strategy": state.get("active_strategy"),
        "active_preset": state.get("active_preset"),
        "active_preset_label": state.get("active_preset_label"),
        "mode": state.get("mode", "rehearsal_only"),
        "core_strategies": core_list,
    }
    if include_playbook:
        md_path = STRATEGIES_DIR / target_sid / "strategy.md"
        if md_path.exists():
            out["playbook_strategy_id"] = target_sid
            out["playbook_md"] = md_path.read_text(encoding="utf-8")
        else:
            out["playbook_error"] = f"未找到 {target_sid}/strategy.md"
    return out

def market_screen(query: str, limit: int = 12) -> Dict[str, Any]:
    import urllib.request
    lim = max(1, min(limit, 30))
    try:
        url = "https://np-tjxg-g.eastmoney.com/api/smart-tag/stock/v3/pw/search-code"
        body = json.dumps({"keyWord": query, "pageSize": lim, "pageNo": 1, "fingerprint": "archo", "gids": [], "matchWord": "", "timestamp": str(int(time.time() * 1000)), "shareToGuba": False, "requestId": "archo", "needCorrect": True, "removedConditionIdList": [], "xcId": "", "ownSelectAll": False, "dxInfo": [], "extraCondition": ""}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        rows = (((data.get("data") or {}).get("result") or {}).get("dataList") or [])[:lim]
        stocks = [{"symbol": r.get("SECURITY_CODE", ""), "name": r.get("SECURITY_SHORT_NAME", ""), "price": r.get("NEWEST_PRICE"), "pct": r.get("CHG")} for r in rows if r.get("SECURITY_CODE")]
        if stocks:
            return {"ok": True, "source": "eastmoney_smart_tag", "count": len(stocks), "stocks": stocks}
    except Exception:
        pass
    res = screen_via_iwencai(query)
    stocks = (res.get("stocks") or [])[:lim]
    return {"ok": bool(res.get("ok")), "source": res.get("source", "iwencai"), "count": len(stocks), "stocks": stocks, "error": res.get("error")}

def market_get_kline_bundle(symbol: str, strategy_id: Optional[str] = None, tail_bars: int = 8) -> Dict[str, Any]:
    state = studio_get_state()
    sid = strategy_id or state.get("active_strategy", "ma-bull-breakout")
    sym = re.sub(r"\D", "", symbol)[:6]
    if len(sym) != 6:
        return {"ok": False, "error": f"无效股票代码: {symbol}"}

    bars = _get_bars(sym, limit=120)
    if not bars:
        return {"ok": False, "error": f"未获取到 {sym} 的日K数据"}

    _, summary = build_technical_annotations(bars, strategy_id=sid)
    latest = bars[-1]
    prev = bars[-2] if len(bars) >= 2 else latest
    vol5 = sum((b.get("amount") or b.get("volume") or 0) for b in bars[-6:-1]) / max(1, len(bars[-6:-1]))
    latest_vol = latest.get("amount") or latest.get("volume") or 0
    vol_ratio = round(latest_vol / vol5, 2) if vol5 > 0 else 1.0

                                                                                       
    n_tail = max(5, min(tail_bars, 20))
    compact_bars = [
        [b["date"], b["open"], b["high"], b["low"], b["close"], b.get("pct_chg")]
        for b in bars[-n_tail:]
    ]

    return {
        "ok": True,
        "symbol": sym,
        "date": latest["date"],
        "close": latest["close"],
        "pct": latest.get("pct_chg", round((latest["close"] / prev["close"] - 1) * 100, 2)),
        "vol_ratio": vol_ratio,
        "levels": summary,
        "bars_schema": ["date", "o", "h", "l", "c", "pct"],
        "recent_bars": compact_bars,
    }

def _evaluate_short_term_preset(
    strategy_id: str,
    preset: str = "balanced",
    sample_limit: int = 2,
) -> Dict[str, Any]:
    params = (PRESET_PARAMS.get(strategy_id) or {}).get(preset) or (PRESET_PARAMS.get(strategy_id) or {}).get("balanced") or {}
    stop_loss_pct = float(params.get("stop_loss", -4.5))

    signals: List[Dict[str, Any]] = []
    verified_stocks = 0
    date_min: Optional[str] = None
    date_max: Optional[str] = None

    for sym, name, _ in DEFAULT_BACKTEST_UNIVERSE:
        bars = _get_bars(sym, limit=120)
        if not bars or len(bars) < 35:
            continue
        verified_stocks += 1
        if date_min is None or bars[0]["date"] < date_min:
            date_min = bars[0]["date"]
        if date_max is None or bars[-1]["date"] > date_max:
            date_max = bars[-1]["date"]

        closes = [b["close"] for b in bars]
        highs = [b["high"] for b in bars]
        lows = [b["low"] for b in bars]
        vols = [b.get("amount") or b.get("volume") or 0.0 for b in bars]

        last_sig_idx = -99
        for i in range(25, len(bars)):
            if i - last_sig_idx < 5:
                continue
            b = bars[i]
            prev_c = closes[i - 1]
            pct = b.get("pct_chg")
            if pct is None:
                pct = round((b["close"] / prev_c - 1) * 100, 2) if prev_c > 0 else 0.0

            ma5 = sum(closes[i - 4:i + 1]) / 5
            ma10 = sum(closes[i - 9:i + 1]) / 10
            ma20 = sum(closes[i - 19:i + 1]) / 20
            vol5 = sum(vols[i - 5:i]) / 5 if i >= 5 else vols[i]
            vol_ratio = vols[i] / vol5 if vol5 > 0 else 1.0

            matched = False
            if strategy_id == "limit-up-tight":
                has_lu = any(
                    ((closes[j] / closes[j - 1] - 1) * 100 >= 9.7)
                    for j in range(max(1, i - 20), i - 1)
                    if closes[j - 1] > 0
                )
                h5, l5 = max(highs[i - 4:i + 1]), min(lows[i - 4:i + 1])
                amp5 = (h5 - l5) / l5 * 100 if l5 > 0 else 99.0
                if (
                    has_lu
                    and params["pct_min"] <= pct <= params["pct_max"]
                    and vol_ratio <= params["vol_ratio_max"]
                    and amp5 <= params["amp5_max"]
                    and b["close"] >= ma20 * 0.98
                ):
                    matched = True
            elif strategy_id == "ma-bull-breakout":
                prev20_high = max(highs[i - 20:i])
                if (
                    ma5 > ma10 > ma20
                    and b["close"] >= prev20_high * 0.995
                    and pct >= params["pct_min"]
                    and vol_ratio >= params["vol_ratio_min"]
                ):
                    matched = True
            elif strategy_id == "bottom-volume-rebound":
                ma_gap = abs(b["close"] - ma20) / ma20 * 100 if ma20 > 0 else 99.0
                if (
                    ma10 >= ma20 * 0.985
                    and ma_gap <= params["ma_gap_max"]
                    and vol_ratio <= params["vol_ratio_max"]
                    and b["close"] >= b["open"] * 0.995
                    and -2.0 <= pct <= 3.5
                ):
                    matched = True

            if not matched:
                continue

            last_sig_idx = i
            entry = b["close"]
            t1_prem = round((bars[i + 1]["high"] / entry - 1) * 100, 2) if i + 1 < len(bars) else None
            t3_ret = round((bars[i + 3]["close"] / entry - 1) * 100, 2) if i + 3 < len(bars) else None
            t5_ret = round((bars[i + 5]["close"] / entry - 1) * 100, 2) if i + 5 < len(bars) else None

            hit_sl = False
            if i + 1 < len(bars):
                min_low = min(bars[k]["low"] for k in range(i + 1, min(len(bars), i + 4)))
                hit_sl = (min_low / entry - 1) * 100 <= stop_loss_pct

            signals.append({
                "date": b["date"],
                "sym": sym,
                "name": name,
                "entry": entry,
                "t1_prem": t1_prem,
                "t3_ret": t3_ret,
                "sl": hit_sl,
            })

    signals.sort(key=lambda x: x["date"], reverse=True)
    t1_prems = [s["t1_prem"] for s in signals if s["t1_prem"] is not None]
    t3_rets = [s["t3_ret"] for s in signals if s["t3_ret"] is not None]
    sl_eval = [s for s in signals if s["t1_prem"] is not None]

    wins = [x for x in t3_rets if x > 0]
    losses = [abs(x) for x in t3_rets if x < 0]
    pl_ratio = round((sum(wins) / len(wins)) / (sum(losses) / len(losses)), 2) if (wins and losses) else (2.0 if wins else 0.0)

    return {
        "strategy_id": strategy_id,
        "preset": preset,
        "preset_label": PRESET_LABELS.get(preset, preset),
        "window": f"{date_min or ''}~{date_max or ''}",
        "stocks": verified_stocks,
        "signals": len(signals),
        "t1_prem_avg": round(sum(t1_prems) / len(t1_prems), 2) if t1_prems else 0.0,
        "t1_over_1pct": round(sum(1 for x in t1_prems if x >= 1.0) / len(t1_prems) * 100, 1) if t1_prems else 0.0,
        "t3_win_rate": round(sum(1 for x in t3_rets if x > 0) / len(t3_rets) * 100, 1) if t3_rets else 0.0,
        "t3_avg_ret": round(sum(t3_rets) / len(t3_rets), 2) if t3_rets else 0.0,
        "t3_pl_ratio": pl_ratio,
        "sl_hit_rate": round(sum(1 for s in sl_eval if s["sl"]) / len(sl_eval) * 100, 1) if sl_eval else 0.0,
        "samples": signals[:max(0, sample_limit)],
    }

def backtest_compare_core(sample_limit: int = 2) -> Dict[str, Any]:
    state = studio_get_state()
    mood = state.get("market_mood", "分歧轮动")
    core_ids = (state.get("core_strategies") or ["limit-up-tight", "ma-bull-breakout", "bottom-volume-rebound"])[:3]

    rows: List[Dict[str, Any]] = []
    for sid in core_ids:
        preset = state.get("active_preset", "balanced") if sid == state.get("active_strategy") else "balanced"
        m = _evaluate_short_term_preset(sid, preset=preset, sample_limit=sample_limit)
        md_path = STRATEGIES_DIR / sid / "strategy.md"
        meta = _parse_frontmatter(md_path.read_text(encoding="utf-8"))[0] if md_path.exists() else {}
        mood_fit = meta.get("mood_fit") or []
        score = round(
            m["t3_avg_ret"] * 2.0 + m["t1_prem_avg"] * 1.5 + (m["t3_win_rate"] - 45.0) * 0.15 + (3.0 if mood in mood_fit else 0.0),
            2,
        )
        rows.append({
            "display_name": meta.get("display_name", sid),
            "fits_mood": mood in mood_fit,
            "active": sid == state.get("active_strategy"),
            "score": score,
            **m,
        })

    rows.sort(key=lambda r: r["score"], reverse=True)
    best = rows[0] if rows else None

    payload = {
        "ok": True,
        "market_mood": mood,
        "active": f"{state.get('active_strategy')}:{state.get('active_preset')}",
        "recommended": best["strategy_id"] if best else None,
        "reason": (
            f"「{mood}」下 {best['display_name']} 最优（T+1冲高+{best['t1_prem_avg']}%，T+3胜率{best['t3_win_rate']}%，T+3均收益{best['t3_avg_ret']:+.2f}%）"
            if best else ""
        ),
        "rows": rows,
    }
    for r in rows:
        sp = STRATEGIES_DIR / r["strategy_id"] / "archive.json"
        if sp.parent.exists():
            sp.write_text(json.dumps(r, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    out_path = get_data_dir() / "archive" / "core_comparison_latest.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return payload

def backtest_compare_presets(strategy_id: Optional[str] = None, sample_limit: int = 2) -> Dict[str, Any]:
    state = studio_get_state()
    sid = strategy_id or state.get("active_strategy", "ma-bull-breakout")
    if sid not in PRESET_PARAMS:
        return {"ok": False, "error": f"策略 {sid} 未配置预设对比（仅支持核心策略: {list(PRESET_PARAMS.keys())}）"}

    results = [_evaluate_short_term_preset(sid, preset=p, sample_limit=sample_limit) for p in VALID_PRESETS]
    eligible = [r for r in results if r["signals"] >= 3] or results
    best = max(eligible, key=lambda r: (r["t3_avg_ret"] * 2 + r["t1_prem_avg"] - r["sl_hit_rate"] * 0.05))

    return {
        "ok": True,
        "strategy_id": sid,
        "current_preset": state.get("active_preset") if sid == state.get("active_strategy") else "balanced",
        "recommended_preset": best["preset"],
        "advice": (
            f"推荐「{best['preset_label']}({best['preset']})」：信号{best['signals']}次，"
            f"T+1冲高{best['t1_prem_avg']:+.2f}%，T+3胜率{best['t3_win_rate']}%，T+3均收益{best['t3_avg_ret']:+.2f}%，止损率{best['sl_hit_rate']}%"
        ),
        "presets": results,
    }

def rehearsal_save(
    symbol: str,
    name: str,
    trigger_cond: str,
    entry_zone: str,
    stop_loss: float,
    target_1: float,
    thesis: str,
    target_2: Optional[float] = None,
    strategy_id: Optional[str] = None,
    preset: Optional[str] = None,
    date: Optional[str] = None,
) -> Dict[str, Any]:
    state = studio_get_state()
    sid = strategy_id or state.get("active_strategy", "ma-bull-breakout")
    pr = preset or state.get("active_preset", "balanced")
    sym = re.sub(r"\D", "", symbol)[:6]

    bars = _get_bars(sym, limit=60)
    ref_date = date or (bars[-1]["date"] if bars else now_iso()[:10])
    matched_bar = next((b for b in bars if b["date"] == ref_date), None)
    ref_close = (matched_bar or (bars[-1] if bars else {})).get("close", 0.0)

    path = _rehearsals_path()
    records: List[Dict[str, Any]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    ticket_id = f"RH-{ref_date.replace('-', '')}-{sym}"
    ticket = {
        "id": ticket_id,
        "date": ref_date,
        "symbol": sym,
        "name": name,
        "strategy_id": sid,
        "preset": pr,
        "mood": state.get("market_mood", "分歧轮动"),
        "ref_close": ref_close,
        "trigger_cond": trigger_cond,
        "entry_zone": entry_zone,
        "stop_loss": round(float(stop_loss), 2),
        "target_1": round(float(target_1), 2),
        "target_2": round(float(target_2), 2) if target_2 is not None else None,
        "thesis": thesis,
        "status": "pending",
        "t1_prem": None,
        "t3_ret": None,
        "hit_sl": None,
    }
    records = [r for r in records if r.get("id") != ticket_id]
    records.insert(0, ticket)
    records = records[:100]
    path.write_text(json.dumps(records, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return {"ok": True, "ticket": ticket, "total": len(records)}

def rehearsal_settle() -> Dict[str, Any]:
    path = _rehearsals_path()
    if not path.exists():
        return {"ok": True, "settled_now": 0, "total": 0, "tickets": []}

    records: List[Dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    settled_now = 0
    for rec in records:
        bars = _get_bars(rec["symbol"], limit=60)
        if not bars:
            continue
        idx = next((i for i, b in enumerate(bars) if b["date"] == rec["date"]), None)
        if idx is None or idx + 1 >= len(bars):
            continue
        entry = rec.get("ref_close") or bars[idx]["close"]
        if not entry:
            continue

        rec["t1_prem"] = round((bars[idx + 1]["high"] / entry - 1) * 100, 2)
        min_low = min(bars[k]["low"] for k in range(idx + 1, min(len(bars), idx + 4)))
        rec["hit_sl"] = bool(min_low <= rec["stop_loss"])

        if idx + 3 < len(bars):
            rec["t3_ret"] = round((bars[idx + 3]["close"] / entry - 1) * 100, 2)
            if rec.get("status") != "settled":
                rec["status"] = "settled"
                settled_now += 1
        else:
            rec["status"] = "tracking_t1"

    path.write_text(json.dumps(records, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return {"ok": True, "settled_now": settled_now, "total": len(records), "tickets": records[:8]}

def get_studio_ui_snapshot() -> Dict[str, Any]:
    ctx = studio_context(include_playbook=False)
    core_cmp = backtest_compare_core(sample_limit=4)
    all_presets = {
        c["id"]: backtest_compare_presets(c["id"], sample_limit=2)
        for c in ctx.get("core_strategies", [])
        if c["id"] in PRESET_PARAMS
    }
    rehearsals = rehearsal_settle().get("tickets", [])

                                                                                
    symbols_needed: List[Tuple[str, str, str]] = []
    seen = set()
    for t in rehearsals:
        if t["symbol"] not in seen:
            seen.add(t["symbol"])
            symbols_needed.append((t["symbol"], t["name"], t["strategy_id"]))
    for row in core_cmp.get("rows", []):
        for s in row.get("samples", []):
            if s["sym"] not in seen:
                seen.add(s["sym"])
                symbols_needed.append((s["sym"], s["name"], row["strategy_id"]))

    charts: Dict[str, Any] = {}
    for sym, name, sid in symbols_needed[:10]:
        bars = _get_bars(sym, limit=90)
        if not bars:
            continue
        ann, summary = build_technical_annotations(bars, strategy_id=sid)
        charts[sym] = {
            "symbol": sym,
            "name": name,
            "strategy_id": sid,
            "bars": bars,
            "annotations": ann,
            "summary": summary,
        }

    return {
        "ok": True,
        "state": ctx,
        "core_comparison": core_cmp,
        "all_presets": all_presets,
        "rehearsals": rehearsals,
        "charts": charts,
    }
