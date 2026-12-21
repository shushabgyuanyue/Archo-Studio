---
version: "2.1.0"
name: archo-review
description: 收盘判卷、3核心短线策略横比与3档预设微调体检。
---

# Skill：收盘判卷、策略赛马与预设体检（archo-review）

## 流程与工具调用
1. **自动判卷归档**：调用 `rehearsal_settle()`，用真实日K自动给未结算预演单算出 T+1 冲高溢价、T+3 收益与是否触及止损，写入紧凑归档。
2. **看当下哪个策略更好**：调用 `backtest_compare_core()`，横向对比 3 个核心短线策略（T+1 溢价 / T+3 胜率 / 盈亏比 / 止损率），结合当前短线情绪给出推荐策略。
3. **体检当前策略 & 预设微调**：调用 `backtest_compare_presets()`，对比 `strict(严控) / balanced(默认) / loose(放宽)` 三档预设表现；若需要切换策略或微调档位，调用 `studio_set_state(...)` 一键生效。
