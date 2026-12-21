---
name: archo-studio
description: "Archo Studio 策略辅助与复盘工作台总控 Skill。用于按策略 Skill 调用同花顺问财完成一筛与二筛、同步盘前预演计划、回放早盘强相关提醒、执行策略 A/B 回溯对比、记录盈亏截图与自然语言操作日志。严禁用于自动下单或通用投研终端。"
metadata:
  version: 1.0.0
---

# Archo Studio 总控协议

> **职责边界**：
> - **用户**：选择策略、在 Agent 桌面语音/文字下达任务与讨论、看 Studio 面板并自主决定交易下单、手动上传盈亏截图。
> - **Agent**：读取策略 Skill，调用 `engine/archo.py` 执行只读筛选与二筛分析、解释入选/排除/缺数据依据、同步盘前计划与操作日志。
> - **Studio**：展示名单、K 线与关键价位标注、预演情景分支、盘中提醒时间线、策略 A/B 回放与盈亏日志。

## 核心命令速查（全部返回标准 JSON）

所有命令通过 `C:\Users\linqz\AppData\Local\Python\bin\python.exe -X utf8 "d:\Archo Studio\engine\archo.py" <子命令>` 执行：

1. **一次任务拿到重点标的（一筛同花顺 + 二筛形态）**
   - **主路径（DOM/XHR 导出脚本，不走视觉截图、不依赖受限 Excel 导出按钮）**：
     - 首次需登录：`ths-export --login`（弹出可见浏览器由用户正常登录一次，会话保存在本地 `data/browser_profile/iwencai`）；
     - 一键导出并衔接二筛：`ths-export --strategy limit-up-tight --version v1.0 --run-stage2`（也支持 `--cdp-url http://127.0.0.1:9222` 复用已登录浏览器）；
     - **故障自愈规则**：若返回 `status: "dom_parse_failed"`，Agent 读取返回的 `diagnostics`（表头、选择器、页面片段）直接修复 `engine/scripts/ths_iwencai_export.py` 后重试；若返回 `needs_login` 或 `captcha_gate`，交由用户在浏览器登录/验证，严禁绕过。
   - **备选路径**：`--source clipboard`（复制后剪贴板直读）、`--source file --file <csv>`、`--source replay --date 2026-12-18`。
   - 后台严格保留 `stage1_candidates`、`stage2_focus`、`stage2_excluded`、`stage2_unverified`，用户只看一份重点名单，需要时可展开核查原候选与排除理由。

2. **开盘前 15 分钟列表分析（09:15–09:30，不合适的直接挂掉）**
   - MCP：`run_preopen_triage(run_id?)` / CLI：`run triage [--run-id <id>]`
   - 自动拉取双公开只读竞价/开盘快照（主源腾讯批量接口 + 备源东财个股快照），低开破防守位、低开 `< -3%` 或过度一致高开 `>= +8.5%` 直接判「直接挂掉」淘汰；保留标的同步生成绝对数字作战卡（突破预警价、破位预警价、前 15 分钟达标成交额）供设入同花顺预警。

3. **盘中 3 秒快查（语音/随手问某只异动票能不能做）**
   - 当用户盘中问「某只票为什么突然拉、能不能做」时，Agent 同步执行两步并在 3 句话内给结论：
     1. 查最新公开电报/资讯（明确说明是硬催化、旧闻还是无明确消息）；
     2. 调 `search_run_candidate` / `get_run_candidates` 核对日线压力位、阶段涨幅与不做条件，盈亏比不足时直接提醒按规则放弃。

4. **语音讨论与盘前预演（不误改策略原版）**
   - 移除重点：`plan remove --symbol 002460 --reason "上方套牢盘偏重"`
   - 修改情景分支：`plan branch --trigger "早盘高开后冲高回落跌破均价线" --check "核对分时量能是否持续放大且封单比转弱" --no-action "回落跌破前一日收盘价且10分钟内无法收回均价线则放弃"`
   - 仅当用户明确说「以后都沿用这条规则」时，才执行 `strategy fork --strategy limit-up-tight --from v1.0 --to v1.2 ...` 保存新版，原版永久保留。

3. **盘中早盘回放与强相关提醒**
   - `replay --date 2026-12-18 --time 09:42:00 --strategy limit-up-tight --version v1.0`
   - 只推送足以改变策略判断的事件，同事件去重；每条必须写清「发生了什么、影响哪条规则、数据来源与时间」；数据过期或缺失时标明 `延迟` 或 `未获取`。

4. **策略 A/B 回溯与单规则推演**
   - `compare --date 2026-12-18 --time 09:42:00 --strategy limit-up-tight --version-a v1.0 --version-b v1.1`
   - `whatif --date 2026-12-18 --strategy limit-up-tight --version v1.0 --param max_tight_amplitude_pct=12.0`
   - 缺历史分钟/逐笔数据时标记 `不可验证`，绝不拿事后数据补。

7. **一张账户截图开始复盘与连续收益分析**
   - 当用户发送账户/收益截图时，Agent **只读取截图中明确可见的日期区间、收益率和盈亏比（缺项必须留空，严禁推算）**，调用 MCP `record_review_screenshot`（或 CLI `pnl record`）落盘，并立刻基于返回的 `continuous_analysis`（累计收益、胜率、连盈/连亏、最大回撤）与用户开展简短复盘，结论同步记入自然语言操作日志。
   - 查询连续收益分析：MCP `get_continuous_return_analysis` / CLI `pnl analysis`。

## 强约束（防编造与安全红线）
- 不预测明日走势，预演只写「触发 → 核对 → 不做条件」情景分支。
- 未获取到行情、图形或同花顺筛选结果时明确说明，不补猜测、不用旧数据冒充当天结果。
- 已有持仓按原入场策略复核，不因盈亏结果自动更改持有逻辑，也不因切换新策略自动覆盖旧持仓规则。
- 严禁生成或调用任何自动下单代码。
