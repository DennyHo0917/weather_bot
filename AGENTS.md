# AGENTS.md

本文件给进入本仓库工作的 AI agent 提供最小且可靠的执行约束。

## 项目定位

- 项目名：`pm-path-arb`
- 语言：Python `>=3.11`
- 主目标：Polymarket 温度市场自动交易
- 当前主路径：`src/pm_path_arb/temperature/`
- 旧实现：`src/pm_path_arb/weather/` 和部分 `legacy_weather_*` 入口保留为冻结参考，不应默认继续扩展

## 权威来源

当文档、注释、历史设计和代码不一致时，按下面优先级理解项目：

1. 当前代码行为
2. `docs/README.md` 列出的 runtime contract 文档
3. `README.md`
4. 其他 research / architecture / migration 文档

当前 runtime contract 文档：

- `docs/product-scope.md`
- `docs/strategy-spec.md`
- `docs/execution-policy.md`
- `docs/risk-policy.md`
- `docs/config-contract.md`
- `docs/runtime-modes.md`
- `docs/profit-engine.md`

## 目录约定

- 主代码：`src/pm_path_arb/temperature/`
- 旧参考实现：`src/pm_path_arb/weather/`
- 运行脚本：`scripts/`
- 测试：`tests/`
- 配置与环境变量契约：`docs/config-contract.md`

## 主要运行入口

优先使用温度引擎相关脚本：

- `scripts/run_temperature_paper.py`
- `scripts/run_temperature_paper_daemon.py`
- `scripts/run_temperature_live.py`
- `scripts/run_temperature_live_daemon.py`
- `scripts/run_temperature_tuning.py`

除非任务明确要求，不要把旧 `run_live*.py` 或 legacy weather 入口当成主实现继续改。

## 配置约束

- 新温度策略统一使用 `POLYMARKET_TEMPERATURE_*` 环境变量
- `.env` 可能包含真实密钥或交易配置；读取时要克制，修改前先确认影响范围
- 不要在提交、日志、文档或测试输出中泄露密钥、私有 URL、token、钱包信息

## 开发约束

- 始终使用中文与用户对话，除非用户明确要求使用其他语言
- 除非用户明确要求重构，否则默认采取最小化修复，不做顺手重构或扩散改动
- 每次完成一个改动、功能修复之后主动提交代码
- 默认只改和当前任务直接相关的文件
- 若无明确要求，不要重构大范围目录，不要顺手迁移 legacy 代码
- 若无明确要求，不要直接修改代码，若需要修改代码，需要征求用户允许之后再做
- 完成代码或配置修改后，不要主动重启 live / paper daemon 或其他运行脚本；除非用户明确要求重启，只说明改动已完成以及是否需要用户自行重启生效
- 执行任务应该小步迭代，一次完成一步。完成整体任务后，需对修改做一次review检查是否引入新的bug或者影响到现有逻辑
- 若任务涉及策略逻辑，优先检查：
  - `docs/strategy-spec.md`
  - `docs/execution-policy.md`
  - `docs/risk-policy.md`
- 若任务涉及配置、开关、环境变量，优先同步检查：
  - `docs/config-contract.md`
  - `.env.example`

## 测试与校验

常用命令：

```bash
pytest
pytest tests/temperature
ruff check .
```

如果改动只影响温度主路径，优先补或运行对应的 `tests/temperature/*`。

## 实施偏好

- 优先做小而明确的改动，避免在交易逻辑里引入隐式行为变化
- 明确区分 paper / live / tuning 场景，不要把 live 假设带入 paper
- 涉及 runtime 行为时，注意当前真实约束：
  - discovery 是 global-scan first
  - 仅处理事件本地时区的当日市场
  - scheduler 当前只真正提交风险批准后的 `buy_no` 入场 intent
  - reconciliation 以交易所观察结果为准，不因 mismatch 自动暂停

## 给后续 agent 的要求

- 回答或修改前先确认任务是否落在 `temperature/` 主路径
- 若发现需求依赖旧 `weather/` 实现，先说明这是冻结参考，再决定是否复用
- 对外说明项目行为时，避免引用过时设计文档作为当前事实
