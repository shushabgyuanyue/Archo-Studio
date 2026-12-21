# Archo Studio

参照阿秋 Studio 的 **Agent-First（本地确定性 CLI 内核 + 策略 Skill + 极简本地 Web 工作台）** 架构搭建的策略辅助与复盘工作台。

- **定位**：把已有策略从筛选、预演带到实盘辅助，再用历史回放检验何时该继续用、何时该换。
- **业务全貌与「小而美」设计原则**：详见 [docs/BUSINESS.md](docs/BUSINESS.md)。
- **边界**：不做通用投研或行情终端，不接券商交易权限，不替用户下单；Agent 桌面是任务与语音入口，Studio 是观察、预演、盘中提醒和复盘面板。
- **选股能力**：一筛直接复用**同花顺问财（iWenCai）自然语言选股**及同花顺导出列表（只读），二筛由 Archo 确定性引擎按策略 Skill 完成形态核查、关键价位划线与证据解释。

## 快速启动

```powershell
$PY = "C:\Users\linqz\AppData\Local\Python\bin\python.exe"

# 1. 环境与同花顺只读接入自检
& $PY "d:\Archo Studio\engine\archo.py" doctor

# 2. 用短线打板策略跑一筛（同花顺问财自然语言）+ 二筛（形态与关键位）
& $PY "d:\Archo Studio\engine\archo.py" screen --strategy limit-up-tight --version v1.0 --source iwencai

# 3. 若处于非交易时段或离线调试，可用历史回放包跑通完整链路
& $PY "d:\Archo Studio\engine\archo.py" screen --strategy limit-up-tight --version v1.0 --source replay --date 2026-12-18

# 4. 启动本地 Web 工作台（默认 http://127.0.0.1:8788）
& $PY "d:\Archo Studio\engine\archo.py" ui
```

也可直接双击 `启动ArchoStudio工作台.bat`。

## 目录结构

```text
d:\Archo Studio\
├── AGENTS.md                       # AI Agent 总控入口
├── config\studio.yaml              # 全局配置（端口、同花顺接入、默认策略）
├── skills\
│   ├── archo-studio\SKILL.md       # Archo Studio 总控 Skill
│   └── strategies\                 # 模块化策略 Skill（带版本号）
│       ├── limit-up-tight\         # 短线打板：近月涨停 + 缩量收窄（v1.0 / v1.1）
│       └── limit-up-pullback\      # 备选策略：首板分歧反包（v1.0）
├── data\                           # 会话、历史回放包、盈亏截图与自然语言日志
└── engine\
    ├── archo.py                    # 统一 JSON 协议 CLI 内核
    ├── core\                       # 同花顺筛选、策略二筛、回放对比、盈亏日志引擎
    └── studio_ui\                  # 本地 Web 工作台（工作台 / 策略回放 / 盈亏日志）
```
