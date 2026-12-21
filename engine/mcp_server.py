"""Archo Studio MCP Server (JSON-RPC 2.0 over stdio).

Focused on the single-run screening pipeline shared with CLI & read-only Studio UI:
  run_screen -> get_run_candidates -> submit_stage2_judgments -> get_run_result / list_runs
Strategy parameters come strictly from `skills/strategies/<id>/<version>.yaml` + `SKILL.md`.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from core.config import list_strategies, load_strategy
from core.pnl_log import add_operation_log, add_pnl_record, build_continuous_return_analysis
from core.run_service import (
    get_run_candidate_evidence,
    get_run_readonly,
    list_runs_readonly,
    run_preopen_triage_for_run,
    search_run_candidates_readonly,
    start_screening_run,
    submit_stage2_judgments,
)

SERVER_INFO = {"name": "archo-studio", "version": "2.1.0"}
PROTOCOL_VERSION = "2024-11-05"


def _tool_studio_context(
    strategy_id: Optional[str] = None,
    version: Optional[str] = None,
    include_playbook: bool = True,
) -> Dict[str, Any]:
    """Read available versioned strategies and target strategy YAML + SKILL.md (pure read-only)."""
    strategies = list_strategies()
    sid = strategy_id or "limit-up-tight"
    ver = version
    if not ver:
        match = next((s for s in strategies if s["id"] == sid), None)
        if match and match.get("versions"):
            ver = match["versions"][-1]["version"]
        else:
            ver = "v1.0"

    st = load_strategy(sid, ver)
    latest_info = list_runs_readonly(limit=5)
    out: Dict[str, Any] = {
        "ok": True,
        "strategy_id": st["id"],
        "strategy_name": st.get("name", st["id"]),
        "strategy_version": st.get("version", ver),
        "stage1_ths": st.get("stage1_ths") or {},
        "stage2_rules": st.get("stage2_rules") or {},
        "available_strategies": [
            {"id": s["id"], "name": s["name"], "versions": [v["version"] for v in s["versions"]]}
            for s in strategies
        ],
        "latest_run_id": latest_info.get("latest_run_id"),
        "latest_success_run_id": latest_info.get("latest_success_run_id"),
    }
    if include_playbook:
        skill_path = st.get("skill_md_path")
        if skill_path and Path(skill_path).exists():
            out["playbook_md"] = Path(skill_path).read_text(encoding="utf-8")
        else:
            out["playbook_md"] = ""
    return out


def _tool_run_screen(
    strategy_id: str = "limit-up-tight",
    version: Optional[str] = None,
    source_mode: str = "iwencai_live",
    trade_date: Optional[str] = None,
    import_file: Optional[str] = None,
    import_text: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    auto_finalize: bool = True,
    enrich_focus_5m: bool = False,
    compare_with_local_db: bool = False,
) -> Dict[str, Any]:
    res = start_screening_run(
        strategy_id=strategy_id,
        version=version,
        source_mode=source_mode,
        trade_date=trade_date,
        import_file=import_file,
        import_text=import_text,
        idempotency_key=idempotency_key,
        auto_finalize=auto_finalize,
        enrich_focus_5m=enrich_focus_5m,
        compare_with_local_db=compare_with_local_db,
    )
    run = res["run"]
    focus = [
        {
            "symbol": c["symbol"],
            "name": c["name"],
            "decision": c["decision"],
            "short_reason": c["short_reason"],
            "evidence_refs": c.get("evidence_refs") or [],
            "drift": c.get("drift"),
            "m5_summary": (c.get("m5_analysis") or {}).get("summary"),
            "operation_rehearsal": c.get("operation_rehearsal"),
        }
        for c in run.get("candidates", [])
        if c["decision"] == "入选"
    ]
    return {
        "ok": res["ok"],
        "deduplicated": res.get("deduplicated", False),
        "run_id": res["run_id"],
        "status": run.get("status"),
        "status_label": run.get("status_label"),
        "error": run.get("error"),
        "strategy_id": run["strategy"]["id"],
        "strategy_version": run["strategy"]["version"],
        "source_mode": run["stage1"]["source_mode"],
        "source_label": run["stage1"]["source_label"],
        "is_demo": bool(run.get("is_demo")),
        "data_as_of": run.get("data_as_of"),
        "counts": run.get("counts"),
        "stage2_summary": run.get("stage2_summary"),
        "local_vs_iwencai": run["stage1"].get("local_vs_iwencai"),
        "focus": focus,
    }


def _tool_get_run_result(run_id: Optional[str] = None) -> Dict[str, Any]:
    res = get_run_readonly(run_id=run_id)
    if not res.get("ok") or res.get("empty"):
        return res
    run = res["run"]
    # Keep MCP output lean for 1000-stock runs: return full focus + up to 20 unverified,
    # while excluded stocks are summarized by reason breakdown & searchable via search_run_candidate.
    focus_and_unverified = [
        {k: v for k, v in c.items() if k not in ("bars", "bars_5m")}
        for c in run.get("candidates", [])
        if c["decision"] == "入选"
    ] + [
        {k: v for k, v in c.items() if k not in ("bars", "bars_5m")}
        for c in run.get("candidates", [])
        if c["decision"] == "待核实"
    ][:20]
    return {
        "ok": True,
        "run_id": run["run_id"],
        "status": run.get("status"),
        "status_label": run.get("status_label"),
        "error": run.get("error"),
        "strategy": {
            "id": run["strategy"]["id"],
            "name": run["strategy"]["name"],
            "version": run["strategy"]["version"],
        },
        "source_mode": run["stage1"]["source_mode"],
        "source_label": run["stage1"]["source_label"],
        "is_demo": bool(run.get("is_demo")),
        "data_as_of": run.get("data_as_of"),
        "counts": run.get("counts"),
        "stage2_summary": run.get("stage2_summary"),
        "local_vs_iwencai": run["stage1"].get("local_vs_iwencai"),
        "candidates": focus_and_unverified,
        "previous_success": res.get("previous_success"),
    }


def _tool_record_review_screenshot(
    screenshot_path: Optional[str] = None,
    period: Optional[str] = None,
    return_pct: Optional[str] = None,
    win_loss_ratio: Optional[str] = None,
    review_note: str = "",
) -> Dict[str, Any]:
    rec = add_pnl_record(
        period=period,
        return_pct=return_pct,
        win_loss_ratio=win_loss_ratio,
        screenshot_path=screenshot_path,
        note=review_note,
    )
    if review_note.strip():
        add_operation_log(review_note.strip(), title=f"截图复盘 · {period or '未填区间'}")
    analysis = build_continuous_return_analysis()
    return {"ok": True, "record": rec, "continuous_analysis": analysis}


TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "studio_context",
        "description": "读取版本化策略配置(YAML)与策略判断说明书(SKILL.md)及最近运行索引（纯只读）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string", "description": "策略 ID，默认 limit-up-tight"},
                "version": {"type": "string", "description": "策略版本号，如 v1.2"},
                "include_playbook": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "run_screen",
        "description": "发起一次完整筛选运行（问财一筛 → 程序数值门禁二筛 → 原子保存 run_id）。一筛唯一来源为同花顺问财（iwencai_live / iwencai_import / demo），绝不切换东方财富或伪造数据。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string", "default": "limit-up-tight"},
                "version": {"type": "string", "description": "锁定策略版本号（从策略目录读取）"},
                "source_mode": {
                    "type": "string",
                    "enum": ["iwencai_live", "iwencai_import", "local_db", "demo"],
                    "default": "iwencai_live",
                },
                "trade_date": {"type": "string", "description": "可选交易日期 YYYY-MM-DD"},
                "import_file": {"type": "string", "description": "source_mode=iwencai_import 时的问财导出文件路径"},
                "import_text": {"type": "string", "description": "source_mode=iwencai_import 时的问财导出文本"},
                "idempotency_key": {"type": "string", "description": "幂等键，重复提交返回同一 run_id"},
                "auto_finalize": {"type": "boolean", "default": True},
                "enrich_focus_5m": {"type": "boolean", "default": False, "description": "是否为重点标的补拉5分钟K线并生成操作预演"},
                "compare_with_local_db": {"type": "boolean", "default": False, "description": "是否与自建本地日线库做一筛一致性对比"},
            },
        },
    },
    {
        "name": "get_run_candidates",
        "description": "按 run_id 读取候选标的的精简 K 线、关键位、问财原始证据及策略 SKILL.md，供 Agent 做形态二筛判断（纯只读）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "symbol": {"type": "string", "description": "可选，只看单个 6 位代码"},
                "tail_bars": {"type": "integer", "default": 10},
                "include_playbook": {"type": "boolean", "default": True},
            },
            "required": ["run_id"],
        },
    },
    {
        "name": "submit_stage2_judgments",
        "description": "提交 Agent 按策略 Skill 完成的二筛判断（入选 / 排除 / 待核实、短理由、证据引用），原子写入对应 run_id。缺 K 线数据强制待核实，旧任务晚完成不覆盖新任务。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "judgments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "symbol": {"type": "string"},
                            "decision": {"type": "string", "enum": ["入选", "排除", "待核实"]},
                            "short_reason": {"type": "string"},
                            "evidence_refs": {"type": "array", "items": {"type": "string"}},
                            "still_to_confirm": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["symbol", "decision", "short_reason"],
                    },
                },
                "finalize": {"type": "boolean", "default": True},
            },
            "required": ["run_id", "judgments"],
        },
    },
    {
        "name": "get_run_result",
        "description": "按 run_id（留空取最新）纯只读查询运行进度、重点名单、证据与失败状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
            },
        },
    },
    {
        "name": "list_runs",
        "description": "纯只读列出本地已保存的筛选运行列表（run_id、策略版本、来源、状态）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "search_run_candidate",
        "description": "按代码或简称在某次运行的全量候选池（含被排除的千只级股票）中精准搜索入选/排除/待核实原因（纯只读）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "股票代码或简称关键字"},
                "run_id": {"type": "string", "description": "可选，留空搜最新运行"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "run_preopen_triage",
        "description": "开盘前 15 分钟（09:15-09:30）重点池列表分析：拉取双公开源实时/竞价快照，低开破防守位或过度一致高开的直接挂掉淘汰，保留标的生成绝对数字作战卡与同花顺预警价。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "可选，留空取最近一次成功运行"},
            },
        },
    },
    {
        "name": "record_review_screenshot",
        "description": "一张账户截图开始复盘：仅记录截图中明确可见的区间、收益与盈亏比（缺项留空不推算），可选同步写入复盘日志，并返回最新连续收益分析。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "screenshot_path": {"type": "string", "description": "账户截图本地路径（可选）"},
                "period": {"type": "string", "description": "截图显示的日期或统计区间"},
                "return_pct": {"type": "string", "description": "截图明确可见的收益率（如 +2.45%），缺项留空"},
                "win_loss_ratio": {"type": "string", "description": "截图明确可见的盈亏比（如 2.1），缺项留空"},
                "review_note": {"type": "string", "description": "简短自然语言复盘结论"},
            },
        },
    },
    {
        "name": "get_continuous_return_analysis",
        "description": "纯只读返回基于已录入账户截图串联的连续收益分析（累计收益、胜率、连盈/连亏、最大连续回撤、盈亏比均值）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

TOOL_HANDLERS: Dict[str, Callable[..., Dict[str, Any]]] = {
    "studio_context": _tool_studio_context,
    "run_screen": _tool_run_screen,
    "get_run_candidates": get_run_candidate_evidence,
    "submit_stage2_judgments": submit_stage2_judgments,
    "get_run_result": _tool_get_run_result,
    "list_runs": list_runs_readonly,
    "search_run_candidate": search_run_candidates_readonly,
    "run_preopen_triage": run_preopen_triage_for_run,
    "record_review_screenshot": _tool_record_review_screenshot,
    "get_continuous_return_analysis": lambda **kw: build_continuous_return_analysis(),
}

RESOURCES_SPEC = [
    {"uri": "archo://runs/latest", "name": "Latest Screening Run (Read-Only)", "mimeType": "application/json"},
    {"uri": "archo://runs", "name": "Persisted Screening Runs Index (Read-Only)", "mimeType": "application/json"},
]


def _compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def handle_request(req: Dict[str, Any]) -> Dict[str, Any] | None:
    method = req.get("method", "")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"protocolVersion": PROTOCOL_VERSION, "serverInfo": SERVER_INFO, "capabilities": {"tools": {}, "resources": {}}},
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}
    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        handler = TOOL_HANDLERS.get(name)
        if not handler:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
        try:
            out = handler(**args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": _compact_json(out)}], "isError": False},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": _compact_json({"ok": False, "error": str(exc)})}], "isError": True},
            }
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": RESOURCES_SPEC}}
    if method == "resources/read":
        uri = params.get("uri", "")
        if uri == "archo://runs/latest":
            data = _tool_get_run_result()
        elif uri == "archo://runs":
            data = list_runs_readonly()
        else:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown resource: {uri}"}}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"contents": [{"uri": uri, "mimeType": "application/json", "text": _compact_json(data)}]},
        }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(_compact_json(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
