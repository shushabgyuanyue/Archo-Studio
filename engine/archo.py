"""Archo Studio unified JSON-protocol CLI kernel (shared by desktop Agent & local Studio UI)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

ENGINE_DIR = Path(__file__).resolve().parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from core import __version__
from core.backtest_engine import list_archives, run_strategy_backtest
from core.config import fork_strategy_version, list_strategies, load_config, load_strategy
from core.pnl_log import (
    add_operation_log,
    add_pnl_record,
    build_continuous_return_analysis,
    load_operation_logs,
    load_pnl_records,
    update_pnl_record,
)
from core.replay_engine import compare_strategies, run_intraday_replay, run_whatif_simulation
from core.run_service import (
    get_run_candidate_evidence,
    get_run_readonly,
    list_runs_readonly,
    run_preopen_triage_for_run,
    search_run_candidates_readonly,
    start_screening_run,
    submit_stage2_judgments,
)
from core.strategy_engine import run_screening_pipeline
from core.workspace_store import load_session, remove_from_focus, save_session, update_rehearsal_branch


def _emit(data: Dict[str, Any], exit_code: int = 0) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))
    sys.exit(exit_code)


def cmd_doctor(_args: argparse.Namespace) -> None:
    cfg = load_config()
    strategies = list_strategies(cfg)
    has_pw = False
    try:
        import playwright  # noqa: F401
        has_pw = True
    except Exception:
        has_pw = False
    _emit({
        "ok": True,
        "version": __version__,
        "python": sys.version.split()[0],
        "playwright_available": has_pw,
        "ths_read_only": bool(cfg.get("ths", {}).get("read_only", True)),
        "trade_execution_enabled": False,
        "strategies_count": len(strategies),
        "strategies": [{"id": s["id"], "name": s["name"], "versions": [v["version"] for v in s["versions"]]} for s in strategies],
        "studio_url": f"http://{cfg['studio']['host']}:{cfg['studio']['port']}",
    })


def cmd_screen(args: argparse.Namespace) -> None:
    res = run_screening_pipeline(
        strategy_id=args.strategy,
        version=args.version,
        source=args.source,
        date=args.date,
        file_path=args.file,
        symbols_text=args.symbols,
    )
    if args.source == "replay":
        rep = run_intraday_replay(
            args.date,
            args.time,
            args.strategy,
            args.version,
            focus_symbols=[s["symbol"] for s in res["stage2_focus"]],
        )
        res["mode"] = "replay"
        res["replay_time"] = args.time
        res["alerts"] = rep["alerts"]
        res["new_anomalies"] = rep["new_anomalies"]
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
    _emit({
        "ok": saved["ok"],
        "error": saved["error"],
        "revision": saved["revision"],
        "mode": saved["mode"],
        "strategy": f"{saved['strategy']['name']} {saved['strategy']['version']}",
        "ths_source": saved["stage1"].get("source_label"),
        "ths_query": saved["stage1"].get("ths_query"),
        "counts": {
            "stage1_candidates": len(saved["stage1_candidates"]),
            "stage2_focus": len(saved["stage2_focus"]),
            "stage2_excluded": len(saved["stage2_excluded"]),
            "stage2_unverified": len(saved["stage2_unverified"]),
        },
        "focus": [{"symbol": s["symbol"], "name": s["name"], "reason": s.get("short_reason")} for s in saved["stage2_focus"]],
        "excluded": [{"symbol": s["symbol"], "name": s["name"], "reason": s.get("exclude_reason")} for s in saved["stage2_excluded"]],
        "unverified": [{"symbol": s["symbol"], "name": s["name"], "reason": s.get("exclude_reason")} for s in saved["stage2_unverified"]],
    })


def cmd_plan(args: argparse.Namespace) -> None:
    if args.action == "remove":
        saved = remove_from_focus(args.symbol, reason=args.reason or "盘前语音移出重点")
        _emit({
            "ok": True,
            "revision": saved["revision"],
            "removed_symbol": args.symbol,
            "remaining_focus_count": len(saved["stage2_focus"]),
            "strategy_modified": False,
            "note": "仅修改当日盘前计划，策略原版未改动。",
        })
    elif args.action == "branch":
        saved = update_rehearsal_branch(args.trigger, args.check, args.no_action, index=args.index)
        _emit({
            "ok": True,
            "revision": saved["revision"],
            "rehearsal_plan_count": len(saved["rehearsal_plan"]),
            "strategy_modified": False,
            "note": "已同步当日预演情景分支（策略原版未改动）。",
        })
    elif args.action == "show":
        sess = load_session()
        _emit({
            "ok": True,
            "revision": sess.get("revision"),
            "strategy": sess.get("strategy", {}),
            "rehearsal_plan": sess.get("rehearsal_plan", []),
            "removed_by_user": sess.get("removed_by_user", []),
        })


def cmd_replay(args: argparse.Namespace) -> None:
    sess = load_session()
    focus_syms = [s["symbol"] for s in sess.get("stage2_focus", [])] if not args.ignore_session else None
    rep = run_intraday_replay(args.date, args.time, args.strategy, args.version, focus_symbols=focus_syms)
    sess["mode"] = "replay"
    sess["trade_date"] = args.date
    sess["replay_time"] = args.time
    sess["alerts"] = rep["alerts"]
    sess["new_anomalies"] = rep["new_anomalies"]
    sess["suppressed_alerts"] = rep["suppressed"]
    sess["unverifiable_history"] = rep["unverifiable_history"]
    saved = save_session(sess)
    _emit({
        "ok": True,
        "revision": saved["revision"],
        "trade_date": args.date,
        "replay_time": args.time,
        "alerts_count": len(rep["alerts"]),
        "suppressed_count": rep["suppressed_count"],
        "alerts": rep["alerts"],
        "suppressed": rep["suppressed"],
        "trade_executed": False,
    })


def cmd_compare(args: argparse.Namespace) -> None:
    res = compare_strategies(args.date, args.time, args.strategy, args.version_a, args.version_b)
    _emit(res)


def cmd_whatif(args: argparse.Namespace) -> None:
    if "=" not in args.param:
        _emit({"ok": False, "error": "参数格式应为 key=value，例如 max_tight_amplitude_pct=12.0"}, exit_code=1)
    k, v = args.param.split("=", 1)
    res = run_whatif_simulation(args.date, args.time, args.strategy, args.version, k.strip(), float(v.strip()))
    _emit(res)


def cmd_strategy(args: argparse.Namespace) -> None:
    if args.action == "list":
        _emit({"ok": True, "strategies": list_strategies()})
    elif args.action == "fork":
        overrides = json.loads(args.overrides) if args.overrides else {}
        created = fork_strategy_version(args.strategy, args.from_version, args.to_version, overrides, note=args.note or "")
        _emit({
            "ok": True,
            "strategy_id": args.strategy,
            "from_version": args.from_version,
            "new_version": args.to_version,
            "yaml_path": created["yaml_path"],
            "note": "已创建新版本策略，原版完整保留。",
        })


def cmd_pnl(args: argparse.Namespace) -> None:
    if args.action == "list":
        _emit({"ok": True, "records": load_pnl_records()})
    elif args.action == "analysis":
        _emit(build_continuous_return_analysis())
    elif args.action == "record":
        rec = add_pnl_record(
            period=args.period,
            return_pct=args.return_pct,
            win_loss_ratio=args.win_loss_ratio,
            screenshot_path=args.screenshot,
            note=args.note or "",
        )
        _emit({"ok": True, "record": rec, "continuous_analysis": build_continuous_return_analysis()})
    elif args.action == "correct":
        rec = update_pnl_record(
            args.id,
            period=args.period,
            return_pct=args.return_pct,
            win_loss_ratio=args.win_loss_ratio,
            note=args.note,
        )
        _emit({"ok": True, "record": rec})


def cmd_log(args: argparse.Namespace) -> None:
    if args.action == "list":
        _emit({"ok": True, "logs": load_operation_logs()})
    elif args.action == "add":
        entry = add_operation_log(args.text, symbol=args.symbol, title=args.title)
        _emit({"ok": True, "entry": entry})


def cmd_ui(args: argparse.Namespace) -> None:
    from studio_ui.server import run_server
    cfg = load_config()
    host = args.host or cfg["studio"]["host"]
    port = args.port or int(cfg["studio"]["port"])
    run_server(host=host, port=port)


def cmd_ths_export(args: argparse.Namespace) -> None:
    from scripts.ths_iwencai_export import export_iwencai_list, open_login_window
    if args.login:
        _emit(open_login_window())
    query = args.query
    if not query:
        st = load_strategy(args.strategy, args.version)
        query = (st.get("stage1_ths") or {}).get("query", "")
    res = export_iwencai_list(
        query=query,
        max_candidates=args.max,
        headless=not args.headed,
        wait_ms=args.wait_ms,
        cdp_url=args.cdp_url,
    )
    if res.get("ok") and args.run_stage2:
        from datetime import datetime
        screen_res = run_screening_pipeline(
            strategy_id=args.strategy,
            version=args.version,
            source="file",
            date=datetime.now().strftime("%Y-%m-%d"),
            file_path=res["files"]["csv"],
        )
        screen_res["mode"] = "premarket"
        screen_res["task_status"] = "一筛导出完成 · 二筛完成"
        saved = save_session(screen_res)
        res["stage2"] = {
            "revision": saved["revision"],
            "focus_count": len(saved["stage2_focus"]),
            "excluded_count": len(saved["stage2_excluded"]),
            "unverified_count": len(saved["stage2_unverified"]),
        }
    _emit(res, exit_code=0 if res.get("ok") else 1)



def cmd_backtest(args: argparse.Namespace) -> None:
    res = run_strategy_backtest(args.strategy, args.version, save_archive=True)
    res.pop("preview_charts", None)
    _emit(res)


def cmd_archive(args: argparse.Namespace) -> None:
    _emit({"ok": True, "archives": list_archives()})


def cmd_run(args: argparse.Namespace) -> None:
    if args.action == "start":
        res = start_screening_run(
            strategy_id=args.strategy,
            version=args.version,
            source_mode=args.source_mode,
            trade_date=args.date,
            import_file=args.file,
            import_text=args.text,
            idempotency_key=args.idempotency_key,
            auto_finalize=not args.await_agent,
            enrich_focus_5m=args.enrich_5m,
            compare_with_local_db=args.compare_local,
        )
        run = res["run"]
        _emit({
            "ok": res["ok"],
            "deduplicated": res.get("deduplicated", False),
            "run_id": res["run_id"],
            "status": run.get("status"),
            "status_label": run.get("status_label"),
            "error": run.get("error"),
            "strategy": f"{run['strategy']['id']}@{run['strategy']['version']}",
            "source_label": run["stage1"]["source_label"],
            "data_as_of": run.get("data_as_of"),
            "counts": run.get("counts"),
            "stage2_summary": run.get("stage2_summary"),
            "local_vs_iwencai": run["stage1"].get("local_vs_iwencai"),
            "focus": [
                {
                    "symbol": c["symbol"],
                    "name": c["name"],
                    "short_reason": c["short_reason"],
                    "operation_rehearsal": c.get("operation_rehearsal"),
                }
                for c in run.get("candidates", [])
                if c["decision"] == "入选"
            ],
        }, exit_code=0 if res["ok"] else 1)
    elif args.action == "candidates":
        res = get_run_candidate_evidence(args.run_id, symbol=args.symbol)
        _emit(res, exit_code=0 if res.get("ok") else 1)
    elif args.action == "judge":
        judgments = json.loads(Path(args.judgments_file).read_text(encoding="utf-8")) if args.judgments_file else json.loads(args.judgments_json)
        res = submit_stage2_judgments(args.run_id, judgments, finalize=not args.keep_open)
        _emit(res, exit_code=0 if res.get("ok") else 1)
    elif args.action == "get":
        res = get_run_readonly(args.run_id)
        if res.get("run"):
            res["run"] = {**res["run"], "candidates": [{k: v for k, v in c.items() if k != "bars"} for c in res["run"].get("candidates", [])]}
        _emit(res, exit_code=0 if res.get("ok") else 1)
    elif args.action == "list":
        _emit(list_runs_readonly(limit=args.limit))
    elif args.action == "search":
        _emit(search_run_candidates_readonly(args.query or "", run_id=args.run_id, limit=args.limit))
    elif args.action == "triage":
        res = run_preopen_triage_for_run(run_id=args.run_id)
        _emit(res, exit_code=0 if res.get("ok") else 1)
    elif args.action == "sync-db":
        from core.local_kline_store import sync_active_a_share_universe
        res = sync_active_a_share_universe(target_count=args.limit, bars_limit=250)
        _emit(res, exit_code=0 if res.get("ok") else 1)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="archo", description="Archo Studio 确定性策略辅助 CLI 内核")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="环境与同花顺只读接入自检").set_defaults(func=cmd_doctor)

    sp = sub.add_parser("screen", help="执行一筛（同花顺）+ 二筛（策略形态）")
    sp.add_argument("--strategy", default="limit-up-tight")
    sp.add_argument("--version", default="v1.0")
    sp.add_argument("--source", choices=["iwencai", "file", "clipboard", "symbols", "replay"], default="replay")
    sp.add_argument("--date", default="2026-12-18")
    sp.add_argument("--time", default="09:42:00")
    sp.add_argument("--file", default=None, help="同花顺导出文件路径（source=file 时必填）")
    sp.add_argument("--symbols", default=None, help="同花顺网页可见标的文本或代码列表（source=symbols 时必填）")
    sp.set_defaults(func=cmd_screen)

    pl = sub.add_parser("plan", help="调整当日盘前重点与预演计划（不改策略原版）")
    pl.add_argument("action", choices=["show", "remove", "branch"])
    pl.add_argument("--symbol", default="")
    pl.add_argument("--reason", default="")
    pl.add_argument("--trigger", default="")
    pl.add_argument("--check", default="")
    pl.add_argument("--no-action", dest="no_action", default="")
    pl.add_argument("--index", type=int, default=None)
    pl.set_defaults(func=cmd_plan)

    rp = sub.add_parser("replay", help="回放早盘事件并按策略推送强相关提醒")
    rp.add_argument("--date", default="2026-12-18")
    rp.add_argument("--time", default="09:42:00")
    rp.add_argument("--strategy", default="limit-up-tight")
    rp.add_argument("--version", default="v1.0")
    rp.add_argument("--ignore-session", action="store_true")
    rp.set_defaults(func=cmd_replay)

    cp = sub.add_parser("compare", help="同一交易日与时点对比两版策略")
    cp.add_argument("--date", default="2026-12-18")
    cp.add_argument("--time", default="09:42:00")
    cp.add_argument("--strategy", default="limit-up-tight")
    cp.add_argument("--version-a", default="v1.0")
    cp.add_argument("--version-b", default="v1.1")
    cp.set_defaults(func=cmd_compare)

    wi = sub.add_parser("whatif", help="单规则推演（不作为真实收益）")
    wi.add_argument("--date", default="2026-12-18")
    wi.add_argument("--time", default="09:42:00")
    wi.add_argument("--strategy", default="limit-up-tight")
    wi.add_argument("--version", default="v1.0")
    wi.add_argument("--param", required=True, help="例如 max_tight_amplitude_pct=12.0")
    wi.set_defaults(func=cmd_whatif)

    st = sub.add_parser("strategy", help="查看或分叉保存新版本策略")
    st.add_argument("action", choices=["list", "fork"])
    st.add_argument("--strategy", default="limit-up-tight")
    st.add_argument("--from", dest="from_version", default="v1.0")
    st.add_argument("--to", dest="to_version", default="v1.2")
    st.add_argument("--overrides", default="{}")
    st.add_argument("--note", default="")
    st.set_defaults(func=cmd_strategy)

    pn = sub.add_parser("pnl", help="盈亏截图记录与连续收益分析（只记收益和盈亏比，缺项留空）")
    pn.add_argument("action", choices=["list", "record", "correct", "analysis"])
    pn.add_argument("--id", default="")
    pn.add_argument("--period", default=None)
    pn.add_argument("--return-pct", dest="return_pct", default=None)
    pn.add_argument("--win-loss-ratio", dest="win_loss_ratio", default=None)
    pn.add_argument("--screenshot", default=None)
    pn.add_argument("--note", default="")
    pn.set_defaults(func=cmd_pnl)

    lg = sub.add_parser("log", help="自然语言操作日志")
    lg.add_argument("action", choices=["list", "add"])
    lg.add_argument("--text", default="")
    lg.add_argument("--symbol", default=None)
    lg.add_argument("--title", default=None)
    lg.set_defaults(func=cmd_log)

    ui = sub.add_parser("ui", help="启动本地 Web 工作台")
    ui.add_argument("--host", default=None)
    ui.add_argument("--port", type=int, default=None)
    ui.set_defaults(func=cmd_ui)

    te = sub.add_parser("ths-export", help="同花顺问财 DOM/XHR 列表导出脚本（含诊断信息）")
    te.add_argument("--login", action="store_true", help="打开可见浏览器完成一次同花顺登录并持久化会话")
    te.add_argument("--strategy", default="limit-up-tight")
    te.add_argument("--version", default="v1.0")
    te.add_argument("--query", default=None)
    te.add_argument("--max", type=int, default=40)
    te.add_argument("--headed", action="store_true")
    te.add_argument("--wait-ms", type=int, default=6000)
    te.add_argument("--cdp-url", default=None)
    te.add_argument("--run-stage2", action="store_true", help="导出后自动执行二筛并同步 Studio")
    te.set_defaults(func=cmd_ths_export)

    bt = sub.add_parser("backtest", help="运行经典策略真实历史回溯并写入轻量本地归档")
    bt.add_argument("--strategy", default="ma-bull-breakout")
    bt.add_argument("--version", default="v1.0")
    bt.set_defaults(func=cmd_backtest)

    arc = sub.add_parser("archive", help="查看本地轻量策略归档索引")
    arc.add_argument("action", choices=["list"], default="list", nargs="?")
    arc.set_defaults(func=cmd_archive)

    rn = sub.add_parser("run", help="共用单次运行服务（与 MCP 同一条链路，按 run_id 原子保存）")
    rn.add_argument("action", choices=["start", "candidates", "judge", "get", "list", "search", "triage", "sync-db"])
    rn.add_argument("--run-id", dest="run_id", default=None)
    rn.add_argument("--strategy", default="limit-up-tight")
    rn.add_argument("--version", default=None)
    rn.add_argument("--source-mode", dest="source_mode", choices=["iwencai_live", "iwencai_import", "local_db", "demo"], default="iwencai_live")
    rn.add_argument("--date", default=None)
    rn.add_argument("--file", default=None)
    rn.add_argument("--text", default=None)
    rn.add_argument("--query", default="")
    rn.add_argument("--idempotency-key", dest="idempotency_key", default=None)
    rn.add_argument("--await-agent", dest="await_agent", action="store_true")
    rn.add_argument("--enrich-5m", dest="enrich_5m", action="store_true")
    rn.add_argument("--compare-local", dest="compare_local", action="store_true")
    rn.add_argument("--symbol", default=None)
    rn.add_argument("--judgments-json", dest="judgments_json", default="[]")
    rn.add_argument("--judgments-file", dest="judgments_file", default=None)
    rn.add_argument("--keep-open", dest="keep_open", action="store_true")
    rn.add_argument("--limit", type=int, default=20)
    rn.set_defaults(func=cmd_run)

    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as exc:
        _emit({"ok": False, "error": str(exc)}, exit_code=1)


if __name__ == "__main__":
    main()
