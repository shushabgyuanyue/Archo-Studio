"""PnL screenshot records (return & win/loss ratio only, blanks stay blank) and natural-language operation logs."""
from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import get_data_dir, now_iso


def _pnl_file() -> Path:
    d = get_data_dir() / "pnl"
    d.mkdir(parents=True, exist_ok=True)
    return d / "pnl_records.json"


def _log_file() -> Path:
    d = get_data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d / "operation_logs.json"


def get_pnl_uploads_dir() -> Path:
    d = get_data_dir() / "pnl" / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean_optional(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def load_pnl_records() -> List[Dict[str, Any]]:
    f = _pnl_file()
    if not f.exists():
        # Seed one clearly tagged demo record so the panel isn't bare on first launch
        seed = [
            {
                "id": "pnl_demo_01",
                "period": "2026-12-14 ~ 2026-12-18",
                "return_pct": "+4.82%",
                "win_loss_ratio": "2.15",
                "screenshot_name": None,
                "screenshot_url": None,
                "note": "演示记录 · 仅保留截图中明确可见的收益与盈亏比，缺项留空不推算",
                "is_demo": True,
                "updated_at": now_iso(),
            }
        ]
        f.write_text(json.dumps(seed, ensure_ascii=False, indent=2), encoding="utf-8")
        return seed
    return json.loads(f.read_text(encoding="utf-8"))


def save_pnl_records(records: List[Dict[str, Any]]) -> None:
    _pnl_file().write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


def add_pnl_record(
    period: Optional[str] = None,
    return_pct: Optional[str] = None,
    win_loss_ratio: Optional[str] = None,
    screenshot_path: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Record visible PnL values from a screenshot. Missing fields remain None (never inferred)."""
    records = load_pnl_records()
    saved_name = None
    if screenshot_path:
        src = Path(screenshot_path)
        if src.exists():
            saved_name = f"{uuid.uuid4().hex[:8]}_{src.name}"
            shutil.copy2(src, get_pnl_uploads_dir() / saved_name)

    rec = {
        "id": f"pnl_{uuid.uuid4().hex[:8]}",
        "period": _clean_optional(period),
        "return_pct": _clean_optional(return_pct),
        "win_loss_ratio": _clean_optional(win_loss_ratio),
        "screenshot_name": saved_name,
        "screenshot_url": f"/api/pnl/image/{saved_name}" if saved_name else None,
        "note": note.strip(),
        "is_demo": False,
        "updated_at": now_iso(),
    }
    records.insert(0, rec)
    save_pnl_records(records)
    return rec


def update_pnl_record(
    record_id: str,
    period: Optional[str] = None,
    return_pct: Optional[str] = None,
    win_loss_ratio: Optional[str] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    records = load_pnl_records()
    for rec in records:
        if rec["id"] == record_id:
            if period is not None:
                rec["period"] = _clean_optional(period)
            if return_pct is not None:
                rec["return_pct"] = _clean_optional(return_pct)
            if win_loss_ratio is not None:
                rec["win_loss_ratio"] = _clean_optional(win_loss_ratio)
            if note is not None:
                rec["note"] = note.strip()
            rec["updated_at"] = now_iso()
            save_pnl_records(records)
            return rec
    raise KeyError(f"未找到盈亏记录: {record_id}")


def load_operation_logs() -> List[Dict[str, Any]]:
    f = _log_file()
    if not f.exists():
        seed = [
            {
                "id": "log_demo_02",
                "timestamp": "2026-12-18 15:18:00",
                "symbol": "002460",
                "title": "收盘复盘 · 赣锋锂业按不做条件放弃",
                "text": "早盘 09:37 赣锋锂业脉冲冲高到 +7.21% 触发复看，但核对板块无前排助攻且 09:42 回落跌破分时均价线，按预演的不做条件没有追高。收盘回看避免了冲高回落套牢。",
                "is_demo": True,
            },
            {
                "id": "log_demo_01",
                "timestamp": "2026-12-18 09:45:00",
                "symbol": "002261",
                "title": "早盘观察 · 拓维信息命中重点并达成交证据",
                "text": "09:39 拓维信息涨幅突破 +7.48% 并站稳近5日箱体上沿，前9分钟成交额已达昨日 44%，算力板块有2只前排封板助攻。符合策略 A v1.0 复看条件，记录人工观察。",
                "is_demo": True,
            },
        ]
        f.write_text(json.dumps(seed, ensure_ascii=False, indent=2), encoding="utf-8")
        return seed
    return json.loads(f.read_text(encoding="utf-8"))


def add_operation_log(text: str, symbol: Optional[str] = None, title: Optional[str] = None) -> Dict[str, Any]:
    logs = load_operation_logs()
    entry = {
        "id": f"log_{uuid.uuid4().hex[:8]}",
        "timestamp": now_iso(),
        "symbol": symbol.strip() if symbol else None,
        "title": title.strip() if title else "操作与复盘记录",
        "text": text.strip(),
        "is_demo": False,
    }
    logs.insert(0, entry)
    _log_file().write_text(json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8")
    return entry
