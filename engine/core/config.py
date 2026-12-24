"""Configuration and versioned Strategy Skill loader."""
from __future__ import annotations

import copy
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

STUDIO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = STUDIO_ROOT / "config" / "studio.yaml"


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {
            "studio": {
                "name": "Archo Studio",
                "host": "127.0.0.1",
                "port": 8788,
                "default_strategy": "limit-up-tight",
                "default_version": "v1.0",
                "workspace_dir": str(STUDIO_ROOT),
                "data_dir": str(STUDIO_ROOT / "data"),
                "skills_dir": str(STUDIO_ROOT / "skills"),
            },
            "ths": {
                "default_source": "iwencai",
                "iwencai_url": "https://www.iwencai.com/unifiedwap/result",
                "kline_source": "eastmoney_public",
                "timeout_seconds": 15,
                "read_only": True,
                "respect_anti_bot": True,
            },
            "replay": {
                "default_date": "2026-12-18",
                "default_time": "09:42:00",
                "compare_version_a": "v1.0",
                "compare_version_b": "v1.1",
            },
        }
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}


def _resolve_studio_dir(raw: Optional[str], fallback: Path) -> Path:
    if not raw:
        return fallback
    s = str(raw)
    # On POSIX, Windows drive-letter paths like "d:/..." are treated as relative paths; fall back to STUDIO_ROOT
    if len(s) >= 2 and s[1] == ":" and not Path(s).exists():
        return fallback
    p = Path(s)
    return p if p.exists() else fallback


def get_data_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    env_dir = os.environ.get("ARCHO_DATA_DIR")
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    cfg = cfg or load_config()
    p = _resolve_studio_dir(cfg.get("studio", {}).get("data_dir"), STUDIO_ROOT / "data")
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_strategies_dir(cfg: Optional[Dict[str, Any]] = None) -> Path:
    cfg = cfg or load_config()
    skills_dir = _resolve_studio_dir(cfg.get("studio", {}).get("skills_dir"), STUDIO_ROOT / "skills")
    return skills_dir / "strategies"


def list_strategies(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    root = get_strategies_dir(cfg)
    if not root.exists():
        return []
    result: List[Dict[str, Any]] = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir():
            continue
        versions: List[Dict[str, Any]] = []
        for yf in sorted(folder.glob("v*.yaml")):
            data = yaml.safe_load(yf.read_text(encoding="utf-8")) or {}
            versions.append({
                "version": data.get("version", yf.stem),
                "created_at": data.get("created_at", ""),
                "description": data.get("description", ""),
                "file": str(yf),
            })
        if versions:
            latest = yaml.safe_load(Path(versions[-1]["file"]).read_text(encoding="utf-8")) or {}
            skill_md = folder / "SKILL.md"
            result.append({
                "id": folder.name,
                "name": latest.get("name", folder.name),
                "latest_version": versions[-1]["version"],
                "description": latest.get("description", ""),
                "market_regime": latest.get("market_regime", ""),
                "stage2_rules": latest.get("stage2_rules") or {},
                "intraday_rules": latest.get("intraday_rules") or {},
                "has_skill_md": skill_md.exists(),
                "versions": versions,
            })
    return result


def load_strategy(strategy_id: str, version: str = "v1.0", cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    root = get_strategies_dir(cfg)
    folder = root / strategy_id
    if not folder.exists():
        raise FileNotFoundError(f"策略不存在: {strategy_id}")
    vfile = folder / f"{version}.yaml"
    if not vfile.exists():
        raise FileNotFoundError(f"策略版本不存在: {strategy_id}@{version}")
    data = yaml.safe_load(vfile.read_text(encoding="utf-8")) or {}
    skill_md = folder / "SKILL.md"
    data["skill_md_path"] = str(skill_md) if skill_md.exists() else None
    data["yaml_path"] = str(vfile)
    return data


def fork_strategy_version(
    strategy_id: str,
    from_version: str,
    new_version: str,
    overrides: Dict[str, Any],
    note: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Create a new strategy version file without mutating the original version."""
    base = load_strategy(strategy_id, from_version, cfg)
    folder = get_strategies_dir(cfg) / strategy_id
    target = folder / f"{new_version}.yaml"
    if target.exists():
        raise FileExistsError(f"目标版本已存在，严禁覆盖旧版: {strategy_id}@{new_version}")

    new_data = copy.deepcopy(base)
    new_data.pop("skill_md_path", None)
    new_data.pop("yaml_path", None)
    new_data["version"] = new_version
    new_data["created_at"] = datetime.now().strftime("%Y-%m-%d")
    new_data["parent_version"] = from_version
    if note:
        new_data["description"] = f"{base.get('description', '')}（基于 {from_version} 沿用修改：{note}）"

    for section, vals in overrides.items():
        if isinstance(vals, dict) and isinstance(new_data.get(section), dict):
            new_data[section].update(vals)
        else:
            new_data[section] = vals

    target.write_text(yaml.safe_dump(new_data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    new_data["yaml_path"] = str(target)
    return new_data
