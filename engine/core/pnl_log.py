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
        return []
    return json.loads(f.read_text(encoding="utf-8"))


def save_pnl_records(records: List[Dict[str, Any]]) -> None:
    _pnl_file().write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


def add_pnl_record(
    period: Optional[str] = None,
    return_pct: Optional[str] = None,
    win_loss_ratio: Optional[str] = None,
    screenshot_path: Optional[str] = None,
    note: str = "",
    return_reason: Optional[str] = None,
    action_advice: Optional[str] = None,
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
        "return_reason": _clean_optional(return_reason),
        "action_advice": _clean_optional(action_advice),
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
    return_reason: Optional[str] = None,
    action_advice: Optional[str] = None,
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
            if return_reason is not None:
                rec["return_reason"] = _clean_optional(return_reason)
            if action_advice is not None:
                rec["action_advice"] = _clean_optional(action_advice)
            rec["updated_at"] = now_iso()
            save_pnl_records(records)
            return rec
    raise KeyError(f"未找到盈亏记录: {record_id}")


def load_operation_logs() -> List[Dict[str, Any]]:
    f = _log_file()
    if not f.exists():
        return []
    return json.loads(f.read_text(encoding="utf-8"))


def add_operation_log(
    text: str,
    symbol: Optional[str] = None,
    title: Optional[str] = None,
    qa_pairs: Optional[List[Dict[str, str]]] = None,
    action_advice: Optional[str] = None,
    source: str = "agent_live",
) -> Dict[str, Any]:
    logs = load_operation_logs()
    entry = {
        "id": f"log_{uuid.uuid4().hex[:8]}",
        "timestamp": now_iso(),
        "symbol": symbol.strip() if symbol else None,
        "title": title.strip() if title else "语音问答复盘记录",
        "text": text.strip(),
        "qa_pairs": qa_pairs or [],
        "action_advice": _clean_optional(action_advice),
        "source": source,
        "is_demo": False,
    }
    logs.insert(0, entry)
    _log_file().write_text(json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8")
    return entry


def _parse_pct(val: Optional[str]) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace("%", "").replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except Exception:
        return None


def _parse_ratio(val: Optional[str]) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace(":1", "").replace(",", "")
    if not s:
        return None
    try:
        v = float(s)
        return v if v >= 0 else None
    except Exception:
        return None


def build_continuous_return_analysis(records: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Build continuous return analysis strictly from recorded screenshot entries (missing values are never fabricated)."""
    if records is None:
        f = _pnl_file()
        records = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []

    # Sort chronologically oldest -> newest (records are stored newest-first)
    ordered = list(reversed(records))
    series: List[Dict[str, Any]] = []
    nav = 1.0
    peak_nav = 1.0
    max_dd_pct = 0.0
    valid_returns: List[float] = []
    valid_ratios: List[float] = []
    missing_return_count = 0

    for rec in ordered:
        r_pct = _parse_pct(rec.get("return_pct"))
        ratio = _parse_ratio(rec.get("win_loss_ratio"))
        if ratio is not None:
            valid_ratios.append(ratio)

        if r_pct is None:
            missing_return_count += 1
            series.append({
                "id": rec.get("id"),
                "period": rec.get("period") or "未填区间",
                "return_pct": None,
                "cum_return_pct": None,
                "win_loss_ratio": ratio,
                "missing": True,
                "note": rec.get("note") or "",
            })
            continue

        prev_r = valid_returns[-1] if valid_returns else None
        delta_pct = round(r_pct - prev_r, 2) if prev_r is not None else None
        valid_returns.append(r_pct)
        nav *= (1.0 + r_pct / 100.0)
        peak_nav = max(peak_nav, nav)
        dd = round((nav / peak_nav - 1.0) * 100.0, 2)
        if dd < max_dd_pct:
            max_dd_pct = dd
        series.append({
            "id": rec.get("id"),
            "period": rec.get("period") or "未填区间",
            "return_pct": round(r_pct, 2),
            "delta_pct": delta_pct,
            "cum_return_pct": round((nav - 1.0) * 100.0, 2),
            "win_loss_ratio": ratio,
            "missing": False,
            "note": rec.get("note") or "",
            "return_reason": rec.get("return_reason") or rec.get("note") or "",
            "action_advice": rec.get("action_advice") or "",
        })

    # Compute current winning/losing streak from latest valid entries
    streak_type = "无"
    streak_len = 0
    for val in reversed(valid_returns):
        if val > 0:
            if streak_type in ("无", "连盈"):
                streak_type = "连盈"
                streak_len += 1
            else:
                break
        elif val < 0:
            if streak_type in ("无", "连亏"):
                streak_type = "连亏"
                streak_len += 1
            else:
                break
        else:
            break

    pos_count = sum(1 for x in valid_returns if x > 0)
    win_rate_pct = round(pos_count / len(valid_returns) * 100.0, 1) if valid_returns else None
    cum_return_pct = round((nav - 1.0) * 100.0, 2) if valid_returns else None
    avg_ratio = round(sum(valid_ratios) / len(valid_ratios), 2) if valid_ratios else None

    if not valid_returns:
        review_hint = "暂无有效收益截图记录，上传账户截图即可开始连续收益分析。"
    elif streak_type == "连亏" and streak_len >= 2:
        review_hint = f"已连续 {streak_len} 期回撤（最大连续回撤 {max_dd_pct:.2f}%），建议结合操作日志复查是否触及策略失效窗口。"
    elif streak_type == "连盈" and streak_len >= 2:
        review_hint = f"当前连续 {streak_len} 期正收益（累计 {cum_return_pct:+.2f}%），注意核对收益来源是否仍贴合当前策略规则。"
    else:
        review_hint = f"已串联 {len(valid_returns)} 期有效收益（累计 {cum_return_pct:+.2f}%，胜率 {win_rate_pct}%），缺项已留空不补猜。"

    return {
        "ok": True,
        "total_records": len(ordered),
        "valid_return_count": len(valid_returns),
        "missing_return_count": missing_return_count,
        "cum_return_pct": cum_return_pct,
        "win_rate_pct": win_rate_pct,
        "max_drawdown_pct": round(max_dd_pct, 2) if valid_returns else None,
        "avg_win_loss_ratio": avg_ratio,
        "streak": {"type": streak_type, "length": streak_len},
        "review_hint": review_hint,
        "disclaimer": "仅基于已录入截图中明确可见的收益率串联，缺项留空不插值不推算。",
        "series": series,
    }
