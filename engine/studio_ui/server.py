"""Local HTTP server for Archo Studio Web Workbench (strictly read-only market & strategy assistance)."""
from __future__ import annotations

import base64
import json
import mimetypes
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

from core.backtest_engine import list_archives, run_strategy_backtest
from core.daily_review_engine import build_daily_review_readonly
from core.multi_strategy_backtest import run_multi_strategy_backtest_comparison
from core.studio_agent_api import get_studio_ui_snapshot, studio_set_state
from core.config import get_data_dir, list_strategies, load_config, load_strategy
from core.pnl_log import (
    add_operation_log,
    add_pnl_record,
    build_continuous_return_analysis,
    get_pnl_uploads_dir,
    load_operation_logs,
    load_pnl_records,
    update_pnl_record,
)
from core.replay_engine import compare_strategies, run_intraday_replay, run_whatif_simulation
from core.run_service import get_run_readonly, list_runs_readonly, search_run_candidates_readonly, start_screening_run
from core.strategy_engine import run_screening_pipeline
from core.workspace_store import load_session, remove_from_focus, save_session, update_rehearsal_branch

WEB_DIR = Path(__file__).resolve().parent / "web"


class ArchoHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(404, "Not Found")
            return
        ctype, _ = mimetypes.guess_type(str(path))
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8" if (ctype or "").startswith("text/") or path.suffix in (".js", ".css", ".html") else (ctype or "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path in ("/", "/index.html"):
                self._send_file(WEB_DIR / "index.html")
                return
            if path.startswith("/assets/"):
                rel = path[len("/assets/"):]
                target = (WEB_DIR / rel).resolve()
                if WEB_DIR.resolve() not in target.parents:
                    self.send_error(403, "Forbidden")
                    return
                self._send_file(target)
                return
            if path.startswith("/api/pnl/image/"):
                fname = Path(path[len("/api/pnl/image/"):]).name
                self._send_file(get_pnl_uploads_dir() / fname)
                return

            if path == "/api/runs":
                limit = int(qs.get("limit", ["30"])[0])
                self._send_json(list_runs_readonly(limit=limit))
                return

            if path == "/api/runs/latest":
                res = get_run_readonly(None)
                since = qs.get("since_updated", [None])[0]
                run = res.get("run")
                if since and run and str(run.get("updated_at")) == str(since):
                    self._send_json({"ok": True, "unchanged": True, "run_id": run.get("run_id"), "updated_at": run.get("updated_at")})
                    return
                self._send_json(res)
                return

            if path.startswith("/api/runs/"):
                rest = urllib.parse.unquote(path[len("/api/runs/"):]).strip("/")
                if rest.endswith("/search"):
                    run_id = rest[:-len("/search")].strip("/")
                    q = qs.get("q", [""])[0]
                    limit = int(qs.get("limit", ["20"])[0])
                    self._send_json(search_run_candidates_readonly(q, run_id=None if run_id == "latest" else run_id, limit=limit))
                    return
                run_id = rest
                res = get_run_readonly(run_id)
                since = qs.get("since_updated", [None])[0]
                run = res.get("run")
                if since and run and str(run.get("updated_at")) == str(since):
                    self._send_json({"ok": True, "unchanged": True, "run_id": run.get("run_id"), "updated_at": run.get("updated_at")})
                    return
                self._send_json(res, status=200 if res.get("ok") else 404)
                return

            if path == "/api/session":
                sess = load_session()
                since_rev = qs.get("since_rev", [None])[0]
                if since_rev is not None and str(sess.get("revision")) == str(since_rev):
                    self._send_json({"ok": True, "unchanged": True, "revision": sess.get("revision")})
                    return
                self._send_json({"ok": True, "unchanged": False, "session": sess})
                return

            if path == "/api/agent-studio":
                self._send_json(get_studio_ui_snapshot())
                return

            if path == "/api/strategies":
                st_state = get_studio_ui_snapshot().get("state") or {}
                strats = list_strategies()
                # Strictly read-only: parse latest saved multi-strategy backtest comparison table if present
                eval_map = {}
                eval_report_date = None
                try:
                    import re
                    bt_dir = Path(__file__).resolve().parent.parent.parent / "docs" / "backtests"
                    if bt_dir.exists():
                        comp_files = sorted(bt_dir.glob("*multi-strategy-compare.md"), reverse=True)
                        if comp_files:
                            eval_report_date = comp_files[0].name[:10]
                            for ln in comp_files[0].read_text(encoding="utf-8").splitlines():
                                if not ln.startswith("|") or "`" not in ln:
                                    continue
                                cells = [c.strip() for c in ln.strip().strip("|").split("|")]
                                m = re.search(r"`([a-z0-9\-]+)@", cells[0]) if cells else None
                                if m and len(cells) >= 8:
                                    eval_map[m.group(1)] = {
                                        "signals": cells[1],
                                        "win_5d": cells[2],
                                        "pop_7_5d": cells[3],
                                        "avg_ret_5d": cells[4],
                                        "avg_mfe_5d": cells[5],
                                        "avg_mae_5d": cells[6],
                                        "win_loss_ratio": cells[7],
                                    }
                except Exception:
                    pass
                for s in strats:
                    s["backtest_eval"] = eval_map.get(s["id"])
                self._send_json({
                    "ok": True,
                    "active_strategy": st_state.get("active_strategy"),
                    "eval_report_date": eval_report_date,
                    "strategies": strats,
                })
                return

            if path == "/api/strategies/detail":
                sid = (qs.get("id", [""])[0] or "").strip()
                ver = qs.get("version", [None])[0]
                if not sid:
                    self._send_json({"ok": False, "error": "缺少策略 id"}, status=400)
                    return
                cfg = load_strategy(sid, ver)
                skill_p = Path(cfg["skill_md_path"]) if cfg.get("skill_md_path") else None
                skill_md = skill_p.read_text(encoding="utf-8") if (skill_p and skill_p.exists()) else ""
                self._send_json({
                    "ok": True,
                    "strategy": {
                        "id": cfg["id"],
                        "name": cfg.get("name") or cfg["id"],
                        "version": cfg.get("version"),
                        "description": cfg.get("description") or "",
                        "market_regime": cfg.get("market_regime") or "",
                        "stage1_ths": cfg.get("stage1_ths") or {},
                        "stage2_rules": cfg.get("stage2_rules") or {},
                        "intraday_rules": cfg.get("intraday_rules") or {},
                        "skill_md": skill_md,
                    },
                })
                return

            if path == "/api/compare":
                date = qs.get("date", ["2026-12-18"])[0]
                rtime = qs.get("time", ["09:42:00"])[0]
                sid = qs.get("strategy", ["limit-up-tight"])[0]
                va = qs.get("version_a", ["v1.0"])[0]
                vb = qs.get("version_b", ["v1.1"])[0]
                self._send_json(compare_strategies(date, rtime, sid, va, vb))
                return

            if path == "/api/whatif":
                date = qs.get("date", ["2026-12-18"])[0]
                rtime = qs.get("time", ["09:42:00"])[0]
                sid = qs.get("strategy", ["limit-up-tight"])[0]
                ver = qs.get("version", ["v1.0"])[0]
                param = qs.get("param", ["max_tight_amplitude_pct"])[0]
                val = float(qs.get("value", ["12.0"])[0])
                self._send_json(run_whatif_simulation(date, rtime, sid, ver, param, val))
                return

            if path == "/api/skills":
                skills_root = Path(__file__).resolve().parent.parent.parent / "skills"
                items = []
                if skills_root.exists() and skills_root.is_dir():
                    for p in sorted(skills_root.rglob("SKILL.md")):
                        rel = p.relative_to(skills_root).as_posix()
                        text = p.read_text(encoding="utf-8")
                        category = "策略 Skill" if rel.startswith("strategies/") else "系统 Skill"
                        sid = p.parent.name
                        title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("# ")), sid)
                        items.append({
                            "id": sid,
                            "category": category,
                            "path": f"skills/{rel}",
                            "title": title,
                            "content": text,
                        })
                self._send_json({"ok": True, "skills": items})
                return

            if path == "/api/backtest-docs":
                docs_dir = Path(__file__).resolve().parent.parent.parent / "docs" / "backtests"
                items = []
                if docs_dir.exists() and docs_dir.is_dir():
                    for p in sorted(docs_dir.glob("*.md"), reverse=True):
                        if p.name.lower() == "readme.md":
                            continue
                        text = p.read_text(encoding="utf-8")
                        first_h = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), p.stem)
                        items.append({
                            "filename": p.name,
                            "title": first_h,
                            "content": text,
                        })
                self._send_json({"ok": True, "docs": items})
                return

            if path == "/api/backtest":
                bundle_p = get_data_dir() / "cache" / "backtest_ui_bundle.json"
                if bundle_p.exists():
                    bundle = json.loads(bundle_p.read_text(encoding="utf-8"))
                else:
                    bundle = {
                        "ma-bull-breakout@v1.0": run_strategy_backtest("ma-bull-breakout", "v1.0", save_archive=True),
                        "bottom-volume-rebound@v1.0": run_strategy_backtest("bottom-volume-rebound", "v1.0", save_archive=True),
                        "limit-up-tight@v1.0": run_strategy_backtest("limit-up-tight", "v1.0", save_archive=True),
                    }
                self._send_json({"ok": True, "backtests": bundle, "archives": list_archives()})
                return

            if path == "/api/daily-review":
                review_dt = qs.get("date", [None])[0]
                self._send_json(build_daily_review_readonly(review_date=review_dt))
                return

            if path == "/api/pnl":
                pnl_file = get_data_dir() / "pnl" / "pnl_records.json"
                log_file = get_data_dir() / "logs" / "operation_logs.json"
                records = json.loads(pnl_file.read_text(encoding="utf-8")) if pnl_file.exists() else []
                logs = json.loads(log_file.read_text(encoding="utf-8")) if log_file.exists() else []
                self._send_json({
                    "ok": True,
                    "records": records,
                    "logs": logs,
                    "analysis": build_continuous_return_analysis(records),
                })
                return

            self.send_error(404, "Not Found")
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=500)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/studio-state":
            body = self._read_json()
            self._send_json(studio_set_state(market_mood=body.get("market_mood"), active_strategy=body.get("active_strategy"), active_preset=body.get("active_preset"), note=body.get("note", "UI切换")))
            return
        try:
            body = self._read_json()

            if path == "/api/strategy/switch":
                sid = str(body.get("strategy_id") or "").strip()
                ver = body.get("version") or "v1.0"
                if not sid:
                    self._send_json({"ok": False, "error": "缺少 strategy_id"}, status=400)
                    return
                # Agent-first: ONLY persist active strategy selection; actual screening is triggered by Agent reading the active Skill
                saved = studio_set_state(active_strategy=f"{sid}@{ver}", note="UI切换当前应用策略")
                self._send_json({
                    "ok": True,
                    "active_strategy": f"{sid}@{ver}",
                    "state": saved.get("state") or saved,
                })
                return

            if path == "/api/backtests/compare-all":
                sample_n = int(body.get("sample_dates_count") or 18)
                res = run_multi_strategy_backtest_comparison(sample_dates_count=sample_n, save_report=True)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/screen":
                sid = body.get("strategy", "limit-up-tight")
                ver = body.get("version", "v1.0")
                source = body.get("source", "replay")
                date = body.get("date", "2026-12-18")
                rtime = body.get("time", "09:42:00")
                res = run_screening_pipeline(sid, ver, source=source, date=date, file_path=body.get("file"))
                if source == "replay":
                    rep = run_intraday_replay(date, rtime, sid, ver, focus_symbols=[s["symbol"] for s in res["stage2_focus"]])
                    res["mode"] = body.get("mode", "replay")
                    res["replay_time"] = rtime if res["mode"] == "replay" else None
                    res["alerts"] = rep["alerts"] if res["mode"] != "premarket" else []
                    res["new_anomalies"] = rep["new_anomalies"] if res["mode"] != "premarket" else []
                    res["suppressed_alerts"] = rep["suppressed"]
                    res["unverifiable_history"] = rep["unverifiable_history"]
                else:
                    res["mode"] = "premarket"
                    res["replay_time"] = None
                    res["alerts"] = []
                    res["new_anomalies"] = []
                    res["suppressed_alerts"] = []
                    res["unverifiable_history"] = []
                res["task_status"] = "一筛完成 · 二筛完成" if res["ok"] else "一筛受阻 · 未生成替代数据"
                saved = save_session(res)
                self._send_json({"ok": saved["ok"], "error": saved["error"], "session": saved})
                return

            if path == "/api/plan/remove":
                saved = remove_from_focus(body["symbol"], reason=body.get("reason") or "盘前移出重点")
                self._send_json({"ok": True, "session": saved})
                return

            if path == "/api/plan/branch":
                saved = update_rehearsal_branch(
                    body.get("trigger", ""),
                    body.get("check", ""),
                    body.get("no_action", ""),
                    index=body.get("index"),
                )
                self._send_json({"ok": True, "session": saved})
                return

            if path == "/api/pnl/record":
                screenshot_path = None
                img_b64 = body.get("image_base64")
                img_name = body.get("image_name") or "screenshot.png"
                if img_b64:
                    header, _, raw_b64 = img_b64.partition(",")
                    payload_b64 = raw_b64 if raw_b64 else header
                    ext = Path(img_name).suffix or ".png"
                    tmp_path = get_pnl_uploads_dir() / f"raw_{uuid.uuid4().hex[:8]}{ext}"
                    tmp_path.write_bytes(base64.b64decode(payload_b64))
                    screenshot_path = str(tmp_path)
                rec = add_pnl_record(
                    period=body.get("period"),
                    return_pct=body.get("return_pct"),
                    win_loss_ratio=body.get("win_loss_ratio"),
                    screenshot_path=screenshot_path,
                    note=body.get("note", ""),
                )
                self._send_json({"ok": True, "record": rec, "records": load_pnl_records()})
                return

            if path == "/api/pnl/correct":
                rec = update_pnl_record(
                    body["id"],
                    period=body.get("period"),
                    return_pct=body.get("return_pct"),
                    win_loss_ratio=body.get("win_loss_ratio"),
                    note=body.get("note"),
                )
                self._send_json({"ok": True, "record": rec, "records": load_pnl_records()})
                return

            if path == "/api/log/add":
                entry = add_operation_log(
                    body.get("text", ""),
                    symbol=body.get("symbol"),
                    title=body.get("title"),
                )
                self._send_json({"ok": True, "entry": entry, "logs": load_operation_logs()})
                return

            self.send_error(404, "Not Found")
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=500)


def run_server(host: str = "127.0.0.1", port: int = 8788) -> None:
    # Pure read-only startup: do not auto-create sessions, run backtests, or fetch market data
    srv = ThreadingHTTPServer((host, port), ArchoHandler)
    print(f"Archo Studio running at http://{host}:{port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
