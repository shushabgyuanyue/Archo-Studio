"""Acceptance tests for single-run screening pipeline, MCP consistency, pure read-only Studio, and 4 edge cases."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

from core import run_service
from core.ths_screener import ensure_default_replay_pack
from studio_ui.server import ArchoHandler


def _fake_kline_fetcher_from_replay(symbol: str):
    pack = ensure_default_replay_pack("2026-12-18")
    for st in pack.get("stocks", []):
        if st["symbol"] == symbol:
            bars = st.get("bars") or []
            return {"ok": bool(bars), "symbol": symbol, "name": st["name"], "bars": bars, "fetched_at": "2026-12-18"}
    return {"ok": False, "symbol": symbol, "name": symbol, "bars": [], "error": "missing"}


def test_single_run_iwencai_import_and_agent_stage2_consistency(tmp_path: Path):
    """Acceptance 1 & 3b: iwencai_import -> programmatic Stage 2 -> Agent Stage 2 -> missing data stays 待核实."""
    fixture_csv = ROOT / "tests" / "fixtures" / "ths_sample_export.csv"
    res = run_service.start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="iwencai_import",
        trade_date="2026-12-18",
        import_file=str(fixture_csv),
        idempotency_key="import-20261218-v1",
        auto_finalize=False,
        kline_fetcher=_fake_kline_fetcher_from_replay,
        data_dir=tmp_path,
    )
    assert res["ok"] is True
    assert res["deduplicated"] is False
    run_id = res["run_id"]
    run = res["run"]
    assert run["stage1"]["source_mode"] == "iwencai_import"
    assert run["stage1"]["source_label"] == "问财导入"
    assert run["is_demo"] is False
    assert run["status"] == "awaiting_stage2"

    # 600410 has no K-line bars -> must be 待核实
    by_sym = {c["symbol"]: c for c in run["candidates"]}
    assert by_sym["600410"]["decision"] == "待核实"
    assert by_sym["002261"]["decision"] == "入选"

    # Agent reads compact evidence & submits Stage 2 judgments (including an invalid attempt to force missing-bar 600410 to 入选)
    ev = run_service.get_run_candidate_evidence(run_id, data_dir=tmp_path)
    assert ev["ok"] is True
    assert "skill_md" in ev and len(ev["candidates"]) == 3

    sub = run_service.submit_stage2_judgments(
        run_id,
        [
            {"symbol": "002261", "decision": "入选", "short_reason": "涨停后缩量收窄守住中位，形态清晰", "evidence_refs": ["缩量0.56x", "振幅7.0%"]},
            {"symbol": "600410", "decision": "入选", "short_reason": "尝试强制入选应被拦截"},
        ],
        finalize=True,
        data_dir=tmp_path,
    )
    assert sub["ok"] is True
    assert sub["status"] == "completed"

    # Verify read-only persistence & anti-fabrication guard
    loaded = run_service.get_run_readonly(run_id, data_dir=tmp_path)
    assert loaded["ok"] is True
    loaded_by_sym = {c["symbol"]: c for c in loaded["run"]["candidates"]}
    assert loaded_by_sym["002261"]["agent_judged"] is True
    assert loaded_by_sym["600410"]["decision"] == "待核实"  # Forced to 待核实 because K-line is missing


def test_edge_cases_iwencai_unavailable_duplicate_and_late_completion(tmp_path: Path):
    """Acceptance 3: iwencai unavailable (no Eastmoney fallback), duplicate submission, late old run completion."""
    # 1) Create an earlier successful run (run_1)
    r1 = run_service.start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="demo",
        trade_date="2026-12-17",
        idempotency_key="demo-20261217",
        auto_finalize=False,
        data_dir=tmp_path,
    )
    assert r1["ok"] is True
    run1_id = r1["run_id"]

    # 2) Duplicate submission with same idempotency_key -> returns same run_id, no duplicate record
    r1_dup = run_service.start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="demo",
        trade_date="2026-12-17",
        idempotency_key="demo-20261217",
        auto_finalize=False,
        data_dir=tmp_path,
    )
    assert r1_dup["deduplicated"] is True
    assert r1_dup["run_id"] == run1_id
    assert len(run_service.list_runs_readonly(data_dir=tmp_path)["runs"]) == 1

    # 3) Newer run (run_2) starts and finishes BEFORE run_1 finishes
    r2 = run_service.start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="demo",
        trade_date="2026-12-18",
        idempotency_key="demo-20261218",
        auto_finalize=True,
        data_dir=tmp_path,
    )
    run2_id = r2["run_id"]
    assert run_service.list_runs_readonly(data_dir=tmp_path)["latest_run_id"] == run2_id
    assert run_service.list_runs_readonly(data_dir=tmp_path)["latest_success_run_id"] == run2_id

    # 4) Old run_1 finishes LATE -> must NOT overwrite latest_run_id or latest_success_run_id
    late = run_service.submit_stage2_judgments(
        run1_id,
        [{"symbol": "002261", "decision": "入选", "short_reason": "旧任务晚完成"}],
        finalize=True,
        data_dir=tmp_path,
    )
    assert late["ok"] is True
    assert late["is_latest_active"] is False
    assert late["latest_run_id"] == run2_id
    idx = run_service.list_runs_readonly(data_dir=tmp_path)
    assert idx["latest_run_id"] == run2_id
    assert idx["latest_success_run_id"] == run2_id

    # 5) iwencai unavailable -> must fail cleanly, never switch to Eastmoney, never return demo/old candidates
    def failing_iwencai(query: str, max_candidates: int = 25):
        return {"ok": False, "status": "auth_or_access_denied", "error": "403 需登录", "candidates": []}

    r3 = run_service.start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="iwencai_live",
        trade_date="2026-12-21",
        iwencai_fetcher=failing_iwencai,
        data_dir=tmp_path,
    )
    assert r3["ok"] is False
    assert r3["run"]["status"] == "failed"
    assert "问财未取得结果" in r3["run"]["error"]
    assert r3["run"]["candidates"] == []
    assert r3["run"]["is_demo"] is False

    # Failed run still exposes previous successful run with explicit date & status
    loaded_fail = run_service.get_run_readonly(r3["run_id"], data_dir=tmp_path)
    assert loaded_fail["run"]["status"] == "failed"
    assert loaded_fail["previous_success"] is not None
    assert loaded_fail["previous_success"]["run_id"] == run2_id
    assert loaded_fail["previous_success"]["trade_date"] == "2026-12-18"
    assert loaded_fail["previous_success"]["status"] == "completed"


def test_readonly_api_does_not_fetch_network_or_write_files(tmp_path: Path):
    """Acceptance 2: Pure read-only Studio endpoints never touch network, never write files, never run backtests."""
    res = run_service.start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="demo",
        trade_date="2026-12-18",
        auto_finalize=True,
        data_dir=tmp_path,
    )
    run_id = res["run_id"]

    # Snapshot all files and mtimes under tmp_path before read-only calls
    before_snapshot = {str(p): p.stat().st_mtime_ns for p in tmp_path.rglob("*") if p.is_file()}

    with mock.patch("requests.get", side_effect=AssertionError("Read-only path must not make network GET")), \
         mock.patch("requests.post", side_effect=AssertionError("Read-only path must not make network POST")):
        r_list = run_service.list_runs_readonly(data_dir=tmp_path)
        r_latest = run_service.get_run_readonly(None, data_dir=tmp_path)
        r_by_id = run_service.get_run_readonly(run_id, data_dir=tmp_path)
        r_ev = run_service.get_run_candidate_evidence(run_id, data_dir=tmp_path)

    assert r_list["ok"] and r_latest["ok"] and r_by_id["ok"] and r_ev["ok"]
    assert r_by_id["run"]["run_id"] == run_id

    after_snapshot = {str(p): p.stat().st_mtime_ns for p in tmp_path.rglob("*") if p.is_file()}
    assert before_snapshot == after_snapshot


def test_mcp_stdio_single_run_roundtrip(tmp_path):
    """Acceptance 1: Complete single-run chain via real MCP stdio JSON-RPC."""
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "run_screen",
                "arguments": {
                    "strategy_id": "limit-up-tight",
                    "version": "v1.0",
                    "source_mode": "demo",
                    "trade_date": "2026-12-18",
                    "idempotency_key": "mcp-e2e-demo-test",
                },
            },
        },
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_run_result", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "archo://runs/latest"}},
    ]
    env = dict(os.environ)
    env["ARCHO_DATA_DIR"] = str(tmp_path)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "engine" / "mcp_server.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    out, err = proc.communicate("\n".join(json.dumps(r) for r in reqs) + "\n", timeout=20)
    assert proc.returncode == 0, err
    lines = [json.loads(x) for x in out.strip().splitlines() if x.strip()]
    assert len(lines) == 4

    run_resp = json.loads(lines[1]["result"]["content"][0]["text"])
    get_resp = json.loads(lines[2]["result"]["content"][0]["text"])
    res_resp = json.loads(lines[3]["result"]["contents"][0]["text"])

    assert run_resp["ok"] is True
    assert run_resp["is_demo"] is True
    assert run_resp["source_label"] == "演示"
    assert run_resp["run_id"] == get_resp["run_id"] == res_resp["run_id"]
    focus_syms_run = [x["symbol"] for x in run_resp["focus"]]
    focus_syms_get = [c["symbol"] for c in get_resp["candidates"] if c["decision"] == "入选"]
    assert focus_syms_run == focus_syms_get and len(focus_syms_run) > 0


def test_studio_http_pure_readonly_matches_mcp_run():
    """Acceptance 1 & 2 over HTTP: Studio serves the exact MCP run_id & focus list with zero disk writes or network calls."""
    latest = run_service.get_run_readonly(None)
    assert latest["ok"] and not latest.get("empty")
    expected_run_id = latest["run"]["run_id"]
    expected_focus = [c["symbol"] for c in latest["run"]["candidates"] if c["decision"] == "入选"]

    data_root = ROOT / "data"
    before = {str(p): p.stat().st_mtime_ns for p in data_root.rglob("*") if p.is_file()}

    srv = ThreadingHTTPServer(("127.0.0.1", 18792), ArchoHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    time.sleep(0.2)
    try:
        with mock.patch("requests.get", side_effect=AssertionError("Studio HTTP GET must not hit external network")):
            for path in ("/", "/assets/studio.css", "/assets/chart.js", "/assets/app.js", "/api/runs", "/api/runs/latest", f"/api/runs/{expected_run_id}"):
                with urllib.request.urlopen(f"http://127.0.0.1:18792{path}", timeout=5) as r:
                    assert r.status == 200
                    body = r.read()
                    if path == f"/api/runs/{expected_run_id}":
                        parsed = json.loads(body.decode("utf-8"))
                        assert parsed["ok"] is True
                        assert parsed["run"]["run_id"] == expected_run_id
                        assert [c["symbol"] for c in parsed["run"]["candidates"] if c["decision"] == "入选"] == expected_focus
    finally:
        srv.shutdown()

    after = {str(p): p.stat().st_mtime_ns for p in data_root.rglob("*") if p.is_file()}
    assert before == after

