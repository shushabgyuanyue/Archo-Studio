"""End-to-end verification tests for Archo Studio core engine & local Web server."""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE_DIR))

from core.pnl_log import add_operation_log, add_pnl_record
from core.replay_engine import compare_strategies, run_intraday_replay, run_whatif_simulation
from core.strategy_engine import run_screening_pipeline
from core.ths_screener import parse_stocks_from_text
from core.workspace_store import bootstrap_default_session, remove_from_focus, update_rehearsal_branch
from studio_ui.server import ArchoHandler


def test_parse_ths_visible_table_text():
    sample = """
    1\t002261.SZ\t拓维信息\t25.88\t+7.48%
    2\t603019.SH\t中科曙光\t64.18\t+3.82%
    000977
    浪潮信息
    """
    parsed = parse_stocks_from_text(sample)
    assert [x["symbol"] for x in parsed] == ["002261", "603019", "000977"]
    assert parsed[0]["name"] == "拓维信息"
    assert parsed[1]["name"] == "中科曙光"
    assert parsed[2]["name"] == "浪潮信息"


def test_ths_export_script_dom_rows_and_csv():
    from scripts.ths_iwencai_export import _rows_to_candidates, save_export_files
    dom_res = {
        "rows": [
            ["1", "002261", "拓维信息", "25.88", "+7.48%"],
            ["2", "603019", "中科曙光", "64.18", "+3.82%"],
        ]
    }
    cands = _rows_to_candidates(dom_res, max_candidates=20)
    assert len(cands) == 2
    assert cands[0]["symbol"] == "002261" and cands[0]["name"] == "拓维信息"
    files = save_export_files(cands, "test query")
    assert Path(files["csv"]).exists() and Path(files["json"]).exists()


def test_stage1_stage2_traceable_and_unverified_not_guessed():
    res = run_screening_pipeline("limit-up-tight", "v1.0", source="replay", date="2026-12-18")
    assert res["ok"] is True
    assert len(res["stage1_candidates"]) == 7
    assert len(res["stage2_focus"]) == 4
    assert len(res["stage2_excluded"]) == 2
    assert len(res["stage2_unverified"]) == 1
    assert res["stage2_unverified"][0]["symbol"] == "600410"
    assert res["stage2_unverified"][0]["status_label"] == "未验证"


def test_voice_plan_edit_does_not_mutate_strategy():
    sess = bootstrap_default_session()
    orig_count = len(sess["stage2_focus"])
    updated = remove_from_focus("002460", reason="测试移出")
    assert len(updated["stage2_focus"]) == orig_count - 1
    assert any(r["symbol"] == "002460" for r in updated["removed_by_user"])
    updated2 = update_rehearsal_branch("冲高回落", "核对均价线与量能", "跌破均价线放弃")
    assert updated2["rehearsal_plan"][0]["source"] == "session_voice_override"


def test_morning_replay_dedup_and_noise_suppression():
    rep = run_intraday_replay("2026-12-18", "09:42:00", "limit-up-tight", "v1.0")
    assert rep["ok"] is True
    assert rep["suppressed_count"] >= 2  # duplicate + irrelevant noise suppressed
    assert any(a["symbol"] == "002261" and a["is_focus_hit"] for a in rep["alerts"])
    assert any(a["is_stale"] for a in rep["alerts"])


def test_ab_compare_and_whatif():
    cmp = compare_strategies("2026-12-18", "09:42:00", "limit-up-tight", "v1.0", "v1.1")
    assert cmp["ok"] is True
    assert len(cmp["only_a"]) >= 1
    assert any(x["symbol"] == "002460" for x in cmp["only_a"])
    assert len(cmp["unverifiable_items"]) >= 1

    wi = run_whatif_simulation("2026-12-18", "09:42:00", "limit-up-tight", "v1.0", "min_daily_amount_yi", 5.0)
    assert wi["is_simulation"] is True
    assert any(x["symbol"] == "002460" for x in wi["exited"])


def test_pnl_missing_fields_stay_blank_and_http_server(tmp_path: Path, monkeypatch):
    import core.pnl_log as pnl_mod
    monkeypatch.setattr(pnl_mod, "get_data_dir", lambda: tmp_path)

    rec = add_pnl_record(period="2026-12-18", return_pct="+2.30%", win_loss_ratio=None, note="测试缺项留空")
    assert rec["return_pct"] == "+2.30%"
    assert rec["win_loss_ratio"] is None

    log = add_operation_log("测试自然语言复盘记录", symbol="002261", title="单测日志")
    assert log["symbol"] == "002261"

    srv = ThreadingHTTPServer(("127.0.0.1", 18788), ArchoHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    time.sleep(0.25)
    try:
        for path in [
            "/",
            "/assets/studio.css",
            "/assets/chart.js",
            "/assets/app.js",
            "/api/session",
            "/api/compare",
            "/api/whatif?param=max_tight_amplitude_pct&value=12.0",
            "/api/pnl",
        ]:
            with urllib.request.urlopen(f"http://127.0.0.1:18788{path}", timeout=5) as r:
                assert r.status == 200
                data = r.read()
                assert len(data) > 50
                if path.startswith("/api/"):
                    parsed = json.loads(data.decode("utf-8"))
                    assert parsed["ok"] is True
    finally:
        srv.shutdown()
