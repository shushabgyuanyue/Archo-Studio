                      
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List

ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from core.studio_agent_api import (
    backtest_compare_core,
    backtest_compare_presets,
    market_get_kline_bundle,
    market_screen,
    rehearsal_save,
    rehearsal_settle,
    studio_context,
    studio_get_state,
    studio_set_state,
)

SERVER_INFO = {"name": "archo-studio", "version": "2.1.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "studio_context",
        "description": "一次读取运行态(短线情绪/激活策略/预设档位)、3核心策略概览及目标策略说明书(SKILL.md)。Agent 开工首选入口。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string", "description": "可选，指定读取哪个策略说明书；留空读当前激活策略"},
                "include_playbook": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "studio_set_state",
        "description": "切换短线市场情绪(强情绪/分歧轮动/退潮冰点)、激活策略或预设档位(strict/balanced/loose)。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "market_mood": {"type": "string", "enum": ["强情绪", "分歧轮动", "退潮冰点"]},
                "active_strategy": {"type": "string"},
                "active_preset": {"type": "string", "enum": ["strict", "balanced", "loose"]},
                "note": {"type": "string"},
            },
        },
    },
    {
        "name": "market_screen",
        "description": "执行免费自然语言选股初筛，返回候选股票池。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 12},
            },
            "required": ["query"],
        },
    },
    {
        "name": "market_get_kline_bundle",
        "description": "低耗返回单股技术关键位(强压力/箱体/支撑/均线/量比)与近8日精简K线，供Agent做二筛研判。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "6位A股代码"},
                "strategy_id": {"type": "string"},
                "tail_bars": {"type": "integer", "default": 8},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "rehearsal_save",
        "description": "保存操作预演单到本地紧凑归档(仅操作预演，不执行实盘交易)。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "name": {"type": "string"},
                "trigger_cond": {"type": "string"},
                "entry_zone": {"type": "string"},
                "stop_loss": {"type": "number"},
                "target_1": {"type": "number"},
                "target_2": {"type": "number"},
                "thesis": {"type": "string"},
                "strategy_id": {"type": "string"},
                "preset": {"type": "string", "enum": ["strict", "balanced", "loose"]},
                "date": {"type": "string"},
            },
            "required": ["symbol", "name", "trigger_cond", "entry_zone", "stop_loss", "target_1", "thesis"],
        },
    },
    {
        "name": "rehearsal_settle",
        "description": "收盘后用真实日K自动给操作预演单判卷(T+1冲高溢价/T+3收益/止损触发)并更新归档。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "backtest_compare_core",
        "description": "横向对比3个核心短线策略(T+1冲高/T+3胜率/盈亏比/止损率)，结合当前情绪推荐最优策略。",
        "inputSchema": {
            "type": "object",
            "properties": {"sample_limit": {"type": "integer", "default": 2}},
        },
    },
    {
        "name": "backtest_compare_presets",
        "description": "对指定核心策略跑 strict/balanced/loose 三档预设对比回溯，判断是否需要微调指标。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string"},
                "sample_limit": {"type": "integer", "default": 2},
            },
        },
    },
]

TOOL_HANDLERS: Dict[str, Callable[..., Dict[str, Any]]] = {
    "studio_context": studio_context,
    "studio_set_state": studio_set_state,
    "market_screen": market_screen,
    "market_get_kline_bundle": market_get_kline_bundle,
    "rehearsal_save": rehearsal_save,
    "rehearsal_settle": lambda **kw: rehearsal_settle(),
    "backtest_compare_core": backtest_compare_core,
    "backtest_compare_presets": backtest_compare_presets,
}

RESOURCES_SPEC = [
    {"uri": "archo://state", "name": "Studio Active State", "mimeType": "application/json"},
    {"uri": "archo://archive/core-summary", "name": "3-Core Short-Term Comparison", "mimeType": "application/json"},
    {"uri": "archo://rehearsals", "name": "Rehearsal Tickets Archive", "mimeType": "application/json"},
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
        if uri == "archo://state":
            data = studio_get_state()
        elif uri == "archo://archive/core-summary":
            data = backtest_compare_core()
        elif uri == "archo://rehearsals":
            data = rehearsal_settle()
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
