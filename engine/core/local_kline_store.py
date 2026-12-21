"""Lightweight local SQLite daily K-line store for 1000+ stock Stage-1/Stage-2 screening & iwencai consistency audit.

Design:
- Stores pre-adjusted daily OHLCV bars in `data/market/daily_klines.sqlite` (gitignored).
- Built-in Data QA Gate: rejects invalid OHLCV (close <= 0, low > high, etc.).
- Supports millisecond screening across 1000+ stocks (`screen_local_universe`) using ONLY
  the locked strategy YAML rules.
- Supports `compare_local_vs_iwencai` to audit exact overlap rate and discrepancies
  between our local DB and Tonghuashun iWenCai.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import get_data_dir, now_iso


def get_kline_db_path(data_dir: Optional[Path] = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    p = base / "market" / "daily_klines.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _connect(data_dir: Optional[Path] = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(get_kline_db_path(data_dir)))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS stocks (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            market TEXT DEFAULT 'main',
            is_st INTEGER DEFAULT 0,
            sector TEXT DEFAULT '未分类',
            updated_at TEXT
        );
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(stocks)").fetchall()}
    if "sector" not in cols:
        conn.execute("ALTER TABLE stocks ADD COLUMN sector TEXT DEFAULT '未分类'")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_bars (
            symbol TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            amount REAL NOT NULL,
            amplitude_pct REAL DEFAULT 0,
            change_pct REAL DEFAULT 0,
            turnover_pct REAL DEFAULT 0,
            PRIMARY KEY (symbol, trade_date)
        );
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bars_date ON daily_bars(trade_date);")
    conn.commit()
    return conn


def _validate_bar(b: Dict[str, Any]) -> bool:
    try:
        o, h, l, c = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])
        if c <= 0 or o <= 0 or l <= 0 or h < l:
            return False
        if l > min(o, c) * 1.001 or h < max(o, c) * 0.999:
            return False
        return bool(b.get("date"))
    except Exception:
        return False


def upsert_stock_bars(
    symbol: str,
    name: str,
    bars: List[Dict[str, Any]],
    market: Optional[str] = None,
    is_st: Optional[bool] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Upsert validated daily bars into local SQLite store. Invalid bars are skipped and counted."""
    sym = "".join(ch for ch in str(symbol) if ch.isdigit())[-6:]
    if len(sym) != 6:
        return {"ok": False, "error": f"无效股票代码: {symbol}", "inserted": 0, "rejected": len(bars)}

    mkt = market or ("bj" if sym.startswith(("8", "4", "9")) else "star" if sym.startswith("688") else "chinext" if sym.startswith(("300", "301")) else "main")
    st_flag = int(is_st if is_st is not None else ("ST" in name.upper()))

    valid_rows = []
    rejected = 0
    for b in bars:
        if not _validate_bar(b):
            rejected += 1
            continue
        valid_rows.append((
            sym,
            str(b["date"])[:10],
            float(b["open"]),
            float(b["high"]),
            float(b["low"]),
            float(b["close"]),
            float(b.get("volume") or 0.0),
            float(b.get("amount") or 0.0),
            float(b.get("amplitude_pct") or 0.0),
            float(b.get("change_pct") or 0.0),
            float(b.get("turnover_pct") or 0.0),
        ))

    conn = _connect(data_dir)
    try:
        conn.execute(
            "INSERT INTO stocks(symbol, name, market, is_st, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, market=excluded.market, is_st=excluded.is_st, updated_at=excluded.updated_at",
            (sym, name or sym, mkt, st_flag, now_iso()),
        )
        if valid_rows:
            conn.executemany(
                "INSERT INTO daily_bars(symbol,trade_date,open,high,low,close,volume,amount,amplitude_pct,change_pct,turnover_pct) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(symbol,trade_date) DO UPDATE SET "
                "open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,"
                "volume=excluded.volume,amount=excluded.amount,amplitude_pct=excluded.amplitude_pct,"
                "change_pct=excluded.change_pct,turnover_pct=excluded.turnover_pct",
                valid_rows,
            )
        conn.commit()
    finally:
        conn.close()

    return {"ok": True, "symbol": sym, "inserted": len(valid_rows), "rejected": rejected}


def bulk_upsert_stocks(
    items: List[Dict[str, Any]],
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Batch upsert many stocks + daily bars inside a single SQLite transaction (fast for 1000-5000 stocks)."""
    conn = _connect(data_dir)
    ts = now_iso()
    stock_rows = []
    bar_rows = []
    rejected = 0
    for it in items:
        sym = "".join(ch for ch in str(it.get("symbol", "")) if ch.isdigit())[-6:]
        if len(sym) != 6:
            continue
        name = it.get("name") or sym
        mkt = it.get("market") or ("bj" if sym.startswith(("8", "4", "9")) else "star" if sym.startswith("688") else "chinext" if sym.startswith(("300", "301")) else "main")
        st_flag = int(it.get("is_st") if it.get("is_st") is not None else ("ST" in name.upper()))
        stock_rows.append((sym, name, mkt, st_flag, ts))
        for b in it.get("bars") or []:
            if not _validate_bar(b):
                rejected += 1
                continue
            bar_rows.append((
                sym,
                str(b["date"])[:10],
                float(b["open"]),
                float(b["high"]),
                float(b["low"]),
                float(b["close"]),
                float(b.get("volume") or 0.0),
                float(b.get("amount") or 0.0),
                float(b.get("amplitude_pct") or 0.0),
                float(b.get("change_pct") or 0.0),
                float(b.get("turnover_pct") or 0.0),
            ))
    try:
        conn.executemany(
            "INSERT INTO stocks(symbol, name, market, is_st, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, market=excluded.market, is_st=excluded.is_st, updated_at=excluded.updated_at",
            stock_rows,
        )
        conn.executemany(
            "INSERT INTO daily_bars(symbol,trade_date,open,high,low,close,volume,amount,amplitude_pct,change_pct,turnover_pct) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(symbol,trade_date) DO UPDATE SET "
            "open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,"
            "volume=excluded.volume,amount=excluded.amount,amplitude_pct=excluded.amplitude_pct,"
            "change_pct=excluded.change_pct,turnover_pct=excluded.turnover_pct",
            bar_rows,
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "stocks": len(stock_rows), "bars_inserted": len(bar_rows), "rejected": rejected}


def get_store_stats_readonly(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Pure read-only stats of local SQLite K-line store."""
    db_path = get_kline_db_path(data_dir) if data_dir is not None else (get_data_dir() / "market" / "daily_klines.sqlite")
    if not db_path.exists():
        return {"ok": True, "exists": False, "stocks_count": 0, "bars_count": 0, "latest_date": None}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        sc = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        bc = conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]
        ld = conn.execute("SELECT MAX(trade_date) FROM daily_bars").fetchone()[0]
        return {"ok": True, "exists": True, "stocks_count": sc, "bars_count": bc, "latest_date": ld}
    finally:
        conn.close()


def load_bars_for_symbol_readonly(symbol: str, limit: int = 260, data_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    db_path = (data_dir if data_dir is not None else get_data_dir()) / "market" / "daily_klines.sqlite"
    if not db_path.exists():
        return []
    sym = "".join(ch for ch in str(symbol) if ch.isdigit())[-6:]
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT trade_date as date, open, high, low, close, volume, amount, amplitude_pct, change_pct, turnover_pct "
            "FROM daily_bars WHERE symbol=? ORDER BY trade_date DESC LIMIT ?",
            (sym, limit),
        ).fetchall()
        out = [dict(r) for r in rows]
        out.reverse()
        return out
    finally:
        conn.close()


def screen_local_universe(
    stage2_rules: Dict[str, Any],
    trade_date: Optional[str] = None,
    exclude_st: bool = True,
    exclude_bj: bool = True,
    exclude_star: bool = True,
    min_turnover_pct: float = 0.0,
    max_candidates: int = 1200,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run fast Stage-1 screening directly over the local SQLite daily K-line DB (handles 1000+ stocks in milliseconds)."""
    db_path = (data_dir if data_dir is not None else get_data_dir()) / "market" / "daily_klines.sqlite"
    if not db_path.exists():
        return {
            "ok": False,
            "source": "自建本地日线库",
            "error": "本地日线库尚未初始化（data/market/daily_klines.sqlite 不存在）",
            "candidates": [],
        }

    lookback = int(stage2_rules.get("lookback_days", 22))
    lu_main = float(stage2_rules.get("min_limit_up_pct_main", 9.8))
    lu_chinext = float(stage2_rules.get("min_limit_up_pct_chinext", 19.5))

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        max_date = trade_date or conn.execute("SELECT MAX(trade_date) FROM daily_bars").fetchone()[0]
        if not max_date:
            return {"ok": False, "source": "自建本地日线库", "error": "本地日线库为空", "candidates": []}

        # Filter universe metadata
        cols = {r[1] for r in conn.execute("PRAGMA table_info(stocks)").fetchall()}
        has_sector = "sector" in cols
        stock_rows = conn.execute(
            "SELECT symbol, name, market, is_st" + (", sector" if has_sector else "") + " FROM stocks"
        ).fetchall()
        eligible_meta = {}
        for s in stock_rows:
            if exclude_st and s["is_st"]:
                continue
            if exclude_bj and s["market"] == "bj":
                continue
            if exclude_star and s["market"] == "star":
                continue
            d = dict(s)
            if not has_sector or not d.get("sector"):
                d["sector"] = "未分类"
            eligible_meta[s["symbol"]] = d

        # Pull recent window dates (lookback + 10 trading days)
        dates_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
            (max_date, lookback + 10),
        ).fetchall()
        if not dates_rows:
            return {"ok": False, "source": "自建本地日线库", "error": f"本地库无 <= {max_date} 的交易日数据", "candidates": []}
        min_window_date = dates_rows[-1][0]

        bar_rows = conn.execute(
            "SELECT symbol, trade_date as date, open, high, low, close, volume, amount, amplitude_pct, change_pct, turnover_pct "
            "FROM daily_bars WHERE trade_date >= ? AND trade_date <= ? ORDER BY symbol, trade_date ASC",
            (min_window_date, max_date),
        ).fetchall()

        by_sym: Dict[str, List[Dict[str, Any]]] = {}
        for r in bar_rows:
            sym = r["symbol"]
            if sym in eligible_meta:
                by_sym.setdefault(sym, []).append(dict(r))

        candidates: List[Dict[str, Any]] = []
        for sym, bars in by_sym.items():
            if len(bars) < 5:
                continue
            latest = bars[-1]
            # Tencent daily K-line omits turnover_pct (0.0); only enforce min_turnover_pct when reported > 0
            if latest["turnover_pct"] > 0 and latest["turnover_pct"] < min_turnover_pct:
                continue
            if latest["turnover_pct"] <= 0 and latest["volume"] <= 0:
                continue
            lu_thresh = lu_chinext if eligible_meta[sym]["market"] == "chinext" else lu_main
            window = bars[-lookback:]
            from .strategy_engine import is_limit_up_bar
            has_lu = False
            for idx, b in enumerate(window):
                prev_c = window[idx - 1]["close"] if idx > 0 else None
                if is_limit_up_bar(sym, eligible_meta[sym]["name"], b, prev_close=prev_c, min_lu_pct_fallback=lu_thresh):
                    has_lu = True
                    break
            if not has_lu:
                continue
            candidates.append({
                "symbol": sym,
                "name": eligible_meta[sym]["name"],
                "market": eligible_meta[sym]["market"],
                "sector": eligible_meta[sym].get("sector") or "未分类",
                "price": latest["close"],
                "change_pct": latest["change_pct"],
                "amount_raw": latest["amount"],
                "ths_stage1_reason": f"自建库一筛命中：近{lookback}日精确涨停",
                "bars": bars,
                "data_time": latest["date"],
            })

        candidates.sort(key=lambda x: x.get("amount_raw") or 0, reverse=True)
        sec_counts: Dict[str, int] = {}
        for c_item in candidates:
            sec = c_item.get("sector") or "未分类"
            sec_counts[sec] = sec_counts.get(sec, 0) + 1
        total_c = max(len(candidates), 1)
        sector_dist = [
            {"sector": k, "count": v, "pct": round(v / total_c * 100.0, 1)}
            for k, v in sorted(sec_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if k != "未分类"
        ][:8]
        return {
            "ok": True,
            "source": "自建本地日线库",
            "trade_date": max_date,
            "universe_checked": len(eligible_meta),
            "count": len(candidates),
            "sector_distribution": sector_dist,
            "candidates": candidates[:max_candidates],
        }
    finally:
        conn.close()


def sync_stock_sectors_sina(workers: int = 8, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Sync real A-share industry sector labels from Sina public 49-sector classification into local SQLite."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import json as _json
    import requests
    from requests.adapters import HTTPAdapter

    no_proxy = {"http": None, "https": None}
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    session = requests.Session()
    session.proxies = no_proxy
    adapter = HTTPAdapter(pool_connections=max(workers, 10), pool_maxsize=max(workers, 10))
    session.mount("https://", adapter)

    try:
        r = session.get("https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php", headers=headers, timeout=10)
        r.raise_for_status()
        raw_json = r.text.split("=", 1)[1].strip().rstrip(";")
        hy_map = _json.loads(raw_json)
    except Exception as exc:
        session.close()
        return {"ok": False, "error": f"获取新浪行业列表失败: {exc}", "updated": 0}

    nodes = []
    for node_id, val in hy_map.items():
        parts = str(val).split(",")
        if len(parts) >= 2:
            nodes.append((node_id, parts[1].strip()))

    sym_to_sector: Dict[str, str] = {}

    def _fetch_node(node_id: str, sec_name: str) -> List[Tuple[str, str]]:
        out: List[Tuple[str, str]] = []
        for pn in range(1, 15):
            try:
                rr = session.get(
                    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                    params={"page": str(pn), "num": "100", "sort": "symbol", "asc": "1", "node": node_id},
                    headers=headers,
                    timeout=8,
                )
                rr.raise_for_status()
                rows = rr.json() or []
                if not isinstance(rows, list) or not rows:
                    break
                for row in rows:
                    code = str(row.get("code") or "")
                    if len(code) == 6:
                        out.append((code, sec_name))
                if len(rows) < 100:
                    break
            except Exception:
                break
        return out

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_fetch_node, nid, sname) for nid, sname in nodes]
        for f in as_completed(futs):
            for code, sname in f.result():
                sym_to_sector[code] = sname
    session.close()

    if not sym_to_sector:
        return {"ok": False, "error": "未解析到个股行业归属", "updated": 0}

    conn = _connect(data_dir)
    try:
        conn.executemany(
            "UPDATE stocks SET sector=? WHERE symbol=?",
            [(sec, sym) for sym, sec in sym_to_sector.items()],
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "sectors_count": len(nodes), "updated_stocks": len(sym_to_sector)}


def compare_local_vs_iwencai(
    local_candidates: List[Dict[str, Any]],
    iwencai_candidates: List[Dict[str, Any]],
    sample_limit: int = 20,
) -> Dict[str, Any]:
    """Compare local DB Stage-1 screening against Tonghuashun iWenCai Stage-1 list."""
    local_map = {c["symbol"]: c.get("name", c["symbol"]) for c in local_candidates}
    iwc_map = {c["symbol"]: c.get("name", c["symbol"]) for c in iwencai_candidates}

    local_set = set(local_map)
    iwc_set = set(iwc_map)
    overlap = sorted(local_set & iwc_set)
    only_local = sorted(local_set - iwc_set)
    only_iwc = sorted(iwc_set - local_set)

    union_size = len(local_set | iwc_set)
    overlap_rate = round(len(overlap) / union_size * 100, 1) if union_size > 0 else 0.0
    iwc_recall = round(len(overlap) / len(iwc_set) * 100, 1) if iwc_set else 0.0

    return {
        "ok": True,
        "local_count": len(local_set),
        "iwencai_count": len(iwc_set),
        "overlap_count": len(overlap),
        "overlap_rate_pct": overlap_rate,
        "iwencai_recall_pct": iwc_recall,
        "only_in_local_count": len(only_local),
        "only_in_iwencai_count": len(only_iwc),
        "only_in_local_samples": [{"symbol": s, "name": local_map[s]} for s in only_local[:sample_limit]],
        "only_in_iwencai_samples": [{"symbol": s, "name": iwc_map[s]} for s in only_iwc[:sample_limit]],
        "verdict": (
            "高度一致（自建库可稳定承担千只级初筛）"
            if iwc_recall >= 85.0
            else "存在差异（建议检查本地库覆盖股票数、ST/复权口径或问财附加条件）"
        ),
    }


def sync_active_a_share_universe(
    target_count: int = 1000,
    bars_limit: int = 260,
    workers: int = 8,
    force_refresh: bool = False,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Sync real active A-share stocks (Main/ChiNext, non-ST, sorted by daily amount) into local SQLite DB.
    Uses Sina public A-share list + Tencent newfqkline (exact amount in 万元 + exact turnover_pct) with pooled keep-alive HTTP.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import requests
    from requests.adapters import HTTPAdapter

    no_proxy = {"http": None, "https": None}
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36", "Referer": "https://finance.sina.com.cn/"}
    session = requests.Session()
    session.proxies = no_proxy
    adapter = HTTPAdapter(pool_connections=max(workers, 10), pool_maxsize=max(workers, 10))
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    stocks_meta: List[Dict[str, Any]] = []
    seen: set = set()
    page_size = 100
    pages = max(1, (target_count + page_size - 1) // page_size) + 5

    # Primary: Sina public active A-share list (sorted by daily amount descending)
    for pn in range(1, pages + 1):
        if len(stocks_meta) >= target_count:
            break
        try:
            r = session.get(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                params={"page": str(pn), "num": str(page_size), "sort": "amount", "asc": "0", "node": "hs_a"},
                headers=headers,
                timeout=8,
            )
            r.raise_for_status()
            rows = r.json() or []
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                sym = str(row.get("code") or "")
                name = str(row.get("name") or sym)
                if len(sym) == 6 and sym not in seen and sym.startswith(("60", "68", "00", "30")):
                    seen.add(sym)
                    stocks_meta.append({"symbol": sym, "name": name})
        except Exception:
            break

    # Fallback: Eastmoney public clist (only if Sina returned nothing)
    if not stocks_meta:
        for pn in range(1, pages + 1):
            if len(stocks_meta) >= target_count:
                break
            try:
                r = session.get(
                    "https://push2.eastmoney.com/api/qt/clist/get",
                    params={
                        "pn": str(pn),
                        "pz": str(page_size),
                        "po": "1",
                        "np": "1",
                        "fltt": "2",
                        "invt": "2",
                        "fid": "f6",
                        "fs": "m:0+t:6,m:0+t:80,m:1+t:2",
                        "fields": "f12,f14,f2,f3,f6,f8",
                    },
                    headers={"User-Agent": headers["User-Agent"], "Referer": "https://quote.eastmoney.com/"},
                    timeout=6,
                )
                r.raise_for_status()
                diff = ((r.json() or {}).get("data") or {}).get("diff") or []
                for row in diff:
                    sym = str(row.get("f12") or "")
                    name = str(row.get("f14") or sym)
                    if len(sym) == 6 and sym not in seen and sym.startswith(("60", "68", "00", "30")):
                        seen.add(sym)
                        stocks_meta.append({"symbol": sym, "name": name})
            except Exception:
                break

    stocks_meta = stocks_meta[:target_count]
    if not stocks_meta:
        return {"ok": False, "error": "未能从公开行情列表获取活跃 A 股清单", "synced": 0}

    # Incremental check: skip symbols that already have >= 200 bars, latest date == max_dt, AND real turnover_pct > 0
    existing_fresh: set = set()
    db_path = get_kline_db_path(data_dir)
    if not force_refresh and db_path.exists():
        conn = sqlite3.connect(str(db_path))
        try:
            max_dt = conn.execute("SELECT MAX(trade_date) FROM daily_bars").fetchone()[0]
            if max_dt:
                rows_ex = conn.execute(
                    "SELECT symbol, COUNT(*), MAX(trade_date), MAX(turnover_pct) FROM daily_bars GROUP BY symbol"
                ).fetchall()
                for s, cnt, mdt, max_turn in rows_ex:
                    if cnt >= min(bars_limit - 30, 180) and mdt == max_dt and (max_turn or 0) > 0:
                        existing_fresh.add(s)
        finally:
            conn.close()

    to_fetch = [s for s in stocks_meta if s["symbol"] not in existing_fresh]

    def _fetch_one(st: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        sym = st["symbol"]
        tx_sym = f"sh{sym}" if sym.startswith(("6", "9")) else f"sz{sym}"
        tx_url = f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={tx_sym},day,,,{bars_limit},qfq"
        try:
            r2 = session.get(tx_url, headers={"User-Agent": headers["User-Agent"]}, timeout=6)
            r2.raise_for_status()
            node = ((r2.json() or {}).get("data") or {}).get(tx_sym) or {}
            raw_days = node.get("qfqday") or node.get("day") or []
            bars: List[Dict[str, Any]] = []
            prev_c = None
            for row in raw_days:
                if len(row) < 6:
                    continue
                o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
                chg = round((c / prev_c - 1) * 100, 2) if prev_c and prev_c > 0 else 0.0
                amp = round((h - l) / max(prev_c or l, 0.01) * 100, 2)
                turn_pct = float(row[7]) if len(row) > 7 and row[7] not in ("", None) else 0.0
                real_amt = round(float(row[8]) * 10000.0, 2) if len(row) > 8 and row[8] not in ("", None) else round(v * c * 100.0, 0)
                bars.append({
                    "date": str(row[0])[:10],
                    "open": o,
                    "close": c,
                    "high": h,
                    "low": l,
                    "volume": v,
                    "amount": real_amt,
                    "amplitude_pct": amp,
                    "change_pct": chg,
                    "turnover_pct": turn_pct,
                })
                prev_c = c
            if bars:
                return {"symbol": sym, "name": st["name"], "bars": bars}
        except Exception:
            return None
        return None

    fetched: List[Dict[str, Any]] = []
    if to_fetch:
        with ThreadPoolExecutor(max_workers=min(workers, 10)) as ex:
            futs = [ex.submit(_fetch_one, s) for s in to_fetch]
            for f in as_completed(futs):
                item = f.result()
                if item:
                    fetched.append(item)
    session.close()

    res = bulk_upsert_stocks(fetched, data_dir=data_dir) if fetched else {"stocks": 0, "bars_inserted": 0, "rejected": 0}
    stats = get_store_stats_readonly(data_dir=data_dir)
    return {
        "ok": True,
        "requested": len(stocks_meta),
        "skipped_fresh": len(existing_fresh & {s["symbol"] for s in stocks_meta}),
        "newly_synced": res["stocks"],
        "total_stocks_in_db": stats.get("stocks_count", 0),
        "bars_inserted": res["bars_inserted"],
        "rejected_bars": res["rejected"],
    }
