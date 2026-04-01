# Runtime Modes

## Principle

The system supports four runtime modes. The mode changes data sources and execution sinks, but it must not change pricing logic, risk logic, or state machine semantics.

## Mode Matrix

### `backtest`

Purpose:

- evaluate historical performance over many dates and cities.

Inputs:

- recorded or reconstructed historical forecasts,
- historical market books,
- official outcomes.

Execution sink:

- simulator only.

Required behavior:

- deterministic pricing,
- configurable fill assumptions,
- aggregate reporting.

### `replay`

Purpose:

- reproduce one prior live or paper run exactly.

Inputs:

- recorded normalized snapshots and journals from a previous run.

Execution sink:

- simulator only.

Required behavior:

- same inputs produce same decisions,
- decision trace can be diffed against the original run.

### `paper`

Purpose:

- run live discovery, live forecasts, and live pricing without risking capital.

Inputs:

- live market data,
- live forecast data.

Execution sink:

- simulated order and fill layer.

Required behavior:

- every action logged exactly as if it were live,
- same execution policy as live,
- no credential side effects beyond reads.

### `live`

Purpose:

- submit real passive orders and manage real inventory.

Inputs:

- live market data,
- live forecast data,
- live portfolio and fill data.

Execution sink:

- authenticated Polymarket trading adapter.

Required behavior:

- explicit operator enablement,
- active kill switch,
- full reconciliation and observability.

## Shared Invariants

- `forecast -> pricing -> risk -> execution policy` must be identical across all modes.
- when alpha is enabled, `forecast -> alpha feature extraction -> alpha correction -> pricing -> risk -> execution policy` must also be identical across all modes.
- State transitions must be identical across all modes.
- Replay must be able to ingest live-produced decision logs and snapshots without adapter-specific hacks.

## Allowed Differences By Mode

The following may vary by mode:

- adapter implementation,
- fill simulator assumptions,
- data source latency,
- persistence destination.
- whether alpha artifacts are promoted for that mode, as long as baseline-only fallback is always available.

The following may not vary by mode:

- fair value formula,
- entry and exit rules,
- risk caps,
- state transition rules,
- decision log schema.

## Mode Entry Requirements

- `backtest`
  - historical dataset exists.
- `replay`
  - recorded snapshot bundle exists.
- `paper`
  - live data adapters healthy.
- `live`
  - credentials valid, kill switch clear, reconciliation clean, provider quorum healthy.
