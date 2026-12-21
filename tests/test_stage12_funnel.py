"""Tests for 1000-stock local DB funnel, local-vs-iwencai comparison, exclusion breakdown, pool search, and 5m rehearsal."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

from core.focus_enrichment import analyze_5m_structure, build_operation_rehearsal, evaluate_watch_line_drift
from core.local_kline_store import bulk_upsert_stocks, compare_local_vs_iwencai, get_store_stats_readonly
from core.run_service import get_run_readonly, run_preopen_triage_for_run, search_run_candidates_readonly, start_screening_run
from core.ths_screener import _gen_bars


def _fake_5m_fetcher(symbol: str):
    if symbol == "000001":
        bars = [
            {"time": f"2026-12-18 14:{i*5:02d}", "open": 25.0 + i * 0.05, "high": 25.1 + i * 0.05, "low": 24.95 + i * 0.05, "close": 25.08 + i * 0.05, "volume": 1200 + i * 100, "amount": 3e6}
            for i in range(1, 10)
        ]
        return {"ok": True, "symbol": symbol, "bars": bars}
    return {"ok": False, "symbol": symbol, "bars": [], "status": "未获取"}


def test_1000_stock_local_funnel_breakdown_search_and_5m_rehearsal(tmp_path: Path):
    # Populate 1000 stocks in local SQLite DB in a single fast transaction (5 focus + 995 excluded)
    batch = []
    for i in range(1, 1001):
        sym = f"{i:06d}"
        if i <= 5:
            bars = _gen_bars("2026-12-18", 20.0 + i, limit_up_offset=5, consolidation_amp=8.5, vol_shrink=0.55, daily_amount_yi=12.0, seed=i)
        elif i <= 500:
            bars = _gen_bars("2026-12-18", 20.0, limit_up_offset=5, consolidation_amp=32.0, vol_shrink=0.60, daily_amount_yi=8.0, seed=i % 7 + 1)
        elif i <= 800:
            bars = _gen_bars("2026-12-18", 20.0, limit_up_offset=5, consolidation_amp=10.0, vol_shrink=1.10, daily_amount_yi=8.0, seed=i % 7 + 1)
        else:
            bars = _gen_bars("2026-12-18", 20.0, limit_up_offset=4, consolidation_amp=12.0, vol_shrink=0.65, daily_amount_yi=8.0, break_mid=True, seed=i % 7 + 1)
        batch.append({"symbol": sym, "name": f"测试股{i:04d}", "bars": bars})
    bulk_upsert_stocks(batch, data_dir=tmp_path)

    stats = get_store_stats_readonly(data_dir=tmp_path)
    assert stats["stocks_count"] == 1000

    # Run full Stage 1 (local_db) -> Stage 2 -> Focus-only 5-primitive annotations + 5m rehearsal
    t_run = time.perf_counter()
    res = start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="local_db",
        trade_date="2026-12-18",
        enrich_focus_5m=True,
        kline_5m_fetcher=_fake_5m_fetcher,
        data_dir=tmp_path,
    )
    elapsed = time.perf_counter() - t_run
    assert res["ok"] is True
    assert elapsed < 10.0

    run = res["run"]
    assert run["counts"]["stage1_candidates"] == 1000
    assert run["counts"]["focus"] == 5
    assert run["counts"]["excluded"] == 995

    # Stage-2 exclusion breakdown exists and sums cleanly
    summary = run["stage2_summary"]
    assert summary["total_evaluated"] == 1000
    assert summary["focus_count"] == 5
    assert sum(b["count"] for b in summary["breakdown"]) == 995

    # Only focus stocks get annotations, watch_lines, drift, and operation_rehearsal
    by_sym = {c["symbol"]: c for c in run["candidates"]}
    assert len(by_sym["000001"]["annotations"]) >= 4
    assert by_sym["000001"]["m5_analysis"]["available"] is True
    assert by_sym["000001"]["operation_rehearsal"]["has_5m_evidence"] is True
    # Focus stock without 5m data explicitly marks unavailable (never fabricated)
    assert by_sym["000002"]["m5_analysis"]["available"] is False
    assert "未获取" in by_sym["000002"]["operation_rehearsal"]["confirm_5m"]
    # Excluded stock skips heavy annotations & 5m fetch
    assert by_sym["000200"]["annotations"] == []
    assert by_sym["000200"]["bars_5m"] == []

    # Specific stock search across full 1000-stock pool finds excluded stock with exact reason
    sr = search_run_candidates_readonly("000200", run_id=run["run_id"], data_dir=tmp_path)
    assert sr["ok"] is True
    assert sr["match_count"] == 1
    assert sr["matches"][0]["decision"] == "排除"
    assert "振幅" in sr["matches"][0]["exclude_reason"]


def test_local_vs_iwencai_comparison_and_drift_check():
    local = [{"symbol": "002261", "name": "拓维信息"}, {"symbol": "603019", "name": "中科曙光"}, {"symbol": "000977", "name": "浪潮信息"}]
    iwc = [{"symbol": "002261", "name": "拓维信息"}, {"symbol": "603019", "name": "中科曙光"}, {"symbol": "002460", "name": "赣锋锂业"}]
    cmp = compare_local_vs_iwencai(local, iwc)
    assert cmp["overlap_count"] == 2
    assert cmp["only_in_local_count"] == 1
    assert cmp["only_in_iwencai_count"] == 1

    # 0-Token drift check
    watch = [
        {"role": "breakout", "price": 106.10, "label": "上沿"},
        {"role": "support", "price": 102.00, "label": "分水岭"},
        {"role": "stop_loss", "price": 98.50, "label": "防守"},
    ]
    bars_ok = [
        {"date": f"2026-12-1{i}", "open": 103.0, "high": 105.0, "low": 102.5, "close": 103.8, "amount": 5e8, "change_pct": 0.4}
        for i in range(1, 7)
    ]
    d_ok = evaluate_watch_line_drift(bars_ok, watch, drawn_at="2026-12-16")
    assert d_ok["needs_redraw"] is False

    bars_brk = bars_ok + [{"date": "2026-12-17", "open": 104.0, "high": 107.8, "low": 103.8, "close": 107.2, "amount": 1.2e9, "change_pct": 3.3}]
    d_brk = evaluate_watch_line_drift(bars_brk, watch, drawn_at="2026-12-16")
    assert d_brk["needs_redraw"] is True
    assert any("已突破" in t for t in d_brk["triggers"])

    # Missing 5m returns 未获取 without fabrication
    m5_empty = analyze_5m_structure([])
    assert m5_empty["available"] is False and m5_empty["status"] == "未获取"
    rh = build_operation_rehearsal("600941", "中国移动", watch, m5_empty)
    assert rh["has_5m_evidence"] is False


def test_preopen_15m_triage_keeps_good_drops_unfit_and_marks_missing(tmp_path: Path):
    res = start_screening_run(
        strategy_id="limit-up-tight",
        version="v1.0",
        source_mode="demo",
        trade_date="2026-12-18",
        data_dir=tmp_path,
    )
    run_id = res["run_id"]

    # Mock 09:20 auction quotes:
    # 002261: +2.1% healthy -> kept
    # 603019: -4.2% gap down -> dropped
    # 002460: +9.1% over-gapped one-word -> dropped
    # 000977: missing quote -> unverified
    def fake_quotes(symbols):
        return {
            "002261": {"ok": True, "symbol": "002261", "name": "拓维信息", "prev_close": 24.08, "open_price": 24.59, "latest_price": 24.59, "open_pct": 2.12, "source": "mock"},
            "603019": {"ok": True, "symbol": "603019", "name": "中科曙光", "prev_close": 63.37, "open_price": 60.71, "latest_price": 60.71, "open_pct": -4.20, "source": "mock"},
            "002460": {"ok": True, "symbol": "002460", "name": "赣锋锂业", "prev_close": 38.00, "open_price": 41.46, "latest_price": 41.46, "open_pct": 9.11, "source": "mock"},
        }

    tri = run_preopen_triage_for_run(run_id=run_id, quote_fetcher=fake_quotes, data_dir=tmp_path)
    assert tri["ok"] is True
    assert tri["kept_count"] == 1 and tri["kept"][0]["symbol"] == "002261"
    assert tri["dropped_count"] == 2
    assert {d["symbol"] for d in tri["dropped"]} == {"603019", "002460"}
    assert tri["unverified_count"] == 1 and tri["unverified"][0]["symbol"] == "000977"

    # Verify persisted cleanly onto run_id with absolute battle_card numbers
    loaded = get_run_readonly(run_id, data_dir=tmp_path)["run"]
    by_sym = {c["symbol"]: c for c in loaded["candidates"]}
    assert by_sym["002261"]["triage"]["triage_code"] == "kept"
    assert by_sym["002261"]["battle_card"]["target_15m_amount_yi"] is not None
    assert by_sym["603019"]["triage"]["triage_code"] == "dropped"


def test_continuous_return_analysis_from_screenshots_without_fabrication():
    from core.pnl_log import build_continuous_return_analysis

    # Records stored newest-first; includes one record with missing return_pct (must stay missing, never 0)
    records = [
        {"id": "p4", "period": "2026-12-21", "return_pct": "+3.00%", "win_loss_ratio": "2.40", "note": "主线打板"},
        {"id": "p3", "period": "2026-12-18", "return_pct": None, "win_loss_ratio": None, "note": "截图未显示收益率"},
        {"id": "p2", "period": "2026-12-17", "return_pct": "-2.00%", "win_loss_ratio": "1.20", "note": "回撤控制"},
        {"id": "p1", "period": "2026-12-16", "return_pct": "+4.00%", "win_loss_ratio": "2.00", "note": "首板突破"},
    ]
    an = build_continuous_return_analysis(records)
    assert an["ok"] is True
    assert an["total_records"] == 4
    assert an["valid_return_count"] == 3
    assert an["missing_return_count"] == 1
    # Compound: 1.04 * 0.98 * 1.03 = 1.049776 -> +4.98%
    assert an["cum_return_pct"] == 4.98
    assert an["max_drawdown_pct"] == -2.0
    assert an["win_rate_pct"] == 66.7
    assert an["streak"] == {"type": "连盈", "length": 1}
    assert an["avg_win_loss_ratio"] == 1.87
    # Missing entry remains missing=True, return_pct=None
    p3 = next(x for x in an["series"] if x["id"] == "p3")
    assert p3["missing"] is True and p3["return_pct"] is None


