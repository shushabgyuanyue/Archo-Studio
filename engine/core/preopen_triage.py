"""Pre-open 15-minute (09:15-09:30) auction list analysis & absolute-number battle card generator.

Uses dual free read-only quote snapshot sources (Tencent batch quote primary + Eastmoney snapshot fallback).
Strictly read-only; missing quotes are marked `未获取` and never fabricated or replaced with 0.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from .config import now_iso
from .local_kline_store import get_kline_db_path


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
            cur_p = price or ref_p
            change_pct = round((cur_p / prev_close - 1) * 100, 2)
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
                "latest_price": cur_p,
                "open_pct": open_pct,
                "change_pct": change_pct,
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


def _detect_session_phase(quote_time: Optional[str]) -> Dict[str, Any]:
    """Classify quote timestamp honestly so closed-market snapshots are never mistaken for live auction."""
    qt = str(quote_time or "").strip()
    m = re.search(r"(\d{2}):(\d{2})", qt)
    if not m:
        return {"code": "unknown", "label": "时间未确认", "is_live_window": False}
    hh, mm = int(m.group(1)), int(m.group(2))
    mins = hh * 60 + mm
    if 9 * 60 + 15 <= mins < 9 * 60 + 30:
        return {"code": "call_auction", "label": "09:15–09:30 集合竞价实时", "is_live_window": True}
    if (9 * 60 + 30 <= mins <= 11 * 60 + 30) or (13 * 60 <= mins <= 15 * 60):
        return {"code": "intraday", "label": "盘中实时快照", "is_live_window": True}
    return {"code": "closed_snapshot", "label": "收盘后快照（非09:15实时竞价，仅供复盘演练）", "is_live_window": False}


def load_universe_meta_readonly(data_dir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Load non-ST Main+ChiNext symbols, sectors, and latest daily amount (亿元) from local SQLite."""
    db_path = get_kline_db_path(data_dir)
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT s.symbol, s.name, s.market, s.sector,
                   (SELECT b.amount FROM daily_bars b WHERE b.symbol = s.symbol ORDER BY b.trade_date DESC LIMIT 1) AS prev_amount
            FROM stocks s
            WHERE s.is_st = 0 AND s.market IN ('main', 'chinext')
            """
        ).fetchall()
    finally:
        conn.close()
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        amt = r["prev_amount"]
        out[r["symbol"]] = {
            "name": r["name"],
            "market": r["market"],
            "sector": r["sector"] or "未分类",
            "prev_amount_yi": round(float(amt) / 1e8, 3) if amt and float(amt) > 0 else None,
        }
    return out


_CATALYST_BOOST_KW = (
    "涨停", "异动", "飙", "引爆", "暴涨", "大涨", "催化", "主力", "资金", "净流入",
    "芯片", "AI", "人工智能", "算力", "网络安全", "机器人", "华为", "量子", "低空",
    "中标", "订单", "合同", "签约", "收购", "并购", "重组", "增持", "回购", "业绩",
    "预增", "扭亏", "获批", "工信部", "突破", "调研", "龙头", "概念", "新产品", "成立",
)
_BOILERPLATE_PENALTY_KW = (
    "章程", "工作细则", "管理制度", "法律意见书", "独立董事", "监事会", "保荐机构",
    "募集资金", "股东大会通知", "议事规则", "融资净卖出", "融券",
)


def _score_catalyst_headline(title: str, stock_name: str = "") -> tuple[int, str]:
    t = title or ""
    score = 0
    if stock_name and stock_name in t:
        score += 6
    hit_catalyst = False
    for kw in _CATALYST_BOOST_KW:
        if kw in t:
            score += 4
            hit_catalyst = True
    for bad in _BOILERPLATE_PENALTY_KW:
        if bad in t:
            score -= 8
    tag = "异动催化" if (hit_catalyst and score >= 8) else ("个股动态" if (stock_name and stock_name in t) else "板块催化")
    return score, tag


def fetch_stock_news_batch(
    symbols: List[str],
    name_map: Optional[Dict[str, str]] = None,
    limit_per_stock: int = 3,
    timeout: int = 5,
) -> Dict[str, List[Dict[str, Any]]]:
    """Fetch top-3 anomaly-relevant stock-specific news & key announcements per symbol (zero generic macro noise)."""
    clean = []
    seen = set()
    for s in symbols:
        sym = _normalize_symbol(s)
        if len(sym) == 6 and sym not in seen:
            seen.add(sym)
            clean.append(sym)
    clean = clean[:20]
    if not clean:
        return {}

    nmap = name_map or {}
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    no_proxy = {"http": None, "https": None}

    def _one(sym: str) -> tuple[str, List[Dict[str, Any]]]:
        code = _tx_code(sym)
        sname = nmap.get(sym, "")
        candidates: List[Dict[str, Any]] = []

        # 1. Tencent stock-specific news feed (directly tied to stock & its surging sector catalyst)
        try:
            r = requests.get(
                "https://proxy.finance.qq.com/ifzqgtimg/appstock/news/info/search",
                params={"symbol": code, "type": 2, "n": 8, "page": 1},
                headers=headers,
                proxies=no_proxy,
                timeout=timeout,
            )
            if r.status_code == 200:
                rows = (((r.json() or {}).get("data") or {}).get("data") or [])
                for it in rows:
                    title = str(it.get("title") or "").strip()
                    if not title:
                        continue
                    sc, tag = _score_catalyst_headline(title, sname)
                    if sc < 0:
                        continue
                    t_raw = str(it.get("time") or "")
                    candidates.append({
                        "time": t_raw[5:16] if len(t_raw) >= 16 else t_raw,
                        "title": title[:68],
                        "url": str(it.get("url") or ""),
                        "source": str(it.get("src") or "个股资讯"),
                        "tag": tag,
                        "_score": sc,
                        "_sort_t": t_raw,
                    })
        except Exception:
            pass

        # 2. Eastmoney official exchange announcements (only high-signal non-boilerplate ones)
        try:
            r2 = requests.get(
                "https://np-anotice-stock.eastmoney.com/api/security/ann",
                params={"page_size": 5, "page_index": 1, "ann_type": "A", "stock_list": sym},
                headers=headers,
                proxies=no_proxy,
                timeout=timeout,
            )
            if r2.status_code == 200:
                rows2 = (((r2.json() or {}).get("data") or {}).get("list") or [])
                for it in rows2:
                    title = str(it.get("title") or "").strip()
                    if not title:
                        continue
                    sc, _ = _score_catalyst_headline(title, sname)
                    if sc < 4:
                        continue
                    dt_raw = str(it.get("notice_date") or "")[:10]
                    art_code = str(it.get("art_code") or "")
                    candidates.append({
                        "time": dt_raw[5:] if len(dt_raw) >= 10 else dt_raw,
                        "title": title[:68],
                        "url": f"https://data.eastmoney.com/notices/detail/{sym}/{art_code}.html" if art_code else "",
                        "source": "交易所公告",
                        "tag": "重要公告",
                        "_score": sc + 1,
                        "_sort_t": dt_raw,
                    })
        except Exception:
            pass

        # Deduplicate by title prefix; prioritize TODAY's live catalysts first, then relevance score & recency
        today_md = datetime.now().strftime("%m-%d")
        deduped = []
        seen_t = set()
        candidates.sort(
            key=lambda x: (1 if today_md in (x.get("time") or "") else 0, x["_score"], x["_sort_t"]),
            reverse=True,
        )
        for c in candidates:
            key = c["title"][:18]
            if key in seen_t:
                continue
            seen_t.add(key)
            deduped.append({k: v for k, v in c.items() if not k.startswith("_")})
            if len(deduped) >= limit_per_stock:
                break
        return sym, deduped

    out: Dict[str, List[Dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(_one, s) for s in clean]
        for fut in as_completed(futs):
            sym, items = fut.result()
            if items:
                out[sym] = items
    return out


def fetch_quotes_tencent_chunked(
    symbols: List[str],
    chunk_size: int = 100,
    timeout: int = 6,
    workers: int = 6,
) -> Dict[str, Dict[str, Any]]:
    """Batch-fetch Tencent quotes concurrently across full market (~4,424 stocks in ~2.5-3.5s)."""
    clean = []
    seen = set()
    for s in symbols:
        sym = _normalize_symbol(s)
        if len(sym) == 6 and sym not in seen:
            seen.add(sym)
            clean.append(sym)
    if not clean:
        return {}

    batches = [clean[i : i + chunk_size] for i in range(0, len(clean), chunk_size)]
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    def _fetch_batch(batch: List[str]) -> Dict[str, Dict[str, Any]]:
        part_out: Dict[str, Dict[str, Any]] = {}
        codes = ",".join(_tx_code(s) for s in batch)
        url = f"https://qt.gtimg.cn/q={codes}"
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
                ref_p = price or open_p
                if not prev_close or not ref_p:
                    continue
                open_pct = round(((open_p or ref_p) / prev_close - 1) * 100, 2)
                latest_pct = round((ref_p / prev_close - 1) * 100, 2)
                amt_wan = _f(37)
                amt_yi = round(amt_wan / 10000.0, 3) if amt_wan is not None else None
                quote_time = parts[30] if len(parts) > 30 else ""
                if len(quote_time) == 14:
                    quote_time = f"{quote_time[:4]}-{quote_time[4:6]}-{quote_time[6:8]} {quote_time[8:10]}:{quote_time[10:12]}:{quote_time[12:14]}"
                part_out[sym] = {
                    "ok": True,
                    "symbol": sym,
                    "name": parts[1].strip(),
                    "prev_close": prev_close,
                    "open_price": open_p,
                    "latest_price": ref_p,
                    "open_pct": open_pct,
                    "change_pct": latest_pct,
                    "amount_yi": amt_yi,
                    "turnover_pct": _f(38),
                    "quote_time": quote_time or now_iso(),
                    "source": "腾讯公开行情(只读)",
                }
        except Exception:
            return {}
        return part_out

    out: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(batches)))) as ex:
        futs = [ex.submit(_fetch_batch, b) for b in batches]
        for fut in as_completed(futs):
            out.update(fut.result())
    return out


def _load_daily_position_map_readonly(
    symbols: List[str],
    data_dir: Optional[Path] = None,
) -> Dict[str, Dict[str, Any]]:
    """Fast local SQLite lookup returning 20d return, distance to MA60, and 22d limit-up count."""
    db_path = get_kline_db_path(data_dir)
    if not symbols or not db_path.exists():
        return {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out: Dict[str, Dict[str, Any]] = {}
    try:
        for sym in symbols:
            rows = conn.execute(
                "SELECT close, change_pct FROM daily_bars WHERE symbol = ? ORDER BY trade_date DESC LIMIT 60",
                (sym,),
            ).fetchall()
            if len(rows) < 5:
                continue
            closes = [float(r[0]) for r in rows if r[0] and float(r[0]) > 0]
            chgs = [float(r[1] or 0.0) for r in rows]
            if not closes:
                continue
            last_c = closes[0]
            c20 = closes[min(19, len(closes) - 1)]
            ret_20d = round((last_c / c20 - 1.0) * 100.0, 1) if c20 > 0 else None
            ma60 = sum(closes) / len(closes)
            dist_ma60 = round((last_c / ma60 - 1.0) * 100.0, 1) if ma60 > 0 else None
            lu_thresh = 19.5 if sym.startswith(("300", "301")) else 9.8
            lu_22d = sum(1 for x in chgs[:22] if x >= lu_thresh)
            if ret_20d is not None and ret_20d >= 35.0:
                pos_tag = "高位加速"
            elif ret_20d is not None and ret_20d <= 15.0 and (dist_ma60 is None or dist_ma60 <= 18.0):
                pos_tag = "低位启动"
            else:
                pos_tag = "中位波段"
            out[sym] = {
                "ret_20d_pct": ret_20d,
                "dist_ma60_pct": dist_ma60,
                "lu_count_22d": lu_22d,
                "pos_tag": pos_tag,
            }
    finally:
        conn.close()
    return out


def scan_intraday_anomalies(
    universe_symbols: List[str],
    focus_symbols: List[str],
    sector_map: Optional[Dict[str, str]] = None,
    prev_amount_map: Optional[Dict[str, float]] = None,
    min_change_pct: float = 7.0,
    max_items: int = 40,
) -> Dict[str, Any]:
    """Scan full-market public quotes for stocks surging >= min_change_pct (+7%) with buyability, daily position & sector resonance."""
    focus_set = {_normalize_symbol(s) for s in focus_symbols}
    sec_map = sector_map or {}
    prev_amt_map = prev_amount_map or {}
    quotes = fetch_quotes_tencent_chunked(universe_symbols)
    anomalies: List[Dict[str, Any]] = []
    sample_time = None

    for sym, q in quotes.items():
        if not sample_time and q.get("quote_time"):
            sample_time = q["quote_time"]
        name = q.get("name") or sym
        if "ST" in name.upper():
            continue
        chg = q.get("change_pct")
        if chg is None:
            chg = q.get("open_pct")
        if chg is None or chg < min_change_pct:
            continue
        amt_yi = q.get("amount_yi")
        prev_yi = prev_amt_map.get(sym)
        vol_ratio_pct = round((amt_yi / prev_yi) * 100.0, 1) if (amt_yi and prev_yi and prev_yi > 0) else None
        is_res = sym in focus_set
        is_chinext = sym.startswith(("300", "301"))
        lu_line = 19.5 if is_chinext else 9.8
        open_pct = q.get("open_pct")
        is_lu = chg >= lu_line
        is_yizi = bool(open_pct is not None and open_pct >= (lu_line - 0.3) and is_lu)
        anomalies.append({
            "symbol": sym,
            "name": name,
            "sector": sec_map.get(sym) or "未分类",
            "latest_price": q.get("latest_price"),
            "open_price": q.get("open_price"),
            "change_pct": chg,
            "open_pct": open_pct,
            "amount_yi": amt_yi,
            "prev_amount_yi": prev_yi,
            "auction_vol_ratio_pct": vol_ratio_pct,
            "turnover_pct": q.get("turnover_pct"),
            "quote_time": q.get("quote_time"),
            "source": q.get("source") or "腾讯公开行情(只读)",
            "is_resonance": is_res,
            "is_limit_up": is_lu,
            "is_yizi": is_yizi,
        })

    # Compute sector resonance (how many >=+7% anomalies share the same real sector)
    sec_counts = Counter(
        a["sector"] for a in anomalies if a["sector"] not in ("未分类", "其它行业", "")
    )
    for a in anomalies:
        sc = sec_counts.get(a["sector"], 0)
        a["sector_resonance_count"] = sc
        a["is_sector_resonance"] = sc >= 3

    # Buyable-first ranking: focus resonance > buyable (not sealed limit-up) > sector resonance > amount & change_pct; yizi last
    anomalies.sort(
        key=lambda x: (
            1 if x["is_resonance"] else 0,
            0 if x["is_yizi"] else (1 if x["is_limit_up"] else 2),
            1 if x["is_sector_resonance"] else 0,
            x.get("amount_yi") or 0.0,
            x.get("change_pct") or 0.0,
        ),
        reverse=True,
    )
    top_items = anomalies[:max_items]
    pos_map = _load_daily_position_map_readonly([a["symbol"] for a in top_items])
    for a in top_items:
        a["daily_position"] = pos_map.get(a["symbol"])

    phase = _detect_session_phase(sample_time)
    return {
        "ok": True,
        "min_change_pct": min_change_pct,
        "scanned_count": len(quotes),
        "anomaly_count": len(anomalies),
        "resonance_symbols": [a["symbol"] for a in anomalies if a["is_resonance"]],
        "hot_anomaly_sectors": [
            {"sector": s, "count": c} for s, c in sec_counts.most_common(6) if c >= 2
        ],
        "session_phase": phase,
        "quote_time": sample_time,
        "source": "腾讯公开行情(只读)",
        "items": top_items,
    }


def evaluate_preopen_triage(
    candidates: List[Dict[str, Any]],
    quotes: Dict[str, Dict[str, Any]],
    rules: Optional[Dict[str, Any]] = None,
    anomaly_scan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Analyze focus stocks during the 15 minutes before open (09:15-09:30) and cross-match with >=7% anomalies."""
    r = rules or {}
    min_open_pct = float(r.get("min_open_pct", -3.0))
    max_open_pct = float(r.get("max_open_pct", 8.5))
    morning_vol_ratio = float(r.get("min_morning_vol_ratio_to_prev_day", 0.35))

    resonance_set = set((anomaly_scan or {}).get("resonance_symbols") or [])
    focus_list = [c for c in candidates if c.get("decision") == "入选"]
    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    unverified: List[Dict[str, Any]] = []
    by_symbol: Dict[str, Dict[str, Any]] = {}
    first_quote_time = None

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
        if q and q.get("quote_time") and not first_quote_time:
            first_quote_time = q.get("quote_time")

        if not q or not q.get("ok"):
            item = {
                "symbol": sym,
                "name": name,
                "triage_status": "待核实",
                "triage_code": "unverified",
                "is_resonance": sym in resonance_set,
                "reason": "未获取到竞价/开盘快照（不猜测，请在同花顺人工核对竞价）",
                "quote": None,
                "battle_card": battle_card,
            }
            unverified.append(item)
            by_symbol[sym] = item
            continue

        open_p = q.get("open_price") or q.get("latest_price")
        open_pct = q.get("open_pct")
        chg_pct = q.get("change_pct") if q.get("change_pct") is not None else open_pct
        is_res = (sym in resonance_set) or (chg_pct is not None and chg_pct >= 7.0)
        if is_res:
            resonance_set.add(sym)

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
                "is_resonance": is_res,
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
                "is_resonance": is_res,
                "reason": f"竞价 {open_pct:+.2f}%（{open_p:.2f}），{strength}，按绝对数字作战卡跟踪",
                "quote": q,
                "battle_card": battle_card,
            }
            kept.append(item)
            by_symbol[sym] = item

    kept.sort(key=lambda x: (1 if x.get("is_resonance") else 0, (x["quote"] or {}).get("open_pct") or -99), reverse=True)
    phase = (anomaly_scan or {}).get("session_phase") or _detect_session_phase(first_quote_time)
    return {
        "ok": True,
        "evaluated_at": now_iso(),
        "session_phase": phase,
        "total_focus": len(focus_list),
        "kept_count": len(kept),
        "dropped_count": len(dropped),
        "unverified_count": len(unverified),
        "resonance_count": len(resonance_set),
        "resonance_symbols": sorted(resonance_set),
        "kept": kept,
        "dropped": dropped,
        "unverified": unverified,
        "anomalies": (anomaly_scan or {}).get("items") or [],
        "anomaly_meta": {
            "min_change_pct": (anomaly_scan or {}).get("min_change_pct", 7.0),
            "scanned_count": (anomaly_scan or {}).get("scanned_count", 0),
            "anomaly_count": (anomaly_scan or {}).get("anomaly_count", 0),
            "source": (anomaly_scan or {}).get("source", "腾讯公开行情(只读 · 轮询延迟约3-5秒 · 0费用)"),
            "quote_time": (anomaly_scan or {}).get("quote_time") or first_quote_time,
        },
        "by_symbol": by_symbol,
    }
