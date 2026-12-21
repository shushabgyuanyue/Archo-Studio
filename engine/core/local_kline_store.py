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
            updated_at TEXT
        );
        """
    )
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


def load_bars_for_symbol_readonly(symbol: str, limit: int = 250, data_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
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
    min_turnover_pct: float = 1.0,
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
        stock_rows = conn.execute("SELECT symbol, name, market, is_st FROM stocks").fetchall()
        eligible_meta = {}
        for s in stock_rows:
            if exclude_st and s["is_st"]:
                continue
            if exclude_bj and s["market"] == "bj":
                continue
            if exclude_star and s["market"] == "star":
                continue
            eligible_meta[s["symbol"]] = dict(s)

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
            if latest["turnover_pct"] < min_turnover_pct:
                continue
            lu_thresh = lu_chinext if eligible_meta[sym]["market"] == "chinext" else lu_main
            window = bars[-lookback:]
            has_lu = any(b["change_pct"] >= lu_thresh for b in window)
            if not has_lu:
                continue
            candidates.append({
                "symbol": sym,
                "name": eligible_meta[sym]["name"],
                "market": eligible_meta[sym]["market"],
                "price": latest["close"],
                "change_pct": latest["change_pct"],
                "amount_raw": latest["amount"],
                "ths_stage1_reason": f"自建库一筛命中：近{lookback}日有涨停且换手 {latest['turnover_pct']:.2f}%",
                "bars": bars,
                "data_time": latest["date"],
            })

        candidates.sort(key=lambda x: x.get("amount_raw") or 0, reverse=True)
        return {
            "ok": True,
            "source": "自建本地日线库",
            "trade_date": max_date,
            "universe_checked": len(eligible_meta),
            "count": len(candidates),
            "candidates": candidates[:max_candidates],
        }
    finally:
        conn.close()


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
