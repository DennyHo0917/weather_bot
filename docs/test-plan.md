# Test Plan

## Principle

The rewrite is not complete when code compiles. It is complete only when the same pricing and risk logic behaves consistently across unit tests, replay tests, paper trading, and live mode.

See also:

- `runtime-modes.md`
- `replay-dataset-spec.md`

## Test Layers

## 1. Unit Tests

Target:

- forecast normalization
- probability distribution construction
- alpha feature extraction
- solar/daylight feature extraction
- residual correction output validation
- uncertainty adjustment validation
- opportunity scoring determinism
- bucket mapping
- EV calculations
- fixed-cap risk checks
- maker repricing logic
- exit logic

## 2. Adapter Contract Tests

Target:

- Polymarket Gamma parsing
- CLOB order book parsing
- Data API parsing
- forecast provider response normalization
- alpha model artifact loading and schema compatibility
- manifest/runtime threshold precedence

These tests verify payload contracts independently from strategy logic.

## 3. Replay Tests

Target:

- deterministic re-simulation from recorded forecast and market snapshots
- baseline-vs-alpha distribution comparison
- alpha fallback reproducibility
- alpha status precedence reproducibility
- strategy decision reproducibility
- entry/reprice/exit behavior over time

## 4. Backtests

Target:

- historical strategy evaluation over multiple cities and dates
- PnL decomposition
- fill-rate assumptions
- sensitivity analysis on `t1`, thresholds, and risk caps
- baseline-vs-alpha ranking delta
- confidence-score calibration
- residual-model ablation

## 5. Paper Trading

Target:

- real-time market discovery
- live forecast ingestion
- alpha feature coverage under real provider payloads
- alpha baseline fallback under missing model artifacts
- decision generation without capital risk
- runtime observability and stability

## 6. Live Readiness Checks

Must pass before production:

- no stale data alerts
- no parser drift
- deterministic decision logging
- alpha artifact version check
- alpha status decision-table check
- alpha fallback safety check
- baseline-only fallback parity on demand
- kill switch validation
- settlement flow validation
- portfolio reconciliation validation

## Required Fixtures

- recorded order book snapshots
- recorded forecast payloads from each provider
- recorded market resolution outcomes
- synthetic edge/no-edge scenarios
- synthetic high-disagreement / low-feature-coverage scenarios
- baseline-only and alpha-enabled paired replay datasets

## Success Criteria

- same inputs must produce the same pricing outputs;
- same inputs must produce the same alpha features, corrections, and scores;
- replay mode and live mode must share pricing/risk code paths;
- alpha-disabled mode must reproduce baseline behavior exactly;
- paper mode must be operational before any live cutover.
- replay datasets must satisfy the contract in `replay-dataset-spec.md`.
