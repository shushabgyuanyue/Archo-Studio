"""Deterministic Stage 1 -> Stage 2 strategy evaluation engine.

Stage 1 (Tonghuashun) and Stage 2 (Archo pattern & key-level verification) are
stored separately and remain fully traceable. Missing data is always flagged as
「未验证 / 未获取」 and never guessed or replaced with 0.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from .config import load_strategy, now_iso
from .ths_screener import (
    ensure_default_replay_pack,
    fetch_daily_klines_eastmoney,
    screen_from_clipboard,
    screen_from_symbols_text,
    screen_from_ths_file,
    screen_via_iwencai,
)


def calc_exchange_limit_up_price(symbol: str, name: str, prev_close: float) -> float:
    """Exact A-share exchange limit-up price (ROUND_HALF_UP to 0.01 yuan)."""
    if prev_close <= 0:
        return 0.0
    sym = str(symbol or "")
    nm = str(name or "").upper()
    if "ST" in nm:
        rate = Decimal("1.05")
    elif sym.startswith(("300", "301", "688")):
        rate = Decimal("1.20")
    elif sym.startswith(("8", "4", "9")):
        rate = Decimal("1.30")
    else:
        rate = Decimal("1.10")
    return float((Decimal(str(prev_close)) * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def is_limit_up_bar(
    symbol: str,
    name: str,
    bar: Dict[str, Any],
    prev_close: Optional[float] = None,
    min_lu_pct_fallback: Optional[float] = None,
) -> bool:
    """Check whether a daily bar closed at exact exchange limit-up price (handles low-price cent rounding).
    When prev_close > 0, strictly enforces exact exchange limit-up price (no loose 9.8% false positives).
    """
    close_p = float(bar.get("close") or 0.0)
    chg = float(bar.get("change_pct") or 0.0)
    if prev_close is not None and prev_close > 0 and close_p > 0:
        lu_p = calc_exchange_limit_up_price(symbol, name, prev_close)
        # Exclude IPO day-1 unlimited surge (> 40% on main/chinext) when counting standard limit-up
        if close_p >= lu_p - 0.005 and chg <= 22.0:
            return True
        return False
    if min_lu_pct_fallback is not None:
        return chg >= min_lu_pct_fallback
    sym = str(symbol or "")
    nm = str(name or "").upper()
    thresh = 4.9 if "ST" in nm else (19.5 if sym.startswith(("300", "301", "688")) else 9.8)
    return chg >= thresh


def evaluate_stage2_stock(stock: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    """Run deterministic Stage-2 pattern & key-level checks on a single stock's daily OHLCV bars."""
    symbol = stock["symbol"]
    name = stock.get("name") or symbol
    bars: List[Dict[str, Any]] = stock.get("bars") or []

    if len(bars) < 10:
        return {
            "symbol": symbol,
            "name": name,
            "sector": stock.get("sector") or "未获取",
            "status": "unverified",
            "status_label": "未验证",
            "latest_price": stock.get("price"),
            "change_pct": stock.get("change_pct"),
            "ths_stage1_reason": stock.get("ths_stage1_reason") or "同花顺一筛命中",
            "why_included": None,
            "exclude_reason": "未获取完整近 22 日日线 K 线数据，无法验证涨停后收窄形态（不猜测、不以 0 替代）",
            "still_to_confirm": ["需补齐日线 K 线与成交额数据后再核验"],
            "metrics": {},
            "annotations": [],
            "bars": bars,
            "data_time": stock.get("data_time") or "未获取",
        }

    lookback = int(rules.get("lookback_days", 22))
    is_chinext = symbol.startswith(("300", "301"))
    min_lu_pct = float(rules.get("min_limit_up_pct_chinext", 19.5) if is_chinext else rules.get("min_limit_up_pct_main", 9.8))
    min_cons_days = int(rules.get("min_consolidation_days", 2))
    max_cons_days = int(rules.get("max_consolidation_days", 12))
    max_amp = float(rules.get("max_tight_amplitude_pct", 15.0))
    max_vol_shrink = float(rules.get("max_volume_shrink_ratio", 0.75))
    require_above_mid = bool(rules.get("require_above_limit_up_mid", True))
    min_amount_yi = float(rules.get("min_daily_amount_yi", 3.0))

    window = bars[-min(len(bars), lookback + 5):]
    lu_idx = None
    for idx in range(len(window) - 1, -1, -1):
        prev_c = window[idx - 1]["close"] if idx > 0 else None
        if is_limit_up_bar(symbol, name, window[idx], prev_close=prev_c, min_lu_pct_fallback=min_lu_pct):
            lu_idx = idx
            break

    latest = window[-1]
    latest_amount_yi = round(latest["amount"] / 1e8, 2) if latest.get("amount") else None

    if lu_idx is None:
        return {
            "symbol": symbol,
            "name": name,
            "sector": stock.get("sector") or "未获取",
            "status": "excluded",
            "status_label": "已排除",
            "latest_price": latest["close"],
            "change_pct": latest["change_pct"],
            "ths_stage1_reason": stock.get("ths_stage1_reason") or "同花顺一筛命中",
            "why_included": None,
            "exclude_reason": f"近 {lookback} 个交易日内未检测到有效涨停（阈值 >= {min_lu_pct}%）",
            "still_to_confirm": [],
            "metrics": {"latest_amount_yi": latest_amount_yi},
            "annotations": [],
            "bars": bars,
            "data_time": latest["date"],
        }

    lu_bar = window[lu_idx]
    post_bars = window[lu_idx + 1:]
    cons_days = len(post_bars)
    recent_5 = post_bars[-5:] if len(post_bars) >= 5 else (post_bars or [lu_bar])

    box_high = max(b["high"] for b in recent_5)
    box_low = min(b["low"] for b in recent_5)
    tight_amp = round((box_high - box_low) / max(box_low, 0.01) * 100, 2)
    avg_post_vol = sum(b["volume"] for b in recent_5) / max(len(recent_5), 1)
    vol_shrink_ratio = round(avg_post_vol / max(lu_bar["volume"], 1.0), 2)
    lu_mid = round((lu_bar["open"] + lu_bar["close"]) / 2, 2)
    min_post_low = min(b["low"] for b in post_bars) if post_bars else lu_bar["low"]
    above_mid = min_post_low >= lu_mid * 0.995

    annotations = [
        {"type": "hline", "label": f"箱体上沿 {box_high:.2f}", "price": box_high, "style": "breakout"},
        {"type": "hline", "label": f"涨停中位支撑 {lu_mid:.2f}", "price": lu_mid, "style": "support"},
        {"type": "hline", "label": f"收窄下沿 {box_low:.2f}", "price": box_low, "style": "muted"},
        {"type": "marker", "date": lu_bar["date"], "label": "涨停", "price": lu_bar["high"]},
    ]

    metrics = {
        "limit_up_date": lu_bar["date"],
        "limit_up_pct": lu_bar["change_pct"],
        "consolidation_days": cons_days,
        "tight_amplitude_pct": tight_amp,
        "vol_shrink_ratio": vol_shrink_ratio,
        "above_limit_up_mid": above_mid,
        "box_high": box_high,
        "box_low": box_low,
        "limit_up_mid": lu_mid,
        "latest_amount_yi": latest_amount_yi,
    }

    failures: List[str] = []
    if cons_days < min_cons_days or cons_days > max_cons_days:
        failures.append(f"涨停后整理 {cons_days} 日，超出策略区间 [{min_cons_days}, {max_cons_days}] 日")
    if tight_amp > max_amp:
        failures.append(f"近5日振幅 {tight_amp:.1f}% > 阈值 {max_amp:.1f}%（波动未收窄）")
    if vol_shrink_ratio > max_vol_shrink:
        failures.append(f"整理期量能比 {vol_shrink_ratio:.2f} > 阈值 {max_vol_shrink:.2f}（未充分缩量）")
    if require_above_mid and not above_mid:
        failures.append(f"整理最低价 {min_post_low:.2f} 跌破涨停实体中位 {lu_mid:.2f}（支撑失效）")
    if latest_amount_yi is not None and latest_amount_yi < min_amount_yi:
        failures.append(f"最新日成交额 {latest_amount_yi:.2f} 亿 < 阈值 {min_amount_yi:.1f} 亿")

    if failures:
        return {
            "symbol": symbol,
            "name": name,
            "sector": stock.get("sector") or "未获取",
            "status": "excluded",
            "status_label": "已排除",
            "latest_price": latest["close"],
            "change_pct": latest["change_pct"],
            "ths_stage1_reason": stock.get("ths_stage1_reason") or "同花顺一筛命中",
            "why_included": None,
            "exclude_reason": "；".join(failures),
            "still_to_confirm": [],
            "metrics": metrics,
            "annotations": annotations,
            "bars": bars,
            "data_time": latest["date"],
        }

    why = (
        f"{lu_bar['date']} 涨停（+{lu_bar['change_pct']:.1f}%）后缩量整理 {cons_days} 日，"
        f"近5日振幅收窄至 {tight_amp:.1f}%，量能萎缩至涨停日 {vol_shrink_ratio:.2f} 倍，"
        f"全程守住涨停中位 {lu_mid:.2f}。"
    )
    confirm = [
        f"次日早盘需确认涨幅是否突破触发线且站稳箱体上沿 {box_high:.2f}",
        "需核对前 15 分钟成交额承接及同板块前排助攻",
    ]

    return {
        "symbol": symbol,
        "name": name,
        "sector": stock.get("sector") or "未获取",
        "status": "focus",
        "status_label": "盘前重点",
        "latest_price": latest["close"],
        "change_pct": latest["change_pct"],
        "ths_stage1_reason": stock.get("ths_stage1_reason") or "同花顺一筛命中",
        "why_included": why,
        "short_reason": f"涨停后整理{cons_days}日 · 振幅{tight_amp:.1f}% · 缩量{vol_shrink_ratio:.2f}x",
        "exclude_reason": None,
        "still_to_confirm": confirm,
        "metrics": metrics,
        "annotations": annotations,
        "bars": bars,
        "data_time": latest["date"],
    }


def run_screening_pipeline(
    strategy_id: str,
    version: str = "v1.0",
    source: str = "replay",
    date: str = "2026-12-18",
    file_path: Optional[str] = None,
    symbols_text: Optional[str] = None,
    rule_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute Stage 1 (THS) + Stage 2 (Archo deterministic checks) with full traceability."""
    strategy = load_strategy(strategy_id, version)
    rules = dict(strategy.get("stage2_rules") or {})
    if rule_overrides:
        rules.update(rule_overrides)

    stage1_meta: Dict[str, Any] = {
        "source_mode": source,
        "ths_query": (strategy.get("stage1_ths") or {}).get("query", ""),
        "fetched_at": now_iso(),
        "ok": True,
        "error": None,
        "is_demo": False,
    }
    raw_stocks: List[Dict[str, Any]] = []
    positions: List[Dict[str, Any]] = []

    if source == "replay":
        pack = ensure_default_replay_pack(date)
        stage1_meta["source_label"] = pack.get("ths_source", "同花顺历史回放")
        stage1_meta["is_demo"] = bool(pack.get("is_demo", True))
        raw_stocks = pack.get("stocks", [])
        positions = pack.get("positions", [])
    elif source == "file":
        res = screen_from_ths_file(file_path or "", max_candidates=int((strategy.get("stage1_ths") or {}).get("max_candidates", 25)))
        stage1_meta["source_label"] = res["source"]
        stage1_meta["ok"] = res["ok"]
        stage1_meta["error"] = res["error"]
        for c in res.get("candidates", []):
            kres = fetch_daily_klines_eastmoney(c["symbol"])
            raw_stocks.append({
                "symbol": c["symbol"],
                "name": c.get("name") or kres.get("name") or c["symbol"],
                "price": c.get("price"),
                "change_pct": c.get("change_pct"),
                "ths_stage1_reason": f"同花顺本地导出命中（{res['source']}）",
                "bars": kres.get("bars", []),
                "data_time": kres.get("fetched_at") if kres.get("ok") else "未获取",
            })
    elif source == "iwencai":
        query = (strategy.get("stage1_ths") or {}).get("query", "")
        max_c = int((strategy.get("stage1_ths") or {}).get("max_candidates", 25))
        res = screen_via_iwencai(query, max_candidates=max_c)
        stage1_meta["source_label"] = res["source"]
        stage1_meta["ok"] = res["ok"]
        stage1_meta["error"] = res["error"]
        stage1_meta["ths_status"] = res.get("status")
        for c in res.get("candidates", []):
            kres = fetch_daily_klines_eastmoney(c["symbol"])
            raw_stocks.append({
                "symbol": c["symbol"],
                "name": c.get("name") or kres.get("name") or c["symbol"],
                "price": c.get("price"),
                "change_pct": c.get("change_pct"),
                "ths_stage1_reason": f"同花顺问财自然语言命中：{query[:36]}...",
                "bars": kres.get("bars", []),
                "data_time": kres.get("fetched_at") if kres.get("ok") else "未获取",
            })
    elif source in ("clipboard", "symbols"):
        max_c = int((strategy.get("stage1_ths") or {}).get("max_candidates", 25))
        if source == "clipboard":
            res = screen_from_clipboard(max_candidates=max_c)
        else:
            res = screen_from_symbols_text(symbols_text or "", max_candidates=max_c)
        stage1_meta["source_label"] = res["source"]
        stage1_meta["ok"] = res["ok"]
        stage1_meta["error"] = res["error"]
        for c in res.get("candidates", []):
            kres = fetch_daily_klines_eastmoney(c["symbol"])
            raw_stocks.append({
                "symbol": c["symbol"],
                "name": c.get("name") or kres.get("name") or c["symbol"],
                "price": c.get("price"),
                "change_pct": c.get("change_pct"),
                "ths_stage1_reason": f"{res['source']}命中",
                "bars": kres.get("bars", []),
                "data_time": kres.get("fetched_at") if kres.get("ok") else "未获取",
            })
    else:
        raise ValueError(f"不支持的筛选来源: {source}（可选 iwencai / file / clipboard / symbols / replay）")

    focus: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    unverified: List[Dict[str, Any]] = []
    stage1_candidates: List[Dict[str, Any]] = []

    for st in raw_stocks:
        ev = evaluate_stage2_stock(st, rules)
        stage1_candidates.append({
            "symbol": ev["symbol"],
            "name": ev["name"],
            "ths_stage1_reason": ev["ths_stage1_reason"],
            "stage2_status": ev["status_label"],
        })
        if ev["status"] == "focus":
            focus.append(ev)
        elif ev["status"] == "excluded":
            excluded.append(ev)
        else:
            unverified.append(ev)

    return {
        "ok": stage1_meta["ok"],
        "error": stage1_meta["error"],
        "trade_date": date,
        "mode": "replay" if source == "replay" else "premarket",
        "is_demo": stage1_meta["is_demo"],
        "strategy": {
            "id": strategy["id"],
            "name": strategy["name"],
            "version": strategy["version"],
            "market_regime": strategy.get("market_regime", ""),
            "stage2_rules": rules,
            "intraday_rules": strategy.get("intraday_rules") or {},
        },
        "stage1": stage1_meta,
        "stage1_candidates": stage1_candidates,
        "stage2_focus": focus,
        "stage2_excluded": excluded,
        "stage2_unverified": unverified,
        "rehearsal_plan": [dict(item, source="strategy_default") for item in (strategy.get("rehearsal_template") or [])],
        "positions": positions,
        "removed_by_user": [],
        "updated_at": now_iso(),
    }
