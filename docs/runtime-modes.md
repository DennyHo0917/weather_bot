# Runtime Modes

## Shared Behavior

All modes use the same core temperature pipeline:

- market discovery,
- forecast normalization,
- pricing,
- risk evaluation,
- intent planning,
- inventory maintenance.

## Modes

- `backtest`
  - runs on historical inputs.
- `replay`
  - runs on recorded runtime artifacts.
- `paper`
  - uses live market / forecast inputs with simulated execution.
- `live`
  - uses live market / forecast inputs with venue-backed execution and reconciliation.

## Live Expectations

Live mode requires:

- valid credentials,
- kill switch clear,
- provider stack healthy enough to build snapshots,
- execution and reconciliation adapters available.

Reconciliation does not have to be perfectly clean before the loop continues. The current runtime records mismatches and refreshes local state from observed venue data.
