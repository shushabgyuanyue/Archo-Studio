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
   - **推荐链路（Agent 网页直操，不依赖受限导出按钮）**：
     1. 用真实浏览器打开 `https://www.iwencai.com`（若遇登录或人机验证交由用户在浏览器中完成，绝不绕过）；
     2. 输入当前策略 YAML 中 `stage1_ths.query` 的自然语言问句；
     3. 直接读取首屏已展示的可见标的列表（代码与简称），调用 `screen --strategy limit-up-tight --version v1.0 --source symbols --symbols "002261 拓维信息,603019 中科曙光,..."` 自动拉取日线并跑完二筛与画线；
   - **剪贴板一键解析**：用户在同花顺网页/客户端 `Ctrl+C` 复制选股结果后，直接执行 `screen --strategy limit-up-tight --version v1.0 --source clipboard`；
   - **其他模式**：`--source file --file <同花顺导出.csv>`（本地导出文件）或 `--source replay --date 2026-12-18`（历史交易日回放）。
   - 后台严格保留 `stage1_candidates`、`stage2_focus`、`stage2_excluded`、`stage2_unverified`，用户只看一份重点名单，需要时可展开核查原候选与排除理由。

2. **语音讨论与盘前预演（不误改策略原版）**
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

5. **盈亏记录与自然语言操作日志**
   - `pnl record --return-pct "+4.82%" --win-loss-ratio "2.15" --period "2026-12-14 ~ 2026-12-18"`（缺项留空，严禁推算）
   - `log add --text "早盘看 300750 冲高超 7%，但核对封单与换手未达标，按不做条件放弃追高。"`

## 强约束（防编造与安全红线）
- 不预测明日走势，预演只写「触发 → 核对 → 不做条件」情景分支。
- 未获取到行情、图形或同花顺筛选结果时明确说明，不补猜测、不用旧数据冒充当天结果。
- 已有持仓按原入场策略复核，不因盈亏结果自动更改持有逻辑，也不因切换新策略自动覆盖旧持仓规则。
- 严禁生成或调用任何自动下单代码。
