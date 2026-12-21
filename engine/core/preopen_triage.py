"""Pre-open 15-minute (09:15-09:30) auction list analysis & absolute-number battle card generator.

Uses dual free read-only quote snapshot sources (Tencent batch quote primary + Eastmoney snapshot fallback).
Strictly read-only; missing quotes are marked `未获取` and never fabricated or replaced with 0.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import requests

from .config import now_iso


def _normalize_symbol(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    return digits[-6:] if len(digits) >= 6 else digits


def _tx_code(symbol: str) -> str:
    sym = _normalize_symbol(symbol)
    return f"sh{sym}" if sym.startswith(("6", "9")) else f"sz{sym}"


def _em_secid(symbol: str) -> str:
    sym = _normalize_symbol(symbol)
    return f"1.{sym}" if sym.startswith(("6", "9")) else f"0.{sym}"


def fetch_quotes_tencent(symbols: List[str], timeout: int = 6) -> Dict[str, Dict[str, Any]]:
    """Batch-fetch read-only real-time/auction snapshots via Tencent Finance (`qt.gtimg.cn`)."""
    clean = [_normalize_symbol(s) for s in symbols if len(_normalize_symbol(s)) == 6]
    if not clean:
        return {}
    codes = ",".join(_tx_code(s) for s in clean)
    url = f"https://qt.gtimg.cn/q={codes}"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    out: Dict[str, Dict[str, Any]] = {}
    try:
        resp = requests.get(url, headers=headers, proxies={"http": None, "https": None}, timeout=timeout)
        resp.raise_for_status()
        resp.encoding = "gbk"
        for line in resp.text.splitlines():
            m = re.search(r'v_(?:sh|sz)(\d{6})="([^"]+)"', line)
            if not m:
                continue
            sym = m.group(1)
            parts = m.group(2).split("~")
            if len(parts) < 40:
                continue
            def _f(idx: int) -> Optional[float]:
                try:
                    v = float(parts[idx])
                    return v if v > 0 else None
                except Exception:
                    return None
            prev_close = _f(4)
            price = _f(3)
            open_p = _f(5)
            # During 09:15-09:25 call auction, open_p or price reflects indicative auction price
            ref_p = open_p or price
            if not prev_close or not ref_p:
                continue
            open_pct = round((ref_p / prev_close - 1) * 100, 2)
            # parts[37] is amount in 万元 on Tencent quote
            amt_wan = _f(37)
            amt_yi = round(amt_wan / 10000.0, 3) if amt_wan is not None else None
            quote_time = parts[30] if len(parts) > 30 else ""
            if len(quote_time) == 14:
                quote_time = f"{quote_time[:4]}-{quote_time[4:6]}-{quote_time[6:8]} {quote_time[8:10]}:{quote_time[10:12]}:{quote_time[12:14]}"
            out[sym] = {
                "ok": True,
                "symbol": sym,
                "name": parts[1].strip(),
                "prev_close": prev_close,
                "open_price": open_p,
                "latest_price": price or ref_p,
                "open_pct": open_pct,
                "amount_yi": amt_yi,
                "turnover_pct": _f(38),
                "quote_time": quote_time or now_iso(),
                "source": "腾讯公开行情(只读)",
            }
    except Exception:
        return {}
    return out


def fetch_quote_eastmoney(symbol: str, timeout: int = 6) -> Optional[Dict[str, Any]]:
    """Fallback single-stock snapshot via Eastmoney (`push2.eastmoney.com`)."""
    sym = _normalize_symbol(symbol)
    url = "https://push2.eastmoney.com/api/qt/stock/get"
    params = {
        "secid": _em_secid(sym),
        "fields": "f43,f46,f48,f57,f58,f60,f168,f170",
    }
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
    try:
        r = requests.get(url, params=params, headers=headers, proxies={"http": None, "https": None}, timeout=timeout)
        r.raise_for_status()
        d = (r.json() or {}).get("data") or {}
        if not d:
            return None
        def _p(val: Any, div: float = 100.0) -> Optional[float]:
            if val is None or val == "-":
                return None
            try:
                v = float(val) / div
                return round(v, 2) if v > 0 else None
            except Exception:
                return None
        prev_close = _p(d.get("f60"))
        price = _p(d.get("f43"))
        open_p = _p(d.get("f46"))
        ref_p = open_p or price
        if not prev_close or not ref_p:
            return None
        amt_raw = d.get("f48")
        amt_yi = round(float(amt_raw) / 1e8, 3) if isinstance(amt_raw, (int, float)) and amt_raw > 0 else None
        return {
            "ok": True,
            "symbol": sym,
            "name": str(d.get("f58") or sym),
            "prev_close": prev_close,
            "open_price": open_p,
            "latest_price": price or ref_p,
            "open_pct": round((ref_p / prev_close - 1) * 100, 2),
            "amount_yi": amt_yi,
            "turnover_pct": _p(d.get("f168")),
            "quote_time": now_iso(),
            "source": "东财公开行情(只读)",
        }
    except Exception:
        return None


def fetch_dual_source_quotes(symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """Fetch snapshots from Tencent batch API first, falling back to Eastmoney for any missing symbol."""
    quotes = fetch_quotes_tencent(symbols)
    for raw in symbols:
        sym = _normalize_symbol(raw)
        if sym and sym not in quotes:
            fb = fetch_quote_eastmoney(sym)
            if fb:
                quotes[sym] = fb
    return quotes


def evaluate_preopen_triage(
    candidates: List[Dict[str, Any]],
    quotes: Dict[str, Dict[str, Any]],
    rules: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Analyze focus stocks during the 15 minutes before open (09:15-09:30) and immediately drop unfit ones."""
    r = rules or {}
    min_open_pct = float(r.get("min_open_pct", -3.0))
    max_open_pct = float(r.get("max_open_pct", 8.5))
    morning_vol_ratio = float(r.get("min_morning_vol_ratio_to_prev_day", 0.35))

    focus_list = [c for c in candidates if c.get("decision") == "入选"]
    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    unverified: List[Dict[str, Any]] = []
    by_symbol: Dict[str, Dict[str, Any]] = {}

    for c in focus_list:
        sym = c["symbol"]
        name = c.get("name") or sym
        watch = {w["role"]: float(w["price"]) for w in (c.get("watch_lines") or []) if w.get("price") is not None}
        brk = watch.get("breakout")
        sup = watch.get("support")
        stp = watch.get("stop_loss")
        prev_amt_yi = (c.get("metrics") or {}).get("latest_amount_yi")
        target_15m_amt_yi = round(prev_amt_yi * morning_vol_ratio, 2) if prev_amt_yi else None

        battle_card = {
            "breakout_alert_price": brk,
            "support_price": sup,
            "stop_alert_price": stp,
            "prev_day_amount_yi": prev_amt_yi,
            "target_15m_amount_yi": target_15m_amt_yi,
            "alert_copy_text": (
                f"{name}({sym}) 突破预警>={brk:.2f} | 破位预警<={stp:.2f}"
                + (f" | 前15分达标额>={target_15m_amt_yi:.2f}亿" if target_15m_amt_yi else "")
                if (brk and stp)
                else f"{name}({sym}) 待补关键价位"
            ),
        }

        q = quotes.get(sym)
        if not q or not q.get("ok"):
            item = {
                "symbol": sym,
                "name": name,
                "triage_status": "待核实",
                "triage_code": "unverified",
                "reason": "未获取到竞价/开盘快照（不猜测，请在同花顺人工核对竞价）",
                "quote": None,
                "battle_card": battle_card,
            }
            unverified.append(item)
            by_symbol[sym] = item
            continue

        open_p = q.get("open_price") or q.get("latest_price")
        open_pct = q.get("open_pct")
        drop_reasons: List[str] = []

        if stp is not None and open_p is not None and open_p < stp:
            drop_reasons.append(f"竞价/开盘价 {open_p:.2f} 直接跌破防守位 {stp:.2f}")
        if open_pct is not None and open_pct < min_open_pct:
            drop_reasons.append(f"大幅低开 {open_pct:+.2f}% < 容忍下限 {min_open_pct:+.1f}%（承接不及预期）")
        if open_pct is not None and open_pct >= max_open_pct:
            drop_reasons.append(f"过度一致高开 {open_pct:+.2f}% >= {max_open_pct:+.1f}%（盈亏比差/谨防炸板）")

        if drop_reasons:
            item = {
                "symbol": sym,
                "name": name,
                "triage_status": "直接挂掉",
                "triage_code": "dropped",
                "reason": "；".join(drop_reasons),
                "quote": q,
                "battle_card": battle_card,
            }
            dropped.append(item)
            by_symbol[sym] = item
        else:
            strength = "高开偏强" if (open_pct is not None and open_pct >= 1.5) else "平开承接正常"
            item = {
                "symbol": sym,
                "name": name,
                "triage_status": "保留作战",
                "triage_code": "kept",
                "reason": f"竞价 {open_pct:+.2f}%（{open_p:.2f}），{strength}，按绝对数字作战卡跟踪",
                "quote": q,
                "battle_card": battle_card,
            }
            kept.append(item)
            by_symbol[sym] = item

    kept.sort(key=lambda x: (x["quote"] or {}).get("open_pct") or -99, reverse=True)
    return {
        "ok": True,
        "evaluated_at": now_iso(),
        "total_focus": len(focus_list),
        "kept_count": len(kept),
        "dropped_count": len(dropped),
        "unverified_count": len(unverified),
        "kept": kept,
        "dropped": dropped,
        "unverified": unverified,
        "by_symbol": by_symbol,
    }
