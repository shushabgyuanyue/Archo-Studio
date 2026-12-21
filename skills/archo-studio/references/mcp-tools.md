# Archo Studio MCP Tools Reference

Server entrypoint: `python3 engine/mcp_server.py` (JSON-RPC 2.0 over stdio, protocol `2024-11-05`).

## Tools (8)
1. `studio_context(strategy_id?, include_playbook=true)` — Bootstrap active `market_mood`, `active_strategy`, `active_preset`, <=3 core strategy summaries, and `strategies/<id>/strategy.md`.
2. `studio_set_state(market_mood?, active_strategy?, active_preset?, note?)` — Update `config/studio_state.yaml`.
3. `market_screen(query, limit=12)` — Free natural-language A-share screening (Eastmoney smart-tag primary, iwencai fallback).
4. `market_get_kline_bundle(symbol, strategy_id?, tail_bars=8)` — Key technical levels + compact recent bars for Stage-2 chart judgment.
5. `rehearsal_save(symbol, name, trigger_cond, entry_zone, stop_loss, target_1, thesis, target_2?, strategy_id?, preset?, date?)` — Save a compact Rehearsal Proposal to `data/archive/rehearsals/rehearsals.json`.
6. `rehearsal_settle()` — Auto-grade pending/tracking Rehearsal Proposals against real daily K-lines (T+1 high premium, T+3 return, stop-loss check).
7. `backtest_compare_core(sample_limit=2)` — Side-by-side short-term comparison of the <=3 core Strategy Projects.
8. `backtest_compare_presets(strategy_id?, sample_limit=2)` — Compare `strict` / `balanced` / `loose` presets for a core Strategy Project.

## Resources (3)
- `archo://state`
- `archo://archive/core-summary`
- `archo://rehearsals`
