# Migration Plan

## Decision

Rewrite inside the current repository.

## Preconditions

- The workspace must be put under proper git version control before major code migration proceeds.
- Existing Polymarket adapter behavior must be treated as reusable infrastructure, not rewrite targets unless defects are found.

## Legacy Freeze

The following legacy areas are frozen except for bugfixes required to keep the current system inspectable:

- `src/pm_path_arb/weather/*`
- existing temperature daemon behavior built around the legacy weather service

## New Build Path

The rewrite will be implemented in parallel under:

- `src/pm_path_arb/temperature/`

## Migration Stages

1. Documentation baseline
2. New domain models and interfaces
3. Forecast provider adapters and ensemble logic
4. Fair value and EV engine
5. Risk engine
6. Maker execution engine
7. Replay and backtest support
8. Paper trading end-to-end validation
9. Live cutover
10. Legacy code retirement

## Parallel Run Strategy

- Keep old and new implementations separate.
- Run the new system in replay and paper mode before any live use.
- Compare decisions and operational metrics before cutover.
- Cut over entry points only after the new system is validated.

## Cutover Criteria

- replay tests stable
- backtest outputs reproducible
- paper trading stable across multiple days
- portfolio reconciliation stable
- no unresolved `TBD` items that affect trading safety

