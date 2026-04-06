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

- `scripts/run_temperature_paper.py`
  - 新温度引擎的一次性 paper 入口
  - 会执行：全市场温度事件扫描 -> 城市推断/解析 -> forecast 拉取 -> 全局 top-K bucket 预选 -> `t1` 纸面 session
- `scripts/run_temperature_paper_daemon.py`
  - 新温度引擎的持续 paper 入口
  - 轮询周期当前默认跟 `POLYMARKET_TEMPERATURE_T1_SECONDS` 对齐
- `scripts/run_temperature_live.py`
  - 新温度引擎的一次性 live 入口
  - 会执行：全市场温度事件扫描 -> 城市推断/解析 -> forecast 拉取 -> 全局 top-K bucket 预选 -> 实际 maker 下单/撤单/改价
- `scripts/run_temperature_live_daemon.py`
  - 新温度引擎的持续 live 入口
  - 当前轮询周期默认仍跟 `POLYMARKET_TEMPERATURE_T1_SECONDS` 对齐
- `scripts/manage_temperature_live_tmux.sh`
  - 温度 live daemon 的 tmux 管理入口：`start|stop|restart|status|attach`
  - `start` 会在 tmux pane 的交互 shell 中直接运行 `scripts/run_temperature_live_daemon.py`
  - 在 tmux 内按 `Ctrl+C` 停止 daemon 后，会回到 shell 提示符，仍可继续输入命令
- `scripts/run_temperature_tuning.py`
  - replay / backtest 调参与校准表建议入口
  - 会读取 `POLYMARKET_TEMPERATURE_REPLAY_DATASET_DIR` 下的数据集并输出排序后的参数评估
- `scripts/run_live.py`
  - 兼容入口
  - 当前仍可执行官方接口动作和 legacy weather 动作
- `scripts/run_live_daemon.py`
  - 兼容入口
  - 当前仍启动 legacy weather daemon

新温度引擎的正式 paper 入口已经是上面的 `run_temperature_paper*.py`。
legacy 脚本仍然保留，但不应再把它们视为 rewrite 主路径。

## Live 接线状态

- 新温度执行层已经有真实 CLOB 下单适配：
  - `src/pm_path_arb/temperature/execution/live.py`
- 当前已实现：
  - maker-only `CREATE`
  - `CANCEL`
  - `REPLACE`
  - passive `EXIT` 挂单提交
  - live fill reconciliation 与 live portfolio 对账闭环
  - live daemon 内的 settlement / redeem watcher
  - settlement/redeem 对温度持仓 `resolution_state` / `position state` 的回写
  - 新温度 one-shot live runtime：
    - `src/pm_path_arb/app/temperature_live_stack.py`
    - `src/pm_path_arb/app/temperature_live_manual.py`
    - `scripts/run_temperature_live.py`
  - 新温度 live daemon：
    - `src/pm_path_arb/app/temperature_live_daemon.py`
    - `scripts/run_temperature_live_daemon.py`
- 当前还未完成：
  - 温度专用的手动 redeem / merge CLI

## 主要配置

- `.env`
  - legacy weather 配置继续存在，仅供兼容
  - 新温度策略配置使用 `POLYMARKET_TEMPERATURE_*`
  - 运行新温度 paper 入口时，至少需要：
    - `POLYMARKET_TEMPERATURE_FORECAST_PROVIDERS`
    - `POLYMARKET_TEMPERATURE_T1_SECONDS`
    - `POLYMARKET_TEMPERATURE_SESSION_STEP_COUNT`
    - `POLYMARKET_TEMPERATURE_GLOBAL_TOP_K_BUCKETS`
  - `POLYMARKET_TEMPERATURE_TARGET_CITIES`
    - 现在是可选兼容过滤器，不再驱动主 discovery universe
    - 留空时，主路径会直接扫描全部活跃温度市场
  - 如果启用扩展 forecast source 或校准：
    - `POLYMARKET_TOMORROW_API_KEY`
    - `POLYMARKET_OPENWEATHER_API_KEY`
    - `POLYMARKET_ACCUWEATHER_API_KEY`
    - `POLYMARKET_NOAA_CDO_API_TOKEN`
    - `POLYMARKET_TEMPERATURE_CALIBRATION_TABLE_JSON`
- `configs/app.yaml`
  - 可选静态默认值，不再是用户必须修改的运行配置

## 参考文档

- rewrite 约束和设计见 `docs/`
- 推荐从 `docs/README.md` 开始
