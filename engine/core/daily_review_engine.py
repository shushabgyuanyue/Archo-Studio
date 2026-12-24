"""Post-close 4-dimension Strategy, Intraday Ranking & Battle-Card Audit Engine (strictly read-only).

Answers the 4 core post-close review questions using ONLY persisted runs + local SQLite daily bars:
1. 今天这个策略是否有效？ (Focus pool win rate, red rate, verdict)
2. 收益率如何？ (Strategy open-to-close avg return, breakout-only return vs user's recorded PnL)
3. 盘中排序策略效果如何？ (Priority-ranked Top 5 vs rest of >=+7% queue: limit-up rate & open-to-close return)
4. 作战卡指导有没有意义？ (Triggered breakout vs untriggered discipline-saved losses vs stop-loss hits)
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import get_data_dir, list_strategies
from .local_kline_store import get_kline_db_path
from .market_pulse import _is_limit_up, compute_market_pulse_readonly
from .run_service import _load_index_readonly, _read_json_readonly, _run_path

_DAILY_REVIEW_CACHE: Dict[tuple, Dict[str, Any]] = {}


def _load_bars_for_date_pair(
    prev_date: str,
    review_date: str,
    data_dir: Optional[Path] = None,
) -> Dict[str, Dict[str, Any]]:
    """Read-only SQLite join returning prev_close + review_date OHLCV for all non-ST Main+ChiNext stocks."""
    db_path = get_kline_db_path(data_dir)
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT s.symbol, s.name, s.market, s.sector,
                   b1.close AS prev_close, b1.amount AS prev_amount,
                   b2.open, b2.high, b2.low, b2.close, b2.amount, b2.change_pct, b2.turnover_pct
            FROM stocks s
            JOIN daily_bars b1 ON s.symbol = b1.symbol AND b1.trade_date = ?
            JOIN daily_bars b2 ON s.symbol = b2.symbol AND b2.trade_date = ?
            WHERE s.is_st = 0 AND s.market IN ('main', 'chinext') AND b1.close > 0 AND b2.open > 0
            """,
            (prev_date, review_date),
        ).fetchall()
    finally:
        conn.close()

    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        prev_c = float(r["prev_close"])
        o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
        chg = float(r["change_pct"])
        open_pct = round((o / prev_c - 1.0) * 100.0, 2)
        from_open = round((c / o - 1.0) * 100.0, 2)
        max_from_open = round((h / o - 1.0) * 100.0, 2)
        min_from_open = round((l / o - 1.0) * 100.0, 2)
        is_lu = _is_limit_up(c, prev_c, r["market"], chg)
        is_yizi = open_pct >= 9.5 and l >= o * 0.998 and h <= o * 1.002
        out[r["symbol"]] = {
            "symbol": r["symbol"],
            "name": r["name"],
            "market": r["market"],
            "sector": r["sector"] or "未分类",
            "prev_close": prev_c,
            "prev_amount_yi": round(float(r["prev_amount"] or 0.0) / 1e8, 2),
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "open_pct": open_pct,
            "close_pct": round(chg, 2),
            "from_open_pct": from_open,
            "max_from_open_pct": max_from_open,
            "min_from_open_pct": min_from_open,
            "amount_yi": round(float(r["amount"] or 0.0) / 1e8, 2),
            "turnover_pct": round(float(r["turnover_pct"] or 0.0), 1),
            "is_limit_up": is_lu,
            "is_yizi": is_yizi,
        }
    return out


def _available_review_dates(data_dir: Optional[Path] = None) -> List[str]:
    db_path = get_kline_db_path(data_dir)
    if not db_path.exists():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date DESC LIMIT 260").fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


def _find_prev_run_for_review(prev_date: str, data_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    idx = _load_index_readonly(data_dir)
    runs = idx.get("runs") or []
    # Strictly match exact trade_date == prev_date (never silently mismatch an older day's picks)
    for r in runs:
        if r.get("trade_date") == prev_date and r.get("status") == "completed" and not r.get("is_demo"):
            full = _read_json_readonly(_run_path(r["run_id"], data_dir))
            if full:
                return full
    return None


def _score_open_queue_item(item: Dict[str, Any], focus_set: set, sec_counts: Counter) -> float:
    """Replicate Ops Workbench priority scoring using ONLY pre-open/open-time info (zero lookahead)."""
    score = 0.0
    in_focus = item["symbol"] in focus_set
    if in_focus:
        score += 240.0 + 140.0
    score += 60.0  # >= +7% hard line
    sc = sec_counts.get(item["sector"], 0) if item["sector"] not in ("未分类", "其它行业", "") else 0
    if sc >= 3:
        score += 22.0
    if item["prev_amount_yi"] >= 10.0:
        score += 12.0
    if item["open_pct"] >= 2.0:
        score += 8.0
    score += min(20.0, max(-5.0, item["open_pct"]))
    return round(score, 1)


def build_daily_review_readonly(
    review_date: Optional[str] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Compute 4-dimension post-close audit for `review_date` (defaults to latest closed date in SQLite).
    Cached in-memory keyed by (review_date, db_mtime, index_mtime) for <2ms repeated loads.
    """
    db_path = get_kline_db_path(data_dir)
    idx_path = (data_dir or get_data_dir()) / "runs" / "index.json"
    db_mt = db_path.stat().st_mtime if db_path.exists() else 0.0
    idx_mt = idx_path.stat().st_mtime if idx_path.exists() else 0.0
    cache_key = (review_date or "__latest__", str(data_dir or ""), db_mt, idx_mt)
    cached = _DAILY_REVIEW_CACHE.get(cache_key)
    if cached is not None:
        return cached

    dates = _available_review_dates(data_dir)
    if len(dates) < 2:
        return {"ok": False, "error": "本地日线库可用交易日不足 2 天，无法执行收盘回溯"}

    target_dt = review_date if (review_date and review_date in dates) else dates[0]
    t_idx = dates.index(target_dt)
    if t_idx + 1 >= len(dates):
        return {"ok": False, "error": f"{target_dt} 缺少前一交易日数据"}
    prev_dt = dates[t_idx + 1]

    bars_map = _load_bars_for_date_pair(prev_dt, target_dt, data_dir=data_dir)
    if not bars_map:
        return {"ok": False, "error": f"未找到 {prev_dt} → {target_dt} 的完整行情对"}

    prev_run = _find_prev_run_for_review(prev_dt, data_dir=data_dir)
    focus_cands = [c for c in ((prev_run or {}).get("candidates") or []) if c.get("decision") == "入选"]
    focus_set = {c["symbol"] for c in focus_cands}

    # --- 1. 策略有效性 & 收益率 & 4. 作战卡指导价值 ---
    stock_rows: List[Dict[str, Any]] = []
    triggered_brk: List[Dict[str, Any]] = []
    untriggered_brk: List[Dict[str, Any]] = []
    hit_stop_list: List[Dict[str, Any]] = []

    for c in focus_cands:
        sym = c["symbol"]
        b = bars_map.get(sym)
        bc = c.get("battle_card") or {}
        brk = bc.get("breakout_alert_price")
        stp = bc.get("stop_alert_price")
        if not b:
            stock_rows.append({
                "symbol": sym,
                "name": c.get("name") or sym,
                "status": "未获取",
                "breakout_price": brk,
                "stop_price": stp,
                "hit_breakout": False,
                "hit_stop": False,
                "verdict": "当日停牌或未获取行情",
            })
            continue

        hit_brk = brk is not None and b["high"] >= float(brk)
        hit_stp = stp is not None and b["low"] <= float(stp)
        open_below_stp = stp is not None and b["open"] < float(stp)
        if hit_brk and not open_below_stp:
            sim_action = "触发买入"
            sim_entry = round(max(b["open"], float(brk)), 2)
            sim_ret = round((b["close"] / sim_entry - 1.0) * 100.0, 2)
            sim_max = round((b["high"] / sim_entry - 1.0) * 100.0, 2)
            verdict = f"触发突破({float(brk):.2f})，模拟买 {sim_entry:.2f}，最高 +{sim_max:.1f}%"
        elif open_below_stp:
            sim_action = "破位放弃"
            sim_entry = None
            sim_ret = None
            sim_max = None
            verdict = f"竞价破防守({float(stp):.2f})，按纪律放弃"
        elif hit_stp:
            sim_action = "空仓观望"
            sim_entry = None
            sim_ret = None
            sim_max = None
            verdict = f"未破突破位且盘中破防守({float(stp):.2f})"
        else:
            sim_action = "空仓观望"
            sim_entry = None
            sim_ret = None
            sim_max = None
            verdict = "未触及突破预警，按纪律观望"

        row = {
            "symbol": sym,
            "name": b["name"],
            "sector": b["sector"],
            "prev_close": b["prev_close"],
            "open": b["open"],
            "high": b["high"],
            "low": b["low"],
            "close": b["close"],
            "open_pct": b["open_pct"],
            "close_pct": b["close_pct"],
            "from_open_pct": b["from_open_pct"],
            "max_from_open_pct": b["max_from_open_pct"],
            "amount_yi": b["amount_yi"],
            "breakout_price": brk,
            "stop_price": stp,
            "hit_breakout": hit_brk,
            "hit_stop": hit_stp,
            "is_limit_up": b["is_limit_up"],
            "sim_action": sim_action,
            "sim_entry_price": sim_entry,
            "sim_close_ret_pct": sim_ret,
            "sim_max_ret_pct": sim_max,
            "verdict": verdict,
        }
        stock_rows.append(row)
        if hit_brk:
            triggered_brk.append(row)
        else:
            untriggered_brk.append(row)
        if hit_stp:
            hit_stop_list.append(row)

    valid_focus = [r for r in stock_rows if r.get("close_pct") is not None]
    n_f = len(valid_focus)
    red_cnt = sum(1 for r in valid_focus if r["close_pct"] > 0)
    open_win_cnt = sum(1 for r in valid_focus if r["from_open_pct"] > 0)
    lu_cnt = sum(1 for r in valid_focus if r.get("is_limit_up"))
    avg_close = round(sum(r["close_pct"] for r in valid_focus) / n_f, 2) if n_f else None
    avg_from_open = round(sum(r["from_open_pct"] for r in valid_focus) / n_f, 2) if n_f else None
    avg_max_pop = round(sum(r["max_from_open_pct"] for r in valid_focus) / n_f, 2) if n_f else None
    red_rate = round(red_cnt / n_f * 100.0, 1) if n_f else None
    open_win_rate = round(open_win_cnt / n_f * 100.0, 1) if n_f else None

    if n_f == 0:
        strat_grade = "无昨日样本"
        strat_summary = f"{prev_dt} 未找到已保存的策略运行记录，暂无法判卷。"
    elif (avg_from_open is not None and avg_from_open >= 0.8) or (red_rate is not None and red_rate >= 60):
        strat_grade = "今日有效"
        strat_summary = f"重点池 {n_f} 只收红 {red_cnt} 只（{red_rate}%），开盘买均收 {avg_from_open:+.2f}%，盘中均最高冲 +{avg_max_pop:.2f}%。"
    elif avg_from_open is not None and avg_from_open >= -0.5:
        strat_grade = "中性分化"
        strat_summary = f"重点池 {n_f} 只收红 {red_cnt} 只（{red_rate}%），开盘买均收 {avg_from_open:+.2f}%，仅局部结构有溢价。"
    else:
        strat_grade = "今日偏弱"
        strat_summary = f"重点池 {n_f} 只收红 {red_cnt} 只（{red_rate}%），盲目开盘全买均收 {avg_from_open:+.2f}%，退潮环境需靠作战卡控仓。"

    # Battle card effectiveness audit
    trig_avg_close = round(sum(r["close_pct"] for r in triggered_brk) / len(triggered_brk), 2) if triggered_brk else None
    trig_avg_pop = round(sum(r["max_from_open_pct"] for r in triggered_brk) / len(triggered_brk), 2) if triggered_brk else None
    untrig_avg_open = round(sum(r["from_open_pct"] for r in untriggered_brk) / len(untriggered_brk), 2) if untriggered_brk else None

    if n_f == 0:
        bc_grade = "无样本"
        bc_summary = "无昨日作战卡记录。"
    elif untriggered_brk and untrig_avg_open is not None and untrig_avg_open < -0.5:
        bc_grade = "指导有效"
        bc_summary = (
            f"「不破突破价不买」挡掉 {len(untriggered_brk)} 只弱势股（均亏 {untrig_avg_open:+.2f}%）；"
            + (f"触发突破的 {len(triggered_brk)} 只收盘均涨 {trig_avg_close:+.2f}%（最高冲 +{trig_avg_pop:.1f}%）。" if triggered_brk else "今日无票触发突破，纪律保住空仓。")
        )
    elif triggered_brk and trig_avg_close is not None and trig_avg_close > 0:
        bc_grade = "指导有效"
        bc_summary = f"触发突破的 {len(triggered_brk)} 只收盘均涨 {trig_avg_close:+.2f}%（盘中最高冲 +{trig_avg_pop:.1f}%）。"
    else:
        bc_grade = "中性"
        bc_summary = f"触发突破 {len(triggered_brk)} 只，未触发 {len(untriggered_brk)} 只，触及防守 {len(hit_stop_list)} 只。"

    # --- 3. 盘中排序策略效果回溯（严格按开盘竞价 >= +7% 可买标的，零未来函数排序：Top 5 vs 其余） ---
    open7_buyable = [
        b for b in bars_map.values()
        if b["open_pct"] >= 7.0
        and not b["is_yizi"]
        and not (b["market"] == "main" and b["open_pct"] > 12.0)
        and not (b["market"] == "chinext" and b["open_pct"] > 22.0)
    ]
    sec_counts = Counter(b["sector"] for b in open7_buyable if b["sector"] not in ("未分类", "其它行业", ""))
    scored_queue = [
        {**b, "rank_score": _score_open_queue_item(b, focus_set, sec_counts), "in_focus": b["symbol"] in focus_set}
        for b in open7_buyable
    ]
    scored_queue.sort(key=lambda x: x["rank_score"], reverse=True)

    def _agg_bucket(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        m = len(items)
        if not m:
            return {"count": 0, "lu_rate_pct": None, "win_open_pct": None, "avg_from_open_pct": None, "avg_close_pct": None}
        return {
            "count": m,
            "lu_rate_pct": round(sum(1 for x in items if x["is_limit_up"]) / m * 100.0, 1),
            "win_open_pct": round(sum(1 for x in items if x["from_open_pct"] > 0) / m * 100.0, 1),
            "avg_from_open_pct": round(sum(x["from_open_pct"] for x in items) / m, 2),
            "avg_close_pct": round(sum(x["close_pct"] for x in items) / m, 2),
        }

    top5 = scored_queue[:5]
    rest = scored_queue[5:]
    all_q_agg = _agg_bucket(scored_queue)
    top5_agg = _agg_bucket(top5)
    rest_agg = _agg_bucket(rest)

    if not scored_queue:
        rank_grade = "无≥7%竞价样本"
        rank_summary = f"{target_dt} 无可买竞价 ≥ +7% 异动标的。"
    elif top5_agg["avg_from_open_pct"] is not None and rest_agg["avg_from_open_pct"] is not None:
        diff = round(top5_agg["avg_from_open_pct"] - rest_agg["avg_from_open_pct"], 2)
        if top5_agg["avg_from_open_pct"] > 0 and diff >= 0:
            rank_grade = "排序有效"
            rank_summary = f"前5名开盘买均收 {top5_agg['avg_from_open_pct']:+.2f}%（封板 {top5_agg['lu_rate_pct']}%），跑赢其余队列 {diff:+.2f}%。"
        elif diff > 0:
            rank_grade = "相对抗跌"
            rank_summary = f"竞价≥7%整体回落（全池均收 {all_q_agg['avg_from_open_pct']:+.2f}%），但前5名少亏 {diff:+.2f}%。"
        else:
            rank_grade = "高开过热警告"
            rank_summary = f"前5名开盘买均收 {top5_agg['avg_from_open_pct']:+.2f}%（落后其余 {diff:+.2f}%），提示竞价过高易被砸盘，宜剔除≥+8.5%一致高开。"
    else:
        rank_grade = "样本偏少"
        rank_summary = f"全市场可买竞价≥7%共 {len(scored_queue)} 只，开盘买均收 {all_q_agg['avg_from_open_pct']:+.2f}%，封板率 {all_q_agg['lu_rate_pct']}%。"

    # --- 模拟盘严格按作战卡执行的汇总收益率（无需上传实盘截图即可独立运行） ---
    sim_trades = [r for r in valid_focus if r.get("sim_action") == "触发买入" and r.get("sim_close_ret_pct") is not None]
    if n_f == 0:
        sim_return_pct = None
        sim_max_pop_pct = None
        discipline_alpha = None
        sim_summary = f"{prev_dt} 无重点池样本，当日模拟盘空仓。"
    elif sim_trades:
        sim_return_pct = round(sum(r["sim_close_ret_pct"] for r in sim_trades) / len(sim_trades), 2)
        sim_max_pop_pct = round(sum(r["sim_max_ret_pct"] for r in sim_trades) / len(sim_trades), 2)
        discipline_alpha = round(sim_return_pct - avg_from_open, 2) if avg_from_open is not None else None
        sim_summary = (
            f"按作战卡模拟成交 {len(sim_trades)} 只（空仓避开 {n_f - len(sim_trades)} 只），"
            f"模拟收盘 {sim_return_pct:+.2f}%（盘中最高 +{sim_max_pop_pct:.2f}%），"
            f"较盲目开盘全买（{avg_from_open:+.2f}%）超额 {discipline_alpha:+.2f}%。"
        )
    else:
        sim_return_pct = 0.0
        sim_max_pop_pct = 0.0
        discipline_alpha = round(0.0 - avg_from_open, 2) if avg_from_open is not None else None
        sim_summary = (
            f"重点池 {n_f} 只均未触及突破预警，模拟盘严格空仓 0.00%，"
            f"较盲目开盘全买（{avg_from_open:+.2f}%）躲过 {abs(discipline_alpha or 0.0):.2f}% 回撤。"
        )

    # --- 基于当日盘面脉搏 + 模拟盘判卷，给出「当下可尝试切换的策略」建议 ---
    all_strats_map = {s["id"]: s for s in list_strategies()}
    run_strat = (prev_run or {}).get("strategy") or {}
    cur_strat_id = run_strat.get("id") or "limit-up-tight"
    cur_strat_meta = all_strats_map.get(cur_strat_id) or {}
    cur_strat_name = cur_strat_meta.get("name") or run_strat.get("name") or cur_strat_id
    cur_strat_ver = run_strat.get("version") or cur_strat_meta.get("latest_version") or ""
    cur_intraday_rules = cur_strat_meta.get("intraday_rules") or {}
    pulse = compute_market_pulse_readonly(target_dt, data_dir=data_dir)
    prem = pulse.get("next_day_avg_pct") if pulse.get("ok") else None
    blast = pulse.get("blown_rate_pct") if pulse.get("ok") else None

    def _strat_pick(sid: str, reason: str, action: str = "switch") -> Dict[str, Any]:
        meta_s = all_strats_map.get(sid) or {}
        vers = meta_s.get("versions") or []
        raw_v = meta_s.get("latest_version") or (vers[-1] if vers else "v1.0")
        ver = raw_v.get("version", "v1.0") if isinstance(raw_v, dict) else str(raw_v)
        return {
            "action": action,
            "strategy_id": sid,
            "strategy_name": meta_s.get("name") or sid,
            "version": ver,
            "reason": reason,
            "market_pulse_note": (
                f"当日大盘脉搏：昨涨停溢价 {prem:+.2f}% · 炸板率 {blast:.1f}%"
                if (prem is not None and blast is not None)
                else ""
            ),
        }

    if strat_grade == "今日有效" and rank_grade != "高开过热警告":
        strat_rec = _strat_pick(
            cur_strat_id,
            f"当前策略今日收红 {red_rate}%、模拟收盘 {sim_return_pct:+.2f}%，市场承接与策略匹配度良好，建议继续沿用。",
            action="keep",
        )
    elif rank_grade == "高开过热警告" or (blast is not None and blast >= 35.0) or (prem is not None and prem < 0.0):
        # 退潮 / 高开砸盘 / 炸板偏高：建议切向分歧反包或缩量低吸
        if cur_strat_id != "limit-up-pullback" and "limit-up-pullback" in all_strats_map and (prem is None or prem >= -1.0):
            strat_rec = _strat_pick(
                "limit-up-pullback",
                f"当前一致高开易被砸盘（前5均收 {top5_agg['avg_from_open_pct']:+.2f}%），可尝试切换「首板分歧反包」避开一致性追高、博弈分歧转一致溢价；防守型也可选「缩量回踩均线企稳」。"
                if top5_agg.get("avg_from_open_pct") is not None
                else "当前短线追高容错率偏低，建议尝试切换「首板分歧反包」博弈弱转强，或切换「缩量回踩均线企稳」防守。",
            )
        elif cur_strat_id != "bottom-volume-rebound" and "bottom-volume-rebound" in all_strats_map:
            strat_rec = _strat_pick(
                "bottom-volume-rebound",
                "当前短线溢价转负、追高吃面风险大，建议尝试切换「缩量回踩均线企稳」以低吸防守为主，控制回撤。",
            )
        else:
            strat_rec = _strat_pick(cur_strat_id, "当前退潮窗口宜控仓观望，严格按作战卡突破位轻仓试错。", action="keep")
    elif strat_grade == "今日偏弱":
        alt_id = "ma-bull-breakout" if cur_strat_id != "ma-bull-breakout" and "ma-bull-breakout" in all_strats_map else "limit-up-pullback"
        strat_rec = _strat_pick(
            alt_id,
            f"当前策略今日偏弱（重点池收红 {red_rate}%），若连板接力持续降温，可尝试切换趋势/分歧类策略观察风格轮动。",
        )
    else:
        strat_rec = _strat_pick(
            cur_strat_id,
            "当前盘面中性分化，可先维持原策略并严守作战卡突破/防守纪律，待情绪明朗后再切换。",
            action="keep",
        )

    result = {
        "ok": True,
        "review_date": target_dt,
        "prev_date": prev_dt,
        "available_dates": dates,
        "strategy": {
            "id": cur_strat_id,
            "name": cur_strat_name,
            "version": cur_strat_ver,
            "intraday_rules": cur_intraday_rules,
            "run_id": (prev_run or {}).get("run_id"),
        },
        "paper_trading": {
            "executed_count": len(sim_trades),
            "skipped_count": max(0, n_f - len(sim_trades)),
            "sim_return_pct": sim_return_pct,
            "sim_max_pop_pct": sim_max_pop_pct,
            "blind_open_return_pct": avg_from_open,
            "discipline_alpha_pct": discipline_alpha,
            "summary": sim_summary,
        },
        "strategy_recommendation": strat_rec,
        "strategy_audit": {
            "grade": strat_grade,
            "summary": strat_summary,
            "focus_count": n_f,
            "red_count": red_cnt,
            "red_rate_pct": red_rate,
            "open_win_rate_pct": open_win_rate,
            "limit_up_count": lu_cnt,
            "avg_close_pct": avg_close,
            "avg_from_open_pct": avg_from_open,
            "avg_max_pop_pct": avg_max_pop,
        },
        "ranking_audit": {
            "grade": rank_grade,
            "summary": rank_summary,
            "total_buyable_open7": len(scored_queue),
            "all": all_q_agg,
            "top5": top5_agg,
            "rest": rest_agg,
            "top5_samples": [
                {
                    "symbol": x["symbol"],
                    "name": x["name"],
                    "open_pct": x["open_pct"],
                    "close_pct": x["close_pct"],
                    "from_open_pct": x["from_open_pct"],
                    "is_limit_up": x["is_limit_up"],
                    "rank_score": x["rank_score"],
                }
                for x in top5
            ],
        },
        "battle_card_audit": {
            "grade": bc_grade,
            "summary": bc_summary,
            "triggered_count": len(triggered_brk),
            "triggered_avg_close_pct": trig_avg_close,
            "triggered_avg_pop_pct": trig_avg_pop,
            "untriggered_count": len(untriggered_brk),
            "untriggered_avg_open_pct": untrig_avg_open,
            "hit_stop_count": len(hit_stop_list),
        },
        "stock_rows": stock_rows,
    }
    if len(_DAILY_REVIEW_CACHE) > 64:
        _DAILY_REVIEW_CACHE.clear()
    _DAILY_REVIEW_CACHE[cache_key] = result
    return result
