# Ops Runbook

## Runtime Modes

- `backtest`
- `replay`
- `paper`
- `live`

See also:

- `runtime-modes.md`
- `config-contract.md`
- `observability-spec.md`

## Operational Requirements

- all credentials remain in `.env` or dedicated credential files;
- live trading must require explicit enablement;
- global kill switch must remain available;
- logs must be structured enough to reconstruct every trade decision.

## Required Observability

- forecast freshness by provider
- provider disagreement score
- discovered market count
- candidate count
- submitted maker order count
- cancel / reprice count
- fill count
- exit count
- reserved collateral
- realized and unrealized PnL
- stale-data and risk-policy violations

## Daily Workflow

1. Load configured cities from `.env`.
2. Discover eligible same-day temperature markets.
3. Pull and normalize multi-model forecast data.
4. Build distributions and fair values.
5. Generate candidates and apply risk policy.
6. Submit passive quotes.
7. Reevaluate positions and open orders every `t1`.
8. Exit weakened positions passively when required.
9. Reconcile portfolio and settlement state.

## Incident Handling

Immediately disable trading when:

- forecast providers drift or fail in a correlated way,
- market payload parsing changes unexpectedly,
- order ownership or reconciliation mismatches become unexplained,
- repricing behavior risks crossing the spread,
- portfolio exposure exceeds configured fixed caps.

## Open Operational Items

- exact alerting channel
- metrics export target
- deployment model
- retention policy for decision logs and replay snapshots
