"""Unified single-run screening service shared by MCP, CLI, and read-only Studio UI.

Design guarantees:
1. Stage 1 sole source is Tonghuashun iWenCai (`iwencai_live`, `iwencai_import`, or explicit `demo`).
   Never falls back to Eastmoney, never backfills old watchlists, never masks demo data as live data.
2. Strategy rules are read from a single versioned source: `skills/strategies/<id>/<version>.yaml`
   and `skills/strategies/<id>/SKILL.md`. No duplicated hardcoded thresholds.
3. Every run has an immutable `run_id` and monotonic `seq`, persisted atomically to `data/runs/<run_id>.json`.
   - Duplicate requests (same `idempotency_key`) return the existing `run_id` without creating duplicates.
   - Out-of-order late completions of an older run (`seq < latest_seq`) never overwrite the newer active run.
   - Failed runs preserve the failure record while exposing `previous_success` with explicit date & status.
4. Read APIs (`get_run_readonly`, `list_runs_readonly`) perform ZERO network calls, ZERO backtests,
   ZERO settlements, and ZERO filesystem writes.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import get_data_dir, load_strategy, now_iso
from .focus_enrichment import (
    analyze_5m_structure,
    build_focus_annotations_and_watch_lines,
    build_operation_rehearsal,
    build_stage2_exclusion_breakdown,
    fetch_5m_klines_eastmoney,
    save_watch_lines_for_symbol,
)
from .local_kline_store import (
    compare_local_vs_iwencai,
    load_bars_for_symbol_readonly,
    screen_local_universe,
)
from .market_pulse import compute_market_pulse_readonly
from .preopen_triage import (
    evaluate_preopen_triage,
    fetch_dual_source_quotes,
    fetch_stock_news_batch,
    load_universe_meta_readonly,
    scan_intraday_anomalies,
)
from .strategy_engine import evaluate_stage2_stock
from .ths_screener import (
    ensure_default_replay_pack,
    fetch_daily_klines_eastmoney,
    screen_from_symbols_text,
    screen_from_ths_file,
    screen_via_iwencai,
)

_RUN_LOCK = threading.RLock()

SOURCE_LABELS = {
    "iwencai_live": "问财直读",
    "iwencai_import": "问财导入",
    "local_db": "自建库初筛",
    "demo": "演示",
}

DECISION_TO_STATUS = {
    "入选": "focus",
    "排除": "excluded",
    "待核实": "unverified",
}

STATUS_TO_DECISION = {
    "focus": "入选",
    "excluded": "排除",
    "unverified": "待核实",
}


def _runs_dir(data_dir: Optional[Path] = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    return base / "runs"


def _index_path(data_dir: Optional[Path] = None) -> Path:
    return _runs_dir(data_dir) / "index.json"


def _run_path(run_id: str, data_dir: Optional[Path] = None) -> Path:
    safe_id = Path(run_id).name
    return _runs_dir(data_dir) / f"{safe_id}.json"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json_readonly(path: Path) -> Optional[Dict[str, Any]]:
    """Pure read-only JSON loader. Never creates directories or files."""
    if not path.exists() or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _empty_index() -> Dict[str, Any]:
    return {
        "next_seq": 1,
        "latest_run_id": None,
        "latest_run_seq": 0,
        "latest_success_run_id": None,
        "latest_success_seq": 0,
        "idempotency_map": {},
        "runs": [],
    }


def _load_index_readonly(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    data = _read_json_readonly(_index_path(data_dir))
    return data if isinstance(data, dict) else _empty_index()


def _summarize_run(run: Dict[str, Any]) -> Dict[str, Any]:
    counts = run.get("counts") or {}
    return {
        "run_id": run["run_id"],
        "seq": run["seq"],
        "strategy_id": run["strategy"]["id"],
        "strategy_name": run["strategy"]["name"],
        "strategy_version": run["strategy"]["version"],
        "trade_date": run.get("trade_date"),
        "source_mode": run["stage1"]["source_mode"],
        "source_label": run["stage1"]["source_label"],
        "is_demo": bool(run.get("is_demo")),
        "data_as_of": run.get("data_as_of"),
        "status": run.get("status"),
        "status_label": run.get("status_label"),
        "error": run.get("error"),
        "counts": counts,
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
    }


def _update_index_for_run(run: Dict[str, Any], idempotency_key: Optional[str] = None, data_dir: Optional[Path] = None) -> None:
    idx = _load_index_readonly(data_dir)
    seq = int(run["seq"])
    run_id = run["run_id"]

    if seq >= int(idx.get("next_seq", 1)):
        idx["next_seq"] = seq + 1

    # Out-of-order protection: an older run finishing late must NOT overwrite a newer active run pointer
    if seq >= int(idx.get("latest_run_seq", 0)):
        idx["latest_run_id"] = run_id
        idx["latest_run_seq"] = seq

    if run.get("status") == "completed" and seq >= int(idx.get("latest_success_seq", 0)):
        idx["latest_success_run_id"] = run_id
        idx["latest_success_seq"] = seq

    if idempotency_key:
        idx.setdefault("idempotency_map", {})[idempotency_key] = run_id

    summary = _summarize_run(run)
    existing = [r for r in idx.get("runs", []) if r.get("run_id") != run_id]

    # Same-day final overwrite for real local_db runs: keep only the latest completed run per trade_date
    if (
        run.get("status") == "completed"
        and not run.get("is_demo")
        and (run.get("stage1") or {}).get("source_mode") == "local_db"
        and run.get("trade_date")
        and seq >= int(idx.get("latest_run_seq", 0))
    ):
        tdate = run["trade_date"]
        kept_runs = []
        for r in existing:
            if r.get("trade_date") == tdate and not r.get("is_demo") and int(r.get("seq", 0)) < seq:
                old_p = _run_path(r["run_id"], data_dir)
                try:
                    if old_p.exists():
                        old_p.unlink()
                except OSError:
                    pass
                continue
            kept_runs.append(r)
        existing = kept_runs

    existing.append(summary)
    existing.sort(key=lambda r: int(r.get("seq", 0)), reverse=True)
    idx["runs"] = existing[:100]

    _atomic_write_json(_index_path(data_dir), idx)


def _compute_import_digest(import_file: Optional[str], import_text: Optional[str]) -> str:
    h = hashlib.sha256()
    if import_file and Path(import_file).exists():
        h.update(Path(import_file).read_bytes())
    elif import_text:
        h.update(import_text.encode("utf-8"))
    else:
        h.update(b"none")
    return h.hexdigest()[:12]


def _normalize_candidate_record(ev: Dict[str, Any], raw_stage1: Dict[str, Any]) -> Dict[str, Any]:
    decision = STATUS_TO_DECISION.get(ev.get("status", "unverified"), "待核实")
    still_confirm = list(ev.get("still_to_confirm") or [])
    if decision == "待核实" and not still_confirm:
        still_confirm = [ev.get("exclude_reason") or "关键行情或形态证据缺失，待核实"]

    short_reason = (
        ev.get("short_reason")
        or ev.get("why_included")
        or ev.get("exclude_reason")
        or "待核实"
    )
    if len(short_reason) > 90:
        short_reason = short_reason[:87] + "..."

    evidence_refs = []
    metrics = ev.get("metrics") or {}
    if metrics.get("limit_up_date"):
        evidence_refs.append(f"近月涨停日 {metrics['limit_up_date']} (+{metrics.get('limit_up_pct', '--')}%)")
    if metrics.get("tight_amplitude_pct") is not None:
        evidence_refs.append(f"近5日振幅 {metrics['tight_amplitude_pct']}%")
    if metrics.get("vol_shrink_ratio") is not None:
        evidence_refs.append(f"整理量能比 {metrics['vol_shrink_ratio']}x")
    if metrics.get("latest_amount_yi") is not None:
        evidence_refs.append(f"日成交额 {metrics['latest_amount_yi']} 亿")
    if raw_stage1.get("ths_stage1_reason"):
        evidence_refs.append(f"问财一筛：{raw_stage1['ths_stage1_reason']}")

    return {
        "symbol": ev["symbol"],
        "name": ev.get("name") or ev["symbol"],
        "sector": ev.get("sector") or "未获取",
        "decision": decision,
        "status": DECISION_TO_STATUS[decision],
        "latest_price": ev.get("latest_price"),
        "change_pct": ev.get("change_pct"),
        "data_time": ev.get("data_time") or "未获取",
        "short_reason": short_reason,
        "why_included": ev.get("why_included"),
        "exclude_reason": ev.get("exclude_reason"),
        "still_to_confirm": still_confirm,
        "evidence_refs": evidence_refs,
        "program_decision": decision,
        "agent_judged": False,
        "metrics": metrics,
        "annotations": ev.get("annotations") or [],
        "bars": ev.get("bars") or [],
        "stage1_raw": raw_stage1,
    }


def _recompute_counts(candidates: List[Dict[str, Any]], raw_stage1_count: int) -> Dict[str, int]:
    return {
        "stage1_candidates": raw_stage1_count,
        "focus": sum(1 for c in candidates if c["decision"] == "入选"),
        "excluded": sum(1 for c in candidates if c["decision"] == "排除"),
        "unverified": sum(1 for c in candidates if c["decision"] == "待核实"),
    }


def start_screening_run(
    strategy_id: str = "limit-up-tight",
    version: Optional[str] = None,
    source_mode: str = "iwencai_live",
    trade_date: Optional[str] = None,
    import_file: Optional[str] = None,
    import_text: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    auto_finalize: bool = True,
    fetch_klines_for_import: bool = True,
    enrich_focus_5m: bool = False,
    compare_with_local_db: bool = False,
    kline_fetcher: Optional[Any] = None,
    kline_5m_fetcher: Optional[Any] = None,
    iwencai_fetcher: Optional[Any] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute Stage 1 (iWenCai or local DB) -> programmatic Stage 2 -> focus enrichment -> atomic persistence.

    - `source_mode`: `iwencai_live` | `iwencai_import` | `local_db` | `demo`.
    - Duplicate `idempotency_key` returns the existing `run_id` without creating duplicate runs.
    - If `iwencai_live` fails, marks run as `failed` with explicit error (`问财未取得结果`) —
      never switches to Eastmoney, never backfills old lists, never uses demo as real data.
    """
    if source_mode not in SOURCE_LABELS:
        raise ValueError(f"不支持的 source_mode: {source_mode}（仅允许 iwencai_live / iwencai_import / local_db / demo）")

    # Resolve strategy version strictly from versioned YAML (single source of truth)
    ver = version or "v1.2"
    try:
        strategy = load_strategy(strategy_id, ver)
    except FileNotFoundError:
        ver = "v1.0"
        strategy = load_strategy(strategy_id, ver)

    tdate = trade_date or (datetime.now().strftime("%Y-%m-%d") if source_mode != "demo" else "2026-12-18")
    stage1_cfg = strategy.get("stage1_ths") or {}
    query = stage1_cfg.get("query", "")
    max_candidates = int(stage1_cfg.get("max_candidates", 25))
    stage2_rules = dict(strategy.get("stage2_rules") or {})

    with _RUN_LOCK:
        idx = _load_index_readonly(data_dir)
        if idempotency_key:
            existing_id = (idx.get("idempotency_map") or {}).get(idempotency_key)
            if existing_id:
                existing_run = _read_json_readonly(_run_path(existing_id, data_dir))
                if existing_run:
                    return {
                        "ok": existing_run.get("status") != "failed",
                        "deduplicated": True,
                        "run_id": existing_id,
                        "run": existing_run,
                    }

        seq = int(idx.get("next_seq", 1))
        run_id = f"run_{tdate.replace('-', '')}_{seq:04d}_{uuid.uuid4().hex[:6]}"
        created_at = now_iso()

        # Reserve sequence immediately so concurrent/out-of-order tasks have strict ordering
        initial_run: Dict[str, Any] = {
            "run_id": run_id,
            "seq": seq,
            "trade_date": tdate,
            "is_demo": source_mode == "demo",
            "status": "running",
            "status_label": "一筛执行中",
            "error": None,
            "data_as_of": None,
            "created_at": created_at,
            "updated_at": created_at,
            "idempotency_key": idempotency_key,
            "strategy": {
                "id": strategy["id"],
                "name": strategy.get("name", strategy["id"]),
                "version": strategy.get("version", ver),
                "yaml_path": strategy.get("yaml_path"),
                "skill_md_path": strategy.get("skill_md_path"),
                "stage2_rules": stage2_rules,
            },
            "stage1": {
                "source_mode": source_mode,
                "source_label": SOURCE_LABELS[source_mode],
                "query": query,
                "queried_at": created_at,
                "import_file": str(import_file) if import_file else None,
                "import_digest": _compute_import_digest(import_file, import_text) if source_mode == "iwencai_import" else None,
                "ok": False,
                "status": "running",
                "error": None,
                "raw_candidates": [],
            },
            "candidates": [],
            "counts": {"stage1_candidates": 0, "focus": 0, "excluded": 0, "unverified": 0},
        }
        _atomic_write_json(_run_path(run_id, data_dir), initial_run)
        _update_index_for_run(initial_run, idempotency_key=idempotency_key, data_dir=data_dir)

    # --- Execute Stage 1 (outside lock so slow I/O doesn't block readers) ---
    queried_at = now_iso()
    raw_stage1_rows: List[Dict[str, Any]] = []
    stage1_ok = False
    stage1_status = "ok"
    stage1_error: Optional[str] = None
    data_as_of: Optional[str] = None

    fetch_kline = kline_fetcher or fetch_daily_klines_eastmoney
    fetch_iwc = iwencai_fetcher or screen_via_iwencai

    if source_mode == "demo":
        pack = ensure_default_replay_pack(tdate)
        stage1_ok = True
        stage1_status = "demo_sample"
        data_as_of = f"{tdate} 15:00:00（演示样本）"
        for st in pack.get("stocks", []):
            raw_stage1_rows.append({
                "symbol": st["symbol"],
                "name": st.get("name", st["symbol"]),
                "sector": st.get("sector", "未获取"),
                "ths_stage1_reason": st.get("ths_stage1_reason", "演示样本一筛命中"),
                "bars": st.get("bars") or [],
                "data_time": st["bars"][-1]["date"] if st.get("bars") else "未获取",
            })
    elif source_mode == "iwencai_import":
        if import_file:
            res = screen_from_ths_file(import_file, max_candidates=max_candidates)
        elif import_text:
            res = screen_from_symbols_text(import_text, source_label="问财导入", max_candidates=max_candidates)
        else:
            res = {
                "ok": False,
                "status": "missing_import",
                "error": "问财未取得结果：未提供问财导出文件或导出文本。",
                "candidates": [],
            }
        stage1_ok = bool(res.get("ok"))
        stage1_status = res.get("status", "ok" if stage1_ok else "import_failed")
        stage1_error = res.get("error")
        data_as_of = queried_at
        if stage1_ok:
            for c in res.get("candidates", []):
                bars = c.get("bars") or []
                bar_time = "未获取"
                if not bars and fetch_klines_for_import:
                    kres = fetch_kline(c["symbol"])
                    if kres and kres.get("ok"):
                        bars = kres.get("bars") or []
                        bar_time = bars[-1]["date"] if bars else kres.get("fetched_at", "未获取")
                elif bars:
                    bar_time = bars[-1]["date"]
                raw_stage1_rows.append({
                    "symbol": c["symbol"],
                    "name": c.get("name") or c["symbol"],
                    "price": c.get("price"),
                    "change_pct": c.get("change_pct"),
                    "amount_raw": c.get("amount_raw"),
                    "ths_stage1_reason": f"问财导入命中（{Path(import_file).name if import_file else '文本导入'}）",
                    "bars": bars,
                    "data_time": bar_time,
                })
    elif source_mode == "local_db":
        res = screen_local_universe(stage2_rules, trade_date=trade_date, max_candidates=max(max_candidates, 1200), data_dir=data_dir)
        stage1_ok = bool(res.get("ok"))
        stage1_status = "ok" if stage1_ok else "local_db_empty"
        stage1_error = res.get("error")
        data_as_of = res.get("trade_date") or queried_at
        stage1_sector_dist: List[Dict[str, Any]] = []
        if stage1_ok:
            stage1_sector_dist = res.get("sector_distribution") or []
            raw_stage1_rows = res.get("candidates") or []
    elif source_mode == "iwencai_live":
        res = fetch_iwc(query, max_candidates=max_candidates)
        stage1_ok = bool(res.get("ok"))
        stage1_status = res.get("status", "ok" if stage1_ok else "iwencai_unavailable")
        stage1_error = res.get("error")
        data_as_of = res.get("fetched_at") or queried_at
        if stage1_ok:
            for c in res.get("candidates", []):
                kres = fetch_kline(c["symbol"])
                bars = kres.get("bars") or [] if (kres and kres.get("ok")) else []
                raw_stage1_rows.append({
                    "symbol": c["symbol"],
                    "name": c.get("name") or (kres.get("name") if kres else "") or c["symbol"],
                    "price": c.get("price"),
                    "change_pct": c.get("change_pct"),
                    "amount_raw": c.get("amount_raw"),
                    "ths_stage1_reason": f"问财直读命中：{query}",
                    "bars": bars,
                    "data_time": bars[-1]["date"] if bars else "未获取",
                })
        else:
            stage1_error = f"问财未取得结果：{stage1_error or '同花顺问财不可用（未切东方财富、未回填旧名单、未用演示冒充）'}"

    # --- Execute programmatic Stage 2 + Focus-Only 5-primitive annotations, 5m structure & rehearsal ---
    evaluated: List[Dict[str, Any]] = []
    fetch_5m = kline_5m_fetcher or fetch_5m_klines_eastmoney
    if stage1_ok:
        for row in raw_stage1_rows:
            ev = evaluate_stage2_stock(row, stage2_rules)
            raw_copy = {k: v for k, v in row.items() if k != "bars"}
            cand = _normalize_candidate_record(ev, raw_copy)
            if cand["decision"] == "入选" and cand.get("bars"):
                # Load full 260-day bars from local SQLite for focus stocks so MA60/MA120 & 6-month chart structure are complete
                if len(cand["bars"]) < 150:
                    full_bars = load_bars_for_symbol_readonly(cand["symbol"], limit=260, data_dir=data_dir)
                    if full_bars and len(full_bars) > len(cand["bars"]):
                        cand["bars"] = full_bars
                enriched = build_focus_annotations_and_watch_lines(cand["symbol"], cand["bars"], cand.get("metrics"))
                cand["annotations"] = enriched["annotations"]
                cand["watch_lines"] = enriched["watch_lines"]
                cand["drift"] = enriched["drift"]
                if enriched.get("tech_reason"):
                    cand["why_included"] = enriched["tech_reason"] + " " + (cand.get("why_included") or "")
                if enrich_focus_5m:
                    m5_res = fetch_5m(cand["symbol"])
                    m5_bars = m5_res.get("bars") or [] if m5_res and m5_res.get("ok") else []
                    m5_info = analyze_5m_structure(m5_bars)
                    cand["bars_5m"] = m5_bars
                    cand["m5_analysis"] = m5_info
                else:
                    cand["bars_5m"] = []
                    cand["m5_analysis"] = {"available": False, "status": "未请求", "summary": "按需开启5分钟维度时加载"}
                cand["operation_rehearsal"] = build_operation_rehearsal(
                    cand["symbol"], cand["name"], cand["watch_lines"], cand["m5_analysis"]
                )
                prev_amt_yi = (cand.get("metrics") or {}).get("latest_amount_yi")
                wmap = {w["role"]: w["price"] for w in cand["watch_lines"]}
                brk_p, stp_p = wmap.get("breakout"), wmap.get("stop_loss")
                t15_yi = round(prev_amt_yi * 0.35, 2) if prev_amt_yi else None
                cand["battle_card"] = {
                    "breakout_alert_price": brk_p,
                    "support_price": wmap.get("support"),
                    "stop_alert_price": stp_p,
                    "prev_day_amount_yi": prev_amt_yi,
                    "target_15m_amount_yi": t15_yi,
                    "alert_copy_text": (
                        f"{cand['name']}({cand['symbol']}) 突破预警>={brk_p:.2f} | 破位预警<={stp_p:.2f}"
                        + (f" | 前15分达标额>={t15_yi:.2f}亿" if t15_yi else "")
                        if (brk_p and stp_p)
                        else f"{cand['name']}({cand['symbol']}) 待补关键价位"
                    ),
                }
                save_watch_lines_for_symbol(
                    cand["symbol"],
                    cand["name"],
                    cand["watch_lines"],
                    cand["annotations"],
                    strategy["id"],
                    strategy.get("version", ver),
                    cand["bars"][-1]["date"],
                    data_dir=data_dir,
                )
            else:
                # Non-focus stocks skip heavy drawing & 5m fetching; trim bars for large pools to keep JSON lean
                cand["annotations"] = []
                cand["watch_lines"] = []
                cand["bars_5m"] = []
                if len(raw_stage1_rows) > 40:
                    cand["bars"] = []
            evaluated.append(cand)

    stage2_summary = build_stage2_exclusion_breakdown(evaluated)
    market_pulse = None
    if stage1_ok and source_mode == "local_db":
        mp = compute_market_pulse_readonly(
            trade_date=trade_date,
            lookback_days=int(stage2_rules.get("lookback_days", 22)),
            data_dir=data_dir,
        )
        if mp.get("ok"):
            market_pulse = mp
            deltas = mp.get("sector_deltas") or {}
            for s_item in stage1_sector_dist:
                s_item["delta"] = int(deltas.get(s_item.get("sector", ""), 0))
    local_vs_iwencai = None
    if stage1_ok and compare_with_local_db and source_mode in ("iwencai_live", "iwencai_import"):
        loc_res = screen_local_universe(stage2_rules, trade_date=trade_date, max_candidates=1200, data_dir=data_dir)
        if loc_res.get("ok"):
            local_vs_iwencai = compare_local_vs_iwencai(loc_res.get("candidates") or [], raw_stage1_rows)

    with _RUN_LOCK:
        run_obj = _read_json_readonly(_run_path(run_id, data_dir)) or initial_run
        run_obj["updated_at"] = now_iso()
        run_obj["data_as_of"] = data_as_of or queried_at
        run_obj["stage1"]["queried_at"] = queried_at
        run_obj["stage1"]["ok"] = stage1_ok
        run_obj["stage1"]["status"] = stage1_status
        run_obj["stage1"]["error"] = stage1_error
        run_obj["stage1"]["local_vs_iwencai"] = local_vs_iwencai
        run_obj["stage1"]["sector_distribution"] = stage1_sector_dist if source_mode == "local_db" else []
        run_obj["stage1"]["raw_candidates"] = [
            {k: v for k, v in r.items() if k != "bars"} for r in raw_stage1_rows
        ]
        run_obj["candidates"] = evaluated
        run_obj["stage2_summary"] = stage2_summary
        run_obj["market_pulse"] = market_pulse
        run_obj["counts"] = _recompute_counts(evaluated, len(raw_stage1_rows))

        if not stage1_ok:
            run_obj["status"] = "failed"
            run_obj["status_label"] = "问财未取得结果"
            run_obj["error"] = stage1_error or "问财未取得结果"
        elif auto_finalize:
            run_obj["status"] = "completed"
            run_obj["status_label"] = "已完成"
            run_obj["error"] = None
        else:
            run_obj["status"] = "awaiting_stage2"
            run_obj["status_label"] = "待 Agent 二筛确认"
            run_obj["error"] = None

        _atomic_write_json(_run_path(run_id, data_dir), run_obj)
        _update_index_for_run(run_obj, idempotency_key=idempotency_key, data_dir=data_dir)

    return {
        "ok": stage1_ok,
        "deduplicated": False,
        "run_id": run_id,
        "run": run_obj,
    }


def get_run_candidate_evidence(
    run_id: str,
    symbol: Optional[str] = None,
    tail_bars: int = 10,
    include_playbook: bool = True,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Return compact candidate evidence + strategy SKILL.md for Agent Stage-2 judgment (pure read-only)."""
    run = _read_json_readonly(_run_path(run_id, data_dir))
    if not run:
        return {"ok": False, "error": f"未找到运行记录: {run_id}"}

    cands = run.get("candidates") or []
    if symbol:
        sym = "".join(ch for ch in str(symbol) if ch.isdigit())[-6:]
        cands = [c for c in cands if c["symbol"] == sym]

    compact = []
    for c in cands:
        bars = c.get("bars") or []
        tail = [
            [b["date"], b["open"], b["high"], b["low"], b["close"], b.get("change_pct")]
            for b in bars[-max(5, min(tail_bars, 25)):]
        ]
        compact.append({
            "symbol": c["symbol"],
            "name": c["name"],
            "decision": c["decision"],
            "program_decision": c.get("program_decision"),
            "short_reason": c.get("short_reason"),
            "still_to_confirm": c.get("still_to_confirm") or [],
            "evidence_refs": c.get("evidence_refs") or [],
            "metrics": c.get("metrics") or {},
            "annotations": c.get("annotations") or [],
            "stage1_raw": c.get("stage1_raw") or {},
            "bars_count": len(bars),
            "recent_bars_schema": ["date", "open", "high", "low", "close", "change_pct"],
            "recent_bars": tail,
        })

    out: Dict[str, Any] = {
        "ok": True,
        "run_id": run_id,
        "strategy": {
            "id": run["strategy"]["id"],
            "name": run["strategy"]["name"],
            "version": run["strategy"]["version"],
            "stage2_rules": run["strategy"].get("stage2_rules") or {},
        },
        "source_label": run["stage1"]["source_label"],
        "data_as_of": run.get("data_as_of"),
        "candidates": compact,
    }
    if include_playbook:
        skill_path = run["strategy"].get("skill_md_path")
        if skill_path and Path(skill_path).exists():
            out["skill_md"] = Path(skill_path).read_text(encoding="utf-8")
    return out


def submit_stage2_judgments(
    run_id: str,
    judgments: List[Dict[str, Any]],
    finalize: bool = True,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Persist Agent Stage-2 verdicts (`入选` / `排除` / `待核实`) atomically for a run_id.

    Out-of-order guard: if a newer run already exists, updating this older run updates ONLY
    this run's own JSON file and NEVER overwrites `latest_run_id` / `latest_success_run_id`.
    """
    with _RUN_LOCK:
        path = _run_path(run_id, data_dir)
        run = _read_json_readonly(path)
        if not run:
            return {"ok": False, "error": f"未找到运行记录: {run_id}"}
        if run.get("status") == "failed":
            return {"ok": False, "error": f"该运行一筛已失败，不能提交二筛判断: {run_id}"}

        by_sym = {c["symbol"]: c for c in run.get("candidates") or []}
        updated_syms: List[str] = []

        for j in judgments or []:
            sym = "".join(ch for ch in str(j.get("symbol", "")) if ch.isdigit())[-6:]
            if sym not in by_sym:
                continue
            cand = by_sym[sym]
            decision = j.get("decision")
            if decision not in DECISION_TO_STATUS:
                return {"ok": False, "error": f"无效判断状态 {decision}，仅允许: 入选 / 排除 / 待核实"}

            # Hard anti-fabrication guard: cannot mark "入选" if K-line data is missing
            if decision == "入选" and not (cand.get("bars") or []):
                decision = "待核实"
                reason = j.get("short_reason") or "缺少完整日线 K 线数据，按规则强制标为待核实"
            else:
                reason = j.get("short_reason") or cand.get("short_reason") or ""

            cand["decision"] = decision
            cand["status"] = DECISION_TO_STATUS[decision]
            cand["short_reason"] = reason
            if decision == "入选":
                cand["why_included"] = reason
                cand["exclude_reason"] = None
            elif decision == "排除":
                cand["exclude_reason"] = reason
                cand["why_included"] = None
            else:
                cand["exclude_reason"] = reason
                cand["why_included"] = None

            if j.get("evidence_refs") is not None:
                cand["evidence_refs"] = list(j["evidence_refs"])
            if j.get("still_to_confirm") is not None:
                cand["still_to_confirm"] = list(j["still_to_confirm"])
            if j.get("annotations") is not None:
                cand["annotations"] = list(j["annotations"])
            if j.get("operation_rehearsal") is not None:
                cand["operation_rehearsal"] = dict(j["operation_rehearsal"])
            cand["agent_judged"] = True
            cand["agent_judged_at"] = now_iso()
            updated_syms.append(sym)

        run["counts"] = _recompute_counts(run.get("candidates") or [], len(run["stage1"].get("raw_candidates") or []))
        run["stage2_summary"] = build_stage2_exclusion_breakdown(run.get("candidates") or [])
        if finalize:
            run["status"] = "completed"
            run["status_label"] = "已完成"
        run["updated_at"] = now_iso()

        _atomic_write_json(path, run)
        _update_index_for_run(run, data_dir=data_dir)

        idx = _load_index_readonly(data_dir)
        return {
            "ok": True,
            "run_id": run_id,
            "updated_symbols": updated_syms,
            "status": run["status"],
            "counts": run["counts"],
            "is_latest_active": idx.get("latest_run_id") == run_id,
            "latest_run_id": idx.get("latest_run_id"),
        }


def list_runs_readonly(limit: int = 20, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Pure read-only list of persisted runs. Zero network, zero writes."""
    idx = _load_index_readonly(data_dir)
    return {
        "ok": True,
        "latest_run_id": idx.get("latest_run_id"),
        "latest_success_run_id": idx.get("latest_success_run_id"),
        "runs": (idx.get("runs") or [])[:max(1, limit)],
    }


def get_run_readonly(run_id: Optional[str] = None, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Pure read-only fetch of a run by `run_id` (or latest). Zero network, zero writes."""
    idx = _load_index_readonly(data_dir)
    target_id = run_id or idx.get("latest_run_id")
    runs_summary = (idx.get("runs") or [])[:30]

    if not target_id:
        return {
            "ok": True,
            "empty": True,
            "run": None,
            "latest_run_id": None,
            "latest_success_run_id": None,
            "previous_success": None,
            "runs": [],
        }

    run = _read_json_readonly(_run_path(target_id, data_dir))
    if not run:
        return {
            "ok": False,
            "error": f"未找到运行记录: {target_id}",
            "latest_run_id": idx.get("latest_run_id"),
            "latest_success_run_id": idx.get("latest_success_run_id"),
            "runs": runs_summary,
        }

    prev_success = None
    succ_id = idx.get("latest_success_run_id")
    if succ_id and succ_id != target_id:
        prev_success = next((r for r in runs_summary if r.get("run_id") == succ_id), None)

    return {
        "ok": True,
        "empty": False,
        "run": run,
        "latest_run_id": idx.get("latest_run_id"),
        "latest_success_run_id": succ_id,
        "previous_success": prev_success,
        "runs": runs_summary,
    }


def search_run_candidates_readonly(
    query: str,
    run_id: Optional[str] = None,
    limit: int = 20,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Pure read-only search across ALL candidates (including excluded) of a run by symbol or name."""
    res = get_run_readonly(run_id=run_id, data_dir=data_dir)
    if not res.get("ok") or res.get("empty"):
        return {"ok": False, "error": res.get("error") or "暂无已保存的运行记录", "matches": []}

    run = res["run"]
    q = (query or "").strip().lower()
    matches = []
    for c in run.get("candidates") or []:
        if not q or q in c["symbol"].lower() or q in (c.get("name") or "").lower():
            matches.append({
                "symbol": c["symbol"],
                "name": c["name"],
                "decision": c["decision"],
                "latest_price": c.get("latest_price"),
                "change_pct": c.get("change_pct"),
                "short_reason": c.get("short_reason"),
                "exclude_reason": c.get("exclude_reason"),
                "why_included": c.get("why_included"),
                "still_to_confirm": c.get("still_to_confirm") or [],
                "stage1_raw": c.get("stage1_raw") or {},
            })
            if len(matches) >= max(1, limit):
                break
    return {
        "ok": True,
        "run_id": run["run_id"],
        "query": query,
        "total_pool": len(run.get("candidates") or []),
        "match_count": len(matches),
        "matches": matches,
    }


def run_preopen_triage_for_run(
    run_id: Optional[str] = None,
    quote_fetcher: Optional[Any] = None,
    rules: Optional[Dict[str, Any]] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run 09:15-09:30 pre-open list analysis on focus stocks of a run and persist results atomically."""
    with _RUN_LOCK:
        idx = _load_index_readonly(data_dir)
        target_id = run_id or idx.get("latest_success_run_id") or idx.get("latest_run_id")
        if not target_id:
            return {"ok": False, "error": "暂无可用的运行记录，请先执行盘前筛选"}
        path = _run_path(target_id, data_dir)
        run = _read_json_readonly(path)
        if not run:
            return {"ok": False, "error": f"未找到运行记录: {target_id}"}

    focus_syms = [c["symbol"] for c in (run.get("candidates") or []) if c.get("decision") == "入选"]
    if not focus_syms:
        return {"ok": False, "error": f"运行 {target_id} 无入选重点标的，无需竞价筛查"}
    if run.get("is_demo") and quote_fetcher is None:
        return {"ok": False, "error": f"运行 {target_id} 为演示样本，严禁混用实盘实时竞价行情；请先用真实初筛池运行筛选。"}

    fetcher = quote_fetcher or fetch_dual_source_quotes
    quotes = fetcher(focus_syms)
    anomaly_scan = None
    news_payload = {"telegraph": [], "by_symbol": {}, "fetched_at": None}
    if quote_fetcher is None:
        # Full-market 4,424-stock concurrent scan (non-ST Main+ChiNext) for >= +7% anomalies + sector resonance
        uni_meta = load_universe_meta_readonly(data_dir=data_dir)
        if uni_meta:
            all_syms = list(uni_meta.keys())
            sec_map = {s: m["sector"] for s, m in uni_meta.items()}
            prev_amt_map = {s: m["prev_amount_yi"] for s, m in uni_meta.items() if m.get("prev_amount_yi")}
        else:
            all_syms = list(dict.fromkeys(focus_syms + [c["symbol"] for c in (run.get("candidates") or [])]))
            sec_map = {
                c["symbol"]: (c.get("sector") or (c.get("stage1_raw") or {}).get("sector") or "未分类")
                for c in (run.get("candidates") or [])
            }
            prev_amt_map = {}

        anomaly_scan = scan_intraday_anomalies(
            universe_symbols=all_syms,
            focus_symbols=focus_syms,
            sector_map=sec_map,
            prev_amount_map=prev_amt_map,
            min_change_pct=7.0,
        )
        # Fetch ONLY strongly stock-relevant anomaly catalysts (max 3 per stock, zero generic macro news)
        top_anoms = (anomaly_scan.get("items") or [])[:15]
        top_news_syms = list(dict.fromkeys(focus_syms + [a["symbol"] for a in top_anoms]))
        name_map = {c["symbol"]: c.get("name", "") for c in (run.get("candidates") or [])}
        for a in top_anoms:
            if a.get("name"):
                name_map[a["symbol"]] = a["name"]
        news_payload = {
            "by_symbol": fetch_stock_news_batch(top_news_syms, name_map=name_map, limit_per_stock=3),
            "fetched_at": now_iso(),
        }
    triage = evaluate_preopen_triage(run.get("candidates") or [], quotes, rules=rules, anomaly_scan=anomaly_scan)
    triage["news"] = news_payload

    with _RUN_LOCK:
        latest_run = _read_json_readonly(path) or run
        latest_run["preopen_triage"] = {k: v for k, v in triage.items() if k != "by_symbol"}
        by_sym = triage.get("by_symbol") or {}
        for c in latest_run.get("candidates") or []:
            if c["symbol"] in by_sym:
                c["triage"] = by_sym[c["symbol"]]
                c["battle_card"] = by_sym[c["symbol"]].get("battle_card") or c.get("battle_card")
        latest_run["updated_at"] = now_iso()
        _atomic_write_json(path, latest_run)
        _update_index_for_run(latest_run, data_dir=data_dir)

    return {
        "ok": True,
        "run_id": target_id,
        "evaluated_at": triage["evaluated_at"],
        "session_phase": triage.get("session_phase"),
        "total_focus": triage["total_focus"],
        "kept_count": triage["kept_count"],
        "dropped_count": triage["dropped_count"],
        "unverified_count": triage["unverified_count"],
        "resonance_count": triage.get("resonance_count", 0),
        "resonance_symbols": triage.get("resonance_symbols") or [],
        "anomaly_count": len(triage.get("anomalies") or []),
        "kept": triage["kept"],
        "dropped": triage["dropped"],
        "unverified": triage["unverified"],
        "anomalies": triage.get("anomalies") or [],
    }
