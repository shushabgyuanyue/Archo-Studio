"""Multi-strategy zero-lookahead historical backtest comparison across all local strategies.

Evaluates every strategy in `skills/strategies/` on the exact same historical trading dates
using `data/market/daily_klines.sqlite` (non-ST Main + ChiNext, 260d Tencent newfqkline bars).
Strict `trade_date <= T` isolation; excludes unbuyable T+1 one-word limit-ups.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import list_strategies, load_strategy
from .local_kline_store import get_kline_db_path
from .market_pulse import _is_limit_up

# Tuple indices for fast bar access: (trade_date, open, high, low, close, volume, amount, change_pct)
_DT, _O, _H, _L, _C, _V, _AMT, _CHG = 0, 1, 2, 3, 4, 5, 6, 7


def _eval_ma_bull_breakout(bars: List[Tuple], pos: int, rules: Dict[str, Any]) -> bool:
    if pos < 61:
        return False
    last = bars[pos]
    if (last[_AMT] or 0.0) < float(rules.get("min_daily_amount_yi", 2.0)) * 1e8:
        return False
    chg = float(last[_CHG] or 0.0)
    if chg < float(rules.get("min_change_pct", 2.0)) or chg > float(rules.get("max_change_pct", 9.8)):
        return False
    c = last[_C]
    ma5 = sum(bars[i][_C] for i in range(pos - 4, pos + 1)) / 5.0
    ma10 = sum(bars[i][_C] for i in range(pos - 9, pos + 1)) / 10.0
    ma20 = sum(bars[i][_C] for i in range(pos - 19, pos + 1)) / 20.0
    if rules.get("ma_bull_required", True) and not (ma5 > ma10 > ma20):
        return False
    ma60 = sum(bars[i][_C] for i in range(pos - 59, pos + 1)) / 60.0
    if rules.get("above_ma60", True) and c <= ma60:
        return False
    box_n = int(rules.get("box_lookback_days", 20))
    prev_box_hi = max(bars[i][_H] for i in range(pos - box_n, pos))
    if c < prev_box_hi * (1.0 + float(rules.get("min_breakout_pct", 0.0)) / 100.0):
        return False
    v5 = sum(bars[i][_V] for i in range(pos - 5, pos)) / 5.0
    if v5 <= 0 or last[_V] / v5 < float(rules.get("min_vol_ratio_ma5", 1.25)):
        return False
    return True


def _eval_bottom_volume_rebound(bars: List[Tuple], pos: int, rules: Dict[str, Any]) -> bool:
    if pos < 61:
        return False
    last = bars[pos]
    if (last[_AMT] or 0.0) < float(rules.get("min_daily_amount_yi", 2.0)) * 1e8:
        return False
    if rules.get("require_positive_close", True) and last[_C] <= last[_O]:
        return False
    c = last[_C]
    ma60 = sum(bars[i][_C] for i in range(pos - 59, pos + 1)) / 60.0
    if rules.get("above_ma60", True) and c <= ma60:
        return False
    ma20 = sum(bars[i][_C] for i in range(pos - 19, pos + 1)) / 20.0
    near_pct = float(rules.get("near_support_pct", 3.5)) / 100.0
    if not (abs(c - ma20) / ma20 <= near_pct or abs(c - ma60) / ma60 <= near_pct):
        return False
    v5 = sum(bars[i][_V] for i in range(pos - 5, pos)) / 5.0
    if v5 <= 0 or last[_V] / v5 > float(rules.get("max_vol_ratio_ma5", 0.90)):
        return False
    return True


def _eval_limit_up_family(bars: List[Tuple], pos: int, market: str, rules: Dict[str, Any]) -> bool:
    lookback = int(rules.get("lookback_days", 22))
    if pos < max(lookback + 1, 10):
        return False
    last = bars[pos]
    if (last[_AMT] or 0.0) < float(rules.get("min_daily_amount_yi", 3.0)) * 1e8:
        return False

    lu_idx = None
    start_i = max(1, pos - lookback + 1)
    for i in range(pos, start_i - 1, -1):
        b = bars[i]
        if b[_CHG] >= 9.5 and _is_limit_up(b[_C], bars[i - 1][_C], market, b[_CHG]):
            lu_idx = i
            break
    if lu_idx is None:
        return False

    cons_days = pos - lu_idx
    min_c = int(rules.get("min_consolidation_days", 2))
    max_c = int(rules.get("max_consolidation_days", 12))
    if cons_days < min_c or cons_days > max_c:
        return False

    lu_bar = bars[lu_idx]
    if rules.get("require_above_limit_up_mid", True):
        lu_mid = (lu_bar[_O] + lu_bar[_C]) * 0.5
        if min(bars[i][_L] for i in range(lu_idx + 1, pos + 1)) < lu_mid * 0.995:
            return False

    r_start = max(lu_idx + 1, pos - 4)
    hi_r = max(bars[i][_H] for i in range(r_start, pos + 1))
    lo_r = min(bars[i][_L] for i in range(r_start, pos + 1))
    if (hi_r - lo_r) / max(lo_r, 0.01) * 100.0 > float(rules.get("max_tight_amplitude_pct", 15.0)):
        return False

    lu_vol = lu_bar[_V] or 0.0
    avg_cons_vol = sum(bars[i][_V] for i in range(lu_idx + 1, pos + 1)) / cons_days
    if lu_vol <= 0 or (avg_cons_vol / lu_vol) > float(rules.get("max_volume_shrink_ratio", 0.75)):
        return False
    return True


def run_multi_strategy_backtest_comparison(
    sample_dates_count: int = 18,
    save_report: bool = True,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Compare all strategies in `skills/strategies/` on identical historical dates with zero lookahead."""
    db_path = get_kline_db_path(data_dir)
    if not db_path.exists():
        return {"ok": False, "error": "本地全量日线库尚未初始化"}

    all_strats = list_strategies()
    strat_configs: List[Dict[str, Any]] = []
    for s in all_strats:
        sid = s["id"]
        vers = s.get("versions") or []
        raw_v = s.get("latest_version") or (vers[-1] if vers else "v1.0")
        ver = raw_v.get("version", "v1.0") if isinstance(raw_v, dict) else str(raw_v)
        strat_configs.append(load_strategy(sid, ver))

    if not strat_configs:
        return {"ok": False, "error": "未找到任何可用策略配置"}

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        all_dates = [r[0] for r in conn.execute("SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date ASC").fetchall()]
        if len(all_dates) < 80:
            return {"ok": False, "error": f"历史交易日不足（仅 {len(all_dates)} 天，需至少 80 天）"}

        usable = all_dates[65:-6]
        step = max(1, len(usable) // max(1, sample_dates_count))
        sample_dates = usable[::step][:sample_dates_count]
        sample_set = set(sample_dates)

        meta = {
            r[0]: r[1]
            for r in conn.execute("SELECT symbol, market FROM stocks WHERE is_st = 0 AND market IN ('main', 'chinext')").fetchall()
        }

        by_sym: Dict[str, List[Tuple]] = defaultdict(list)
        cur = conn.execute(
            "SELECT symbol, trade_date, open, high, low, close, volume, amount, change_pct FROM daily_bars ORDER BY symbol, trade_date ASC"
        )
        for row in cur:
            sym = row[0]
            if sym in meta:
                by_sym[sym].append(row[1:])
    finally:
        conn.close()

    # Single-pass evaluation across all stocks & all strategies
    stats: Dict[str, Dict[str, Any]] = {
        cfg["id"]: {"rets": [], "mfes": [], "maes": [], "pop7": 0}
        for cfg in strat_configs
    }

    for sym, bars in by_sym.items():
        n_bars = len(bars)
        if n_bars < 70:
            continue
        mkt = meta[sym]
        for pos in range(62, n_bars - 5):
            if bars[pos][_DT] not in sample_set:
                continue
            # Pre-check T+1 buyability once per (sym, pos)
            t0_c = bars[pos][_C]
            t1 = bars[pos + 1]
            entry = t1[_O]
            if entry <= 0 or t0_c <= 0:
                continue
            if entry >= t0_c * 1.095 and t1[_L] >= entry * 0.998:
                continue

            outcome = None
            for cfg in strat_configs:
                sid = cfg["id"]
                rules = cfg.get("stage2_rules") or {}
                if sid == "ma-bull-breakout":
                    hit = _eval_ma_bull_breakout(bars, pos, rules)
                elif sid == "bottom-volume-rebound":
                    hit = _eval_bottom_volume_rebound(bars, pos, rules)
                else:
                    hit = _eval_limit_up_family(bars, pos, mkt, rules)
                if not hit:
                    continue
                if outcome is None:
                    ret5 = (bars[pos + 5][_C] / entry - 1.0) * 100.0
                    mfe5 = (max(bars[k][_H] for k in range(pos + 1, pos + 6)) / entry - 1.0) * 100.0
                    mae5 = (min(bars[k][_L] for k in range(pos + 1, pos + 6)) / entry - 1.0) * 100.0
                    outcome = (ret5, mfe5, mae5)
                st = stats[sid]
                st["rets"].append(outcome[0])
                st["mfes"].append(outcome[1])
                st["maes"].append(outcome[2])
                if outcome[1] >= 7.0:
                    st["pop7"] += 1

    results: List[Dict[str, Any]] = []
    for cfg in strat_configs:
        sid = cfg["id"]
        ver = cfg.get("version", "v1.0")
        st = stats[sid]
        rets = st["rets"]
        n = len(rets)
        wins = [x for x in rets if x > 0]
        losses = [x for x in rets if x <= 0]
        avg_win = sum(wins) / len(wins) if wins else 0.0
        avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
        wl_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else None

        results.append({
            "strategy_id": sid,
            "name": cfg.get("name") or sid,
            "version": ver,
            "market_regime": cfg.get("market_regime") or "",
            "signals_total": n,
            "avg_daily_signals": round(n / len(sample_dates), 1),
            "win_5d_pct": round(len(wins) / n * 100.0, 1) if n else None,
            "pop_7_5d_pct": round(st["pop7"] / n * 100.0, 1) if n else None,
            "avg_ret_5d_pct": round(sum(rets) / n, 2) if n else None,
            "avg_mfe_5d_pct": round(sum(st["mfes"]) / n, 2) if n else None,
            "avg_mae_5d_pct": round(sum(st["maes"]) / n, 2) if n else None,
            "win_loss_ratio": wl_ratio,
        })

    results.sort(key=lambda r: r["avg_ret_5d_pct"] if r["avg_ret_5d_pct"] is not None else -999, reverse=True)

    saved_file = None
    if save_report:
        today_str = datetime.now().strftime("%Y-%m-%d")
        docs_dir = Path(__file__).resolve().parent.parent.parent / "docs" / "backtests"
        docs_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{today_str}_multi-strategy-compare.md"
        md_lines = [
            f"# 多策略横向回溯对比报告（{today_str}）",
            "",
            f"- **数据底座**：本地全量 SQLite（`{len(meta)}` 只沪深非 ST 主板/创业板 × 260 日腾讯前复权日线）",
            f"- **回测窗口**：`{sample_dates[0]}` 至 `{sample_dates[-1]}`，均匀抽样 **{len(sample_dates)} 个历史交易日**（严格 `trade_date <= T` 零未来函数，剔除 T+1 一字板）",
            "- **用途**：横向对比仓库内全部策略在同一历史窗口的胜率、爆发力与回撤，辅助按当前行情一键切换策略。",
            "",
            "## 策略横向对比总表",
            "",
            "| 策略（版本） | 总信号（日均） | 5日收盘胜率 | 5日爆发率(≥+7%) | 5日均收 | 5日均最高(MFE) | 5日均回撤(MAE) | 盈亏比 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for r in results:
            w5 = f"{r['win_5d_pct']}%" if r["win_5d_pct"] is not None else "--"
            p7 = f"{r['pop_7_5d_pct']}%" if r["pop_7_5d_pct"] is not None else "--"
            ar = f"{r['avg_ret_5d_pct']:+.2f}%" if r["avg_ret_5d_pct"] is not None else "--"
            mfe = f"+{r['avg_mfe_5d_pct']:.2f}%" if r["avg_mfe_5d_pct"] is not None else "--"
            mae = f"{r['avg_mae_5d_pct']:.2f}%" if r["avg_mae_5d_pct"] is not None else "--"
            wl = str(r["win_loss_ratio"]) if r["win_loss_ratio"] is not None else "--"
            md_lines.append(
                f"| **{r['name']}** (`{r['strategy_id']}@{r['version']}`) | {r['signals_total']}（{r['avg_daily_signals']}只） | {w5} | {p7} | {ar} | {mfe} | {mae} | {wl} |"
            )
        md_lines.append("")
        md_lines.append("## 策略适用场景速览")
        md_lines.append("")
        for r in results:
            md_lines.append(f"- **{r['name']}**（`{r['strategy_id']}@{r['version']}`）：{r['market_regime'] or '通用窗口'}")
        (docs_dir / fname).write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        saved_file = fname

    return {
        "ok": True,
        "window": f"{sample_dates[0]} ~ {sample_dates[-1]}",
        "sample_dates_count": len(sample_dates),
        "universe_count": len(meta),
        "report_filename": saved_file,
        "results": results,
    }
