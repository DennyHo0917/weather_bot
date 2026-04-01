# Architecture

## Repository Decision

The rewrite stays in the current repository.

Reason:

- existing Polymarket adapters, wallet handling, auth, parsing, logging, and settlement integration are already useful;
- the existing temperature strategy code should not be incrementally patched into the new design;
- the old implementation remains available for reference while the new implementation is built in parallel.

## New Implementation Location

The new system should live under:

- `src/pm_path_arb/temperature/`

The old implementation under `src/pm_path_arb/weather/` is frozen and treated as legacy.

## Planned Module Layout

- `temperature/catalog`
  - market discovery and market normalization
- `temperature/forecast`
  - provider adapters, normalization, ensemble building
- `temperature/alpha`
  - residual correction, uncertainty adjustment, and opportunity scoring above the deterministic ensemble
- `temperature/pricing`
  - probability distributions, fair value, EV calculations
- `temperature/risk`
  - fixed cap policy, kill switches, inventory checks
- `temperature/execution`
  - maker quote selection, repricing, exits
- `temperature/portfolio`
  - position state and exposure views specific to the new strategy
- `temperature/orchestration`
  - daily workflow, city scheduling, mode switching
- `temperature/backtest`
  - historical replay, simulation, evaluation
- `temperature/persistence`
  - decision logs, run state, cached forecast snapshots

Detailed directory targets are defined in `source-tree.md`.

## Dependency Rules

- `catalog`, `forecast`, `pricing`, and `risk` must not depend on live execution adapters.
- `alpha` may depend on normalized forecast outputs and market metadata, but must not depend directly on live execution adapters.
- `execution` may depend on pricing outputs and Polymarket adapters.
- `orchestration` may compose all modules but must contain minimal business logic.
- `backtest` must reuse the same pricing and risk logic as live mode.
- External APIs must be wrapped behind explicit adapter interfaces.
- State transitions must be implemented according to `state-machines.md`.
- Mode-specific behavior must follow `runtime-modes.md`.

## Reused Existing Modules

These should be reused where possible:

- `src/pm_path_arb/infra/polymarket/*`
- `src/pm_path_arb/common/*`
- `src/pm_path_arb/config/*`
- `src/pm_path_arb/portfolio/live.py`
- settlement/redemption infrastructure where compatible

## Legacy Modules To Freeze

These should not be used as the basis for new strategy logic:

- `src/pm_path_arb/weather/signals.py`
- `src/pm_path_arb/weather/orders.py`
- `src/pm_path_arb/weather/service.py`
- any logic that assumes single-source forecasting or buy-and-hold-only behavior

## Runtime Modes

The new system must support:

- backtest
- replay
- paper
- live

All four modes must share the same core domain logic.

See:

- `system-context.md`
- `runtime-modes.md`
- `data-flow.md`
