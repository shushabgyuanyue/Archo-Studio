"""Proprietary Market Pulse & Anomaly Sustainability calculator from local SQLite daily K-lines.

Strictly read-only against `data/market/daily_klines.sqlite`:
1. Yesterday limit-up -> Today next-day premium, red-close rate, and nuclear-drop (<= -5%) rate.
2. Consecutive limit-up height (`max_streak`) and 1st->2nd board promotion rate (`promo_2b_rate_pct`).
3. Intraday blown-board rate (`blown_rate_pct`: high >= limit_price but close < limit_price).
4. Stage-1 active limit-up pool day-over-day count delta & sector net inflow/outflow deltas.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional

from .local_kline_store import get_kline_db_path


def _limit_price(prev_close: float, market: str) -> float:
    ratio = Decimal("1.20") if market in ("chinext", "star") else Decimal("1.10")
    val = (Decimal(str(prev_close)) * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(val)


def _is_limit_up(close: float, prev_close: float, market: str, chg_pct: float) -> bool:
    if prev_close <= 0:
        return False
    # Exclude IPO day-1 unlimited surges (>22% on main / >35% on chinext)
    if market == "main" and chg_pct > 12.0:
        return False
    if market == "chinext" and chg_pct > 22.0:
        return False
    lp = _limit_price(prev_close, market)
    return close >= lp - 0.005


def _touched_limit_up(high: float, prev_close: float, market: str, chg_pct: float) -> bool:
    if prev_close <= 0:
        return False
    if market == "main" and chg_pct > 12.0:
        return False
    if market == "chinext" and chg_pct > 22.0:
        return False
    lp = _limit_price(prev_close, market)
    return high >= lp - 0.005


def compute_market_pulse_readonly(
    trade_date: Optional[str] = None,
    lookback_days: int = 22,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Compute objective market pulse metrics from local SQLite (non-ST Main + ChiNext)."""
    db_path = get_kline_db_path(data_dir)
    if not db_path.exists():
        return {"ok": False, "error": "本地全量日线库尚未初始化"}

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        # Recent trading dates up to trade_date
        if trade_date:
            d_rows = conn.execute(
                "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 35",
                (trade_date,),
            ).fetchall()
        else:
            d_rows = conn.execute(
                "SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date DESC LIMIT 35"
            ).fetchall()
        dates = [r["trade_date"] for r in reversed(d_rows)]
        if len(dates) < 3:
            return {"ok": False, "error": "可用交易日不足 3 日"}

        cur_dt = dates[-1]
        prev_dt = dates[-2]
        start_dt = dates[0]

        # Non-ST Main + ChiNext universe
        st_rows = conn.execute(
            "SELECT symbol, name, market, sector FROM stocks WHERE is_st = 0 AND market IN ('main', 'chinext')"
        ).fetchall()
        meta = {r["symbol"]: dict(r) for r in st_rows}
        if not meta:
            return {"ok": False, "error": "底库无非 ST 主板/创业板标的"}

        b_rows = conn.execute(
            """
            SELECT symbol, trade_date, open, high, low, close, change_pct, amount
            FROM daily_bars
            WHERE trade_date >= ? AND trade_date <= ?
            ORDER BY symbol, trade_date ASC
            """,
            (start_dt, cur_dt),
        ).fetchall()
    finally:
        conn.close()

    by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in b_rows:
        sym = r["symbol"]
        if sym in meta:
            by_sym[sym].append(dict(r))

    # Track per-day limit-up sets
    lu_by_date: Dict[str, set] = defaultdict(set)
    today_lu: List[Dict[str, Any]] = []
    today_blown = 0
    prev_lu_next_returns: List[float] = []
    prev_lu_red = 0
    prev_lu_nuclear = 0
    prev_first_board_syms = set()
    today_2b_promoted = 0

    cur_window = set(dates[-lookback_days:])
    prev_window = set(dates[-(lookback_days + 1) : -1]) if len(dates) > lookback_days else set(dates[:-1])

    cur_pool_syms = set()
    prev_pool_syms = set()
    cur_sec_counts: Dict[str, int] = defaultdict(int)
    prev_sec_counts: Dict[str, int] = defaultdict(int)

    max_streak = 0
    max_streak_stocks: List[Dict[str, Any]] = []

    for sym, bars in by_sym.items():
        if len(bars) < 2:
            continue
        m = meta[sym]
        mkt = m["market"]
        sec = m.get("sector") or "未分类"

        lu_dates_for_sym = set()
        bar_by_dt = {}
        for i in range(1, len(bars)):
            prev_c = float(bars[i - 1]["close"])
            b = bars[i]
            dt = b["trade_date"]
            bar_by_dt[dt] = (b, prev_c)
            c = float(b["close"])
            h = float(b["high"])
            chg = float(b["change_pct"])
            is_lu = _is_limit_up(c, prev_c, mkt, chg)
            if is_lu:
                lu_dates_for_sym.add(dt)
                lu_by_date[dt].add(sym)
            if dt == cur_dt:
                if is_lu:
                    # Compute consecutive limit-up streak ending today
                    streak = 1
                    idx_d = len(dates) - 2
                    while idx_d >= 0 and dates[idx_d] in lu_dates_for_sym:
                        streak += 1
                        idx_d -= 1
                    today_lu.append({"symbol": sym, "name": m["name"], "streak": streak, "sector": sec})
                    if streak > max_streak:
                        max_streak = streak
                        max_streak_stocks = [{"symbol": sym, "name": m["name"], "streak": streak}]
                    elif streak == max_streak and streak > 0:
                        max_streak_stocks.append({"symbol": sym, "name": m["name"], "streak": streak})
                elif _touched_limit_up(h, prev_c, mkt, chg):
                    today_blown += 1

        # Yesterday limit-up -> Today performance
        if prev_dt in lu_dates_for_sym and cur_dt in bar_by_dt:
            cur_b, cur_prev_c = bar_by_dt[cur_dt]
            ret_pct = round((float(cur_b["close"]) / cur_prev_c - 1.0) * 100.0, 2) if cur_prev_c > 0 else 0.0
            prev_lu_next_returns.append(ret_pct)
            if ret_pct > 0:
                prev_lu_red += 1
            if ret_pct <= -5.0:
                prev_lu_nuclear += 1
            # Was yesterday a 1st board (not limit-up on dates[-3])?
            dt_m2 = dates[-3] if len(dates) >= 3 else None
            if not dt_m2 or dt_m2 not in lu_dates_for_sym:
                prev_first_board_syms.add(sym)
                if cur_dt in lu_dates_for_sym:
                    today_2b_promoted += 1

        # Stage-1 rolling window pool comparison (cur_window vs prev_window)
        if lu_dates_for_sym & cur_window:
            cur_pool_syms.add(sym)
            if sec not in ("未分类", "其它行业", ""):
                cur_sec_counts[sec] += 1
        if lu_dates_for_sym & prev_window:
            prev_pool_syms.add(sym)
            if sec not in ("未分类", "其它行业", ""):
                prev_sec_counts[sec] += 1

    prev_lu_n = len(prev_lu_next_returns)
    avg_next_pct = round(sum(prev_lu_next_returns) / prev_lu_n, 2) if prev_lu_n else None
    red_rate = round(prev_lu_red / prev_lu_n * 100.0, 1) if prev_lu_n else None
    nuclear_rate = round(prev_lu_nuclear / prev_lu_n * 100.0, 1) if prev_lu_n else None

    touched_total = len(today_lu) + today_blown
    blown_rate = round(today_blown / touched_total * 100.0, 1) if touched_total else None
    promo_2b_rate = round(today_2b_promoted / len(prev_first_board_syms) * 100.0, 1) if prev_first_board_syms else None

    sector_deltas = {}
    for sec in set(cur_sec_counts.keys()) | set(prev_sec_counts.keys()):
        sector_deltas[sec] = cur_sec_counts.get(sec, 0) - prev_sec_counts.get(sec, 0)

    return {
        "ok": True,
        "trade_date": cur_dt,
        "prev_trade_date": prev_dt,
        "today_limit_up_count": len(today_lu),
        "today_blown_count": today_blown,
        "blown_rate_pct": blown_rate,
        "prev_limit_up_count": prev_lu_n,
        "next_day_avg_pct": avg_next_pct,
        "next_day_red_rate_pct": red_rate,
        "nuclear_rate_pct": nuclear_rate,
        "max_streak": max_streak,
        "max_streak_stocks": max_streak_stocks[:5],
        "promo_2b_count": today_2b_promoted,
        "promo_2b_base": len(prev_first_board_syms),
        "promo_2b_rate_pct": promo_2b_rate,
        "stage1_pool_count": len(cur_pool_syms),
        "prev_stage1_pool_count": len(prev_pool_syms),
        "stage1_pool_delta": len(cur_pool_syms) - len(prev_pool_syms),
        "sector_deltas": sector_deltas,
    }
