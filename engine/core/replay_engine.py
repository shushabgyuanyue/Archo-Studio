"""Morning replay engine (dedup & noise suppression), A/B version comparison, and What-If rule simulation."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .config import load_strategy, now_iso
from .strategy_engine import run_screening_pipeline
from .ths_screener import ensure_default_replay_pack


def run_intraday_replay(
    date: str,
    replay_time: str,
    strategy_id: str,
    version: str = "v1.0",
    focus_symbols: Optional[List[str]] = None,
    rule_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Replay morning market events up to `replay_time`, deduplicating and suppressing irrelevant noise."""
    pack = ensure_default_replay_pack(date)
    strategy = load_strategy(strategy_id, version)
    irules = dict(strategy.get("intraday_rules") or {})
    s2rules = dict(strategy.get("stage2_rules") or {})
    if rule_overrides:
        for k, v in rule_overrides.items():
            if k in irules:
                irules[k] = v
            else:
                s2rules[k] = v

    if focus_symbols is None:
        screen_res = run_screening_pipeline(strategy_id, version, source="replay", date=date, rule_overrides=s2rules)
        focus_set = {s["symbol"] for s in screen_res["stage2_focus"]}
    else:
        focus_set = set(focus_symbols)

    trigger_gain = float(irules.get("trigger_gain_pct", 7.0))
    min_vol_ratio = float(irules.get("min_morning_vol_ratio_to_prev_day", 0.35))
    max_delay_sec = int(irules.get("max_data_delay_sec", 60))
    min_amount_yi = float(s2rules.get("min_daily_amount_yi", 3.0))

    alerts: List[Dict[str, Any]] = []
    new_anomalies: List[Dict[str, Any]] = []
    suppressed: List[Dict[str, Any]] = []
    seen_dedup = set()

    for evt in pack.get("intraday_anomalies", []):
        if evt["time"] > replay_time:
            continue
        if not evt.get("relevant", True) or evt.get("category") == "noise":
            suppressed.append({
                "time": evt["time"],
                "symbol": evt["symbol"],
                "name": evt["name"],
                "reason": "与当前策略订阅标的及规则无关，已抑制",
            })
            continue

        dkey = evt.get("dedup_key") or f"{evt['symbol']}_{evt['category']}"
        if dkey in seen_dedup:
            suppressed.append({
                "time": evt["time"],
                "symbol": evt["symbol"],
                "name": evt["name"],
                "reason": "同一触发事件去重，不重复打扰",
            })
            continue

        sym = evt["symbol"]
        in_focus = sym in focus_set
        delay = int(evt.get("data_delay_sec") or 0)
        is_stale = delay > max_delay_sec or evt.get("category") == "stale_warning"

        # Check strategy thresholds
        if evt.get("category") in ("trigger_gain", "new_anomaly"):
            chg = evt.get("change_pct")
            amt = evt.get("daily_amount_yi", 0)
            vrat = evt.get("vol_ratio_prev")
            if chg is None or chg < trigger_gain:
                suppressed.append({
                    "time": evt["time"],
                    "symbol": sym,
                    "name": evt["name"],
                    "reason": f"涨幅 {chg}% 未达策略触发阈值 +{trigger_gain:.1f}%",
                })
                continue
            if amt < min_amount_yi:
                suppressed.append({
                    "time": evt["time"],
                    "symbol": sym,
                    "name": evt["name"],
                    "reason": f"成交额 {amt:.1f} 亿 < {strategy['version']} 阈值 {min_amount_yi:.1f} 亿，已过滤",
                })
                continue
            if vrat is not None and vrat < min_vol_ratio:
                suppressed.append({
                    "time": evt["time"],
                    "symbol": sym,
                    "name": evt["name"],
                    "reason": f"早盘量能比 {vrat:.2f} < {strategy['version']} 阈值 {min_vol_ratio:.2f}",
                })
                continue

        seen_dedup.add(dkey)
        rule_hit = (
            f"数据延迟/缺失门禁（延迟 {delay}s > {max_delay_sec}s，不可作即时信号）"
            if is_stale
            else (
                f"命中「盘前重点 + 早盘涨幅 >= +{trigger_gain:.1f}%」触发复看"
                if in_focus
                else f"触发「盘中新异动（涨幅 >= +{trigger_gain:.1f}%）」策略观察"
            )
        )

        alert_obj = {
            "event_id": evt["event_id"],
            "time": evt["time"],
            "symbol": sym,
            "name": evt["name"],
            "what": evt["what"],
            "rule_hit": rule_hit,
            "evidence": evt["evidence"],
            "source": evt["source"],
            "change_pct": evt.get("change_pct"),
            "is_focus_hit": in_focus,
            "is_stale": is_stale,
            "delay_label": f"延迟｜截至 {evt['time']}（滞后{delay}s）" if is_stale else None,
            "chart_date": date,
        }
        alerts.append(alert_obj)

        if not in_focus and not is_stale and evt.get("category") == "new_anomaly":
            new_anomalies.append({
                "symbol": sym,
                "name": evt["name"],
                "sector": "算力题材",
                "latest_price": evt["bars"][-1]["close"] if evt.get("bars") else None,
                "change_pct": evt.get("change_pct"),
                "short_reason": f"盘中新异动 +{evt.get('change_pct', 0):.2f}% · 近月曾涨停",
                "why_included": evt["what"] + "。" + evt["evidence"],
                "still_to_confirm": ["盘前未入选，需额外核对大盘情绪与前排封单"],
                "bars": evt.get("bars") or [],
                "annotations": [],
                "is_new_anomaly": True,
                "data_time": f"{date} {evt['time']}",
            })

    return {
        "ok": True,
        "trade_date": date,
        "replay_time": replay_time,
        "strategy_id": strategy_id,
        "version": version,
        "is_demo": bool(pack.get("is_demo", True)),
        "alerts": alerts,
        "new_anomalies": new_anomalies,
        "suppressed": suppressed,
        "suppressed_count": len(suppressed),
        "positions": pack.get("positions", []),
        "unverifiable_history": pack.get("unverifiable_history", []),
        "note": "回放仅推送强相关规则变化，无任何自动下单动作。",
        "updated_at": now_iso(),
    }


def compare_strategies(
    date: str,
    replay_time: str,
    strategy_id: str,
    version_a: str = "v1.0",
    version_b: str = "v1.1",
) -> Dict[str, Any]:
    """Compare Version A vs Version B on the exact same historical date & point-in-time snapshot."""
    res_a = run_screening_pipeline(strategy_id, version_a, source="replay", date=date)
    res_b = run_screening_pipeline(strategy_id, version_b, source="replay", date=date)
    rep_a = run_intraday_replay(date, replay_time, strategy_id, version_a)
    rep_b = run_intraday_replay(date, replay_time, strategy_id, version_b)

    focus_a = {s["symbol"]: s for s in res_a["stage2_focus"]}
    focus_b = {s["symbol"]: s for s in res_b["stage2_focus"]}
    excl_a = {s["symbol"]: s for s in res_a["stage2_excluded"]}
    excl_b = {s["symbol"]: s for s in res_b["stage2_excluded"]}

    all_syms = sorted(set(focus_a) | set(focus_b))
    only_a: List[Dict[str, Any]] = []
    only_b: List[Dict[str, Any]] = []
    both_divergent: List[Dict[str, Any]] = []
    both_same: List[Dict[str, Any]] = []

    alerts_a_by_sym = {a["symbol"]: a for a in rep_a["alerts"]}
    alerts_b_by_sym = {a["symbol"]: a for a in rep_b["alerts"]}

    for sym in all_syms:
        in_a = sym in focus_a
        in_b = sym in focus_b
        if in_a and not in_b:
            only_a.append({
                "symbol": sym,
                "name": focus_a[sym]["name"],
                "group": "only_a",
                "reason_a": focus_a[sym]["why_included"],
                "reason_b": excl_b.get(sym, {}).get("exclude_reason", "未通过 B 版二筛规则"),
                "rule_diff": _diff_rules(res_a["strategy"]["stage2_rules"], res_b["strategy"]["stage2_rules"]),
                "alert_a": alerts_a_by_sym.get(sym),
                "alert_b": alerts_b_by_sym.get(sym),
                "stock": focus_a[sym],
            })
        elif in_b and not in_a:
            only_b.append({
                "symbol": sym,
                "name": focus_b[sym]["name"],
                "group": "only_b",
                "reason_a": excl_a.get(sym, {}).get("exclude_reason", "未通过 A 版二筛规则"),
                "reason_b": focus_b[sym]["why_included"],
                "rule_diff": _diff_rules(res_a["strategy"]["stage2_rules"], res_b["strategy"]["stage2_rules"]),
                "alert_a": alerts_a_by_sym.get(sym),
                "alert_b": alerts_b_by_sym.get(sym),
                "stock": focus_b[sym],
            })
        else:
            aa = alerts_a_by_sym.get(sym)
            ab = alerts_b_by_sym.get(sym)
            if bool(aa) != bool(ab) or (aa and ab and aa.get("rule_hit") != ab.get("rule_hit")):
                both_divergent.append({
                    "symbol": sym,
                    "name": focus_a[sym]["name"],
                    "group": "both_divergent",
                    "reason_a": focus_a[sym]["why_included"],
                    "reason_b": focus_b[sym]["why_included"],
                    "divergence": f"盘中提醒分歧：A 版（{aa['rule_hit'] if aa else '无提醒'}） vs B 版（{ab['rule_hit'] if ab else '无提醒'}）",
                    "alert_a": aa,
                    "alert_b": ab,
                    "stock": focus_a[sym],
                })
            else:
                both_same.append({
                    "symbol": sym,
                    "name": focus_a[sym]["name"],
                    "group": "both_same",
                    "reason_a": focus_a[sym]["why_included"],
                    "reason_b": focus_b[sym]["why_included"],
                    "alert_a": aa,
                    "alert_b": ab,
                    "stock": focus_a[sym],
                })

    # Alert-level diff summary
    alert_ids_a = {a["event_id"]: a for a in rep_a["alerts"]}
    alert_ids_b = {a["event_id"]: a for a in rep_b["alerts"]}
    alert_diffs = []
    for eid in sorted(set(alert_ids_a) | set(alert_ids_b)):
        if eid in alert_ids_a and eid not in alert_ids_b:
            a = alert_ids_a[eid]
            alert_diffs.append({
                "symbol": a["symbol"],
                "name": a["name"],
                "time": a["time"],
                "diff": f"仅 {version_a} 推送：{a['what']}（{version_b} 因更严成交额/量能比规则已过滤）",
            })
        elif eid in alert_ids_b and eid not in alert_ids_a:
            b = alert_ids_b[eid]
            alert_diffs.append({
                "symbol": b["symbol"],
                "name": b["name"],
                "time": b["time"],
                "diff": f"仅 {version_b} 推送：{b['what']}",
            })

    return {
        "ok": True,
        "trade_date": date,
        "replay_time": replay_time,
        "is_demo": True,
        "strategy_id": strategy_id,
        "version_a": version_a,
        "version_b": version_b,
        "rules_a": res_a["strategy"]["stage2_rules"],
        "rules_b": res_b["strategy"]["stage2_rules"],
        "rule_diffs": _diff_rules(res_a["strategy"]["stage2_rules"], res_b["strategy"]["stage2_rules"]),
        "summary": {
            "count_a": len(focus_a),
            "count_b": len(focus_b),
            "only_a": len(only_a),
            "only_b": len(only_b),
            "both_divergent": len(both_divergent),
            "both_same": len(both_same),
            "alerts_a": len(rep_a["alerts"]),
            "alerts_b": len(rep_b["alerts"]),
        },
        "only_a": only_a,
        "only_b": only_b,
        "both_divergent": both_divergent,
        "both_same": both_same,
        "alert_diffs": alert_diffs,
        "unverifiable_items": rep_a.get("unverifiable_history", []),
        "switch_review": {
            "window_note": "复查周期与切换标准尚待用户最终定稿；以下仅展示市场特征、近期证据与反例，供人工决定保留/观察/切换。",
            "market_fit": res_a["strategy"].get("market_regime", ""),
            "recent_evidence": [
                "002261 拓维信息：涨停后缩量收窄 8.8%，早盘 +7.48% 放量突破且板块助攻，两版均命中",
                "002460 赣锋锂业：v1.0 纳入但早盘冲高回落破均价线（反例），v1.1 通过 12% 振幅与 5 亿成交额阈值提前过滤",
            ],
            "recommendation_options": ["保留当前 v1.0", "继续观察 5 个交易日", "切换至 v1.1（不覆盖旧持仓复核规则）"],
        },
    }


def run_whatif_simulation(
    date: str,
    replay_time: str,
    strategy_id: str,
    version: str,
    param_name: str,
    new_value: float,
) -> Dict[str, Any]:
    """Single-rule what-if simulation on the same market snapshot."""
    base_screen = run_screening_pipeline(strategy_id, version, source="replay", date=date)
    sim_screen = run_screening_pipeline(
        strategy_id, version, source="replay", date=date, rule_overrides={param_name: new_value}
    )
    base_rep = run_intraday_replay(date, replay_time, strategy_id, version)
    sim_rep = run_intraday_replay(
        date, replay_time, strategy_id, version, rule_overrides={param_name: new_value}
    )

    base_syms = {s["symbol"]: s for s in base_screen["stage2_focus"]}
    sim_syms = {s["symbol"]: s for s in sim_screen["stage2_focus"]}
    sim_excl = {s["symbol"]: s for s in sim_screen["stage2_excluded"]}

    entered = [{"symbol": sym, "name": sim_syms[sym]["name"], "reason": sim_syms[sym]["why_included"]} for sym in sim_syms if sym not in base_syms]
    exited = [{"symbol": sym, "name": base_syms[sym]["name"], "reason": sim_excl.get(sym, {}).get("exclude_reason", "新规则排除")} for sym in base_syms if sym not in sim_syms]

    return {
        "ok": True,
        "is_simulation": True,
        "disclaimer": "推演结果仅用于规则敏感度对比，不能当作真实收益。",
        "param": param_name,
        "new_value": new_value,
        "entered": entered,
        "exited": exited,
        "base_alert_count": len(base_rep["alerts"]),
        "sim_alert_count": len(sim_rep["alerts"]),
    }


def _diff_rules(ra: Dict[str, Any], rb: Dict[str, Any]) -> List[Dict[str, Any]]:
    labels = {
        "max_tight_amplitude_pct": "近5日收窄振幅上限 (%)",
        "max_volume_shrink_ratio": "整理期缩量比上限",
        "min_daily_amount_yi": "最小日成交额 (亿元)",
        "max_consolidation_days": "最长整理天数",
    }
    diffs = []
    for k in sorted(set(ra) | set(rb)):
        if ra.get(k) != rb.get(k):
            diffs.append({
                "key": k,
                "label": labels.get(k, k),
                "a": ra.get(k),
                "b": rb.get(k),
            })
    return diffs
