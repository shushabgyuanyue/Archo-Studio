"""Non-destructive session workspace store with monotonic revision for incremental UI updates."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import get_data_dir, load_config, now_iso
from .replay_engine import run_intraday_replay
from .strategy_engine import run_screening_pipeline

_LOCK = threading.RLock()


def _session_file() -> Path:
    d = get_data_dir() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d / "current_session.json"


def load_session() -> Dict[str, Any]:
    with _LOCK:
        f = _session_file()
        if not f.exists():
            return bootstrap_default_session()
        return json.loads(f.read_text(encoding="utf-8"))


def save_session(session: Dict[str, Any]) -> Dict[str, Any]:
    with _LOCK:
        session["revision"] = int(session.get("revision", 0)) + 1
        session["updated_at"] = now_iso()
        _session_file().write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
        return session


def bootstrap_default_session() -> Dict[str, Any]:
    cfg = load_config()
    sid = cfg.get("studio", {}).get("default_strategy", "limit-up-tight")
    ver = cfg.get("studio", {}).get("default_version", "v1.0")
    date = cfg.get("replay", {}).get("default_date", "2026-12-18")
    rtime = cfg.get("replay", {}).get("default_time", "09:42:00")

    screen = run_screening_pipeline(sid, ver, source="replay", date=date)
    replay = run_intraday_replay(date, rtime, sid, ver, focus_symbols=[s["symbol"] for s in screen["stage2_focus"]])
    screen["mode"] = "replay"
    screen["replay_time"] = rtime
    screen["alerts"] = replay["alerts"]
    screen["new_anomalies"] = replay["new_anomalies"]
    screen["suppressed_alerts"] = replay["suppressed"]
    screen["unverifiable_history"] = replay["unverifiable_history"]
    screen["task_status"] = "一筛完成 · 二筛完成"
    screen["revision"] = 1
    return save_session(screen)


def remove_from_focus(symbol: str, reason: str = "盘前语音移出重点") -> Dict[str, Any]:
    """Remove a stock from today's focus list ONLY — never modifies the underlying strategy YAML."""
    session = load_session()
    focus = session.get("stage2_focus", [])
    kept = []
    removed_item = None
    for st in focus:
        if st["symbol"] == symbol:
            removed_item = st
        else:
            kept.append(st)
    if not removed_item:
        raise KeyError(f"当前重点名单中未找到标的: {symbol}")

    session["stage2_focus"] = kept
    removed_list = session.setdefault("removed_by_user", [])
    removed_list.insert(0, {
        "symbol": removed_item["symbol"],
        "name": removed_item["name"],
        "reason": reason,
        "removed_at": now_iso(),
        "scope": "仅影响本次盘前计划（策略原版未改动）",
    })
    return save_session(session)


def update_rehearsal_branch(
    trigger: str,
    check: str,
    no_action: str,
    index: Optional[int] = None,
) -> Dict[str, Any]:
    """Add or update a pre-market scenario branch for today's plan only."""
    session = load_session()
    plan: List[Dict[str, Any]] = session.setdefault("rehearsal_plan", [])
    branch = {
        "trigger": trigger.strip(),
        "check": check.strip(),
        "no_action": no_action.strip(),
        "source": "session_voice_override",
        "updated_at": now_iso(),
    }
    if index is not None and 0 <= index < len(plan):
        plan[index] = branch
    else:
        plan.insert(0, branch)
    return save_session(session)
