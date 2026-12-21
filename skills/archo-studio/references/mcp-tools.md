# Archo Studio MCP Tools Reference

Server entrypoint: `python engine/mcp_server.py` (JSON-RPC 2.0 over stdio, protocol `2024-11-05`).

MCP 与 CLI (`engine/archo.py run ...`) 共用 `engine/core/run_service.py` 同一条单次运行流水线；所有策略规则仅从 `skills/strategies/<id>/<version>.yaml` 与 `SKILL.md` 读取。

## Tools (6)
1. `studio_context(strategy_id?, version?, include_playbook=true)` — 纯只读读取版本化策略配置（YAML）、判断说明书（SKILL.md）与最近运行索引。
2. `run_screen(strategy_id?, version?, source_mode?, trade_date?, import_file?, import_text?, idempotency_key?, auto_finalize?)` — 发起单次筛选运行（问财一筛 → 程序数值门禁二筛 → 按 `run_id` 原子保存）。`source_mode` 仅允许 `iwencai_live`（问财直读）、`iwencai_import`（问财导入）、`demo`（演示），绝不切东方财富或回填旧数据。
3. `get_run_candidates(run_id, symbol?, tail_bars=10, include_playbook=true)` — 纯只读获取该次运行的候选精简 K 线、关键位、问财原始证据与策略 SKILL.md，供 Agent 做形态判断。
4. `submit_stage2_judgments(run_id, judgments, finalize=true)` — 提交 Agent 的二筛判断（`入选` / `排除` / `待核实`、短理由、证据引用），原子写入 `run_id`。缺 K 线数据强制标为 `待核实`；旧任务晚完成不会覆盖新任务指针。
5. `get_run_result(run_id?)` — 纯只读查询指定 `run_id`（留空取最新）的进度、重点名单、证据与状态。
6. `list_runs(limit=20)` — 纯只读列出本地已保存的运行列表。

## Resources (2, Pure Read-Only)
- `archo://runs/latest`
- `archo://runs`
