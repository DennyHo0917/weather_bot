# pm-path-arb

基于 Polymarket 官方接口的温度市场交易项目，当前处于重构中。

## 当前范围

- 保留官方接口：
  - Gamma 市场发现
  - CLOB 下单、撤单、查单、查成交、allowance
  - Data API 持仓/活动/组合对账
  - Relayer `redeemPositions` / `mergePositions`

## 重构状态

- 新系统目标：
  - 多模型温度分布
  - EV 驱动定价
  - maker-only 进入和退出
  - replay / backtest / paper / live 统一核心逻辑
- 新实现位置：
  - `src/pm_path_arb/temperature/`
- 旧实现位置：
  - `src/pm_path_arb/weather/`
  - `src/pm_path_arb/app/legacy_weather_*`

旧天气策略仍然保留，仅用于参考、对照和迁移期间兼容运行。

## 运行入口

- `scripts/run_live.py`
  - 兼容入口
  - 当前仍可执行官方接口动作和 legacy weather 动作
- `scripts/run_live_daemon.py`
  - 兼容入口
  - 当前仍启动 legacy weather daemon

新温度引擎接管前，不应把上述脚本视为 rewrite 的正式运行入口。

## 主要配置

- `.env`
  - legacy weather 配置继续存在，仅供兼容
  - 新温度策略配置使用 `POLYMARKET_TEMPERATURE_*`
- `configs/app.yaml`
  - 可选静态默认值，不再是用户必须修改的运行配置

## 参考文档

- rewrite 约束和设计见 `docs/`
- 推荐从 `docs/README.md` 开始
