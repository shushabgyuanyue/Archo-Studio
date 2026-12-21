---
name: limit-up-pullback
display_name: "短线备选 · 首板分歧反包"
active_version: "v1.0"
---

# 策略 Skill：短线备选 · 首板分歧反包（limit-up-pullback）

用于展示多策略并存与窗口复查切换：
- 一筛同花顺自然语言：`昨日首板涨停，今日高开低走或阴线分歧，非ST，非北交所，今日成交额大于4亿元`
- 二筛重点看次日弱转强高开承接，不与 `limit-up-tight` 混成一个总分。
