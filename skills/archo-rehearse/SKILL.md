---
version: "2.1.0"
name: archo-rehearse
description: 盘前/盘中动态执行操作预演：读运行态与策略说明书 -> 初筛 -> 二筛看图研判 -> 生成操作预演单（不做实盘）。
---

# Skill：动态执行操作预演（archo-rehearse）

## 流程与工具调用
1. **一次加载上下文**：调用 `studio_context()`，同时拿到当前短线情绪、激活策略、预设档位与该策略的 `strategy.md` 说明书。
2. **动态初筛**：按说明书中的一筛问句（结合当前预设档位）调用 `market_screen(query=...)` 获取候选池。
3. **二筛看图研判**：对候选前列标的调用 `market_get_kline_bundle(symbol=...)`，结合关键位（前高强压、箱体上沿、支撑共振带、量比）与近 8 日精简量价，按 `strategy.md` 的正反例标准由 Agent 做出取舍。
4. **写入操作预演单**：对入选标的调用 `rehearsal_save(...)`，写清触发条件、计划介入区、防守止损位、T+1~T+3 目标位与 1 句核心逻辑；Studio 界面实时呈现，不执行任何实盘下单。
